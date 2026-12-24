"""Wire ROM, byte-wide RAM, unaligned bus bridge, machine timer and UART.

Only the ROM is programmed at elaboration time. All reads, stores, lane
selection, alignment and serialization are performed by the resulting gates.
Bits in a bus are ordered least-significant first. Only a settled transaction
may receive a sample strobe, with a separate strobe for each split beat.
"""

G, V = "GND", "VCC"
ROM_BASE = 0x80000000
RAM_BASE = 0x80001000
RAM_BYTES = 16
LINUX_RAM_BYTES = 64 << 20
LINUX_TIMER_DIV_BITS = 9
UART_BASE = 0x10000000
MSIP = 0x11000000
MTIMECMP = 0x11004000
MTIME = 0x1100BFF8
SYSCON = 0x11100000


def _rom(c, image, index):
    """Hardwired ROM. Share identical low-address trees across output pins."""
    data = image.ljust(4 << len(index), bytes(1))
    words = [int.from_bytes(data[i : i + 4], "little") for i in range(0, len(data), 4)]
    truth = [tuple((word >> i) & 1 for word in words) for i in range(32)]
    cache = {(0,): G, (1,): V}

    def wire(column):
        if column not in cache:
            mid = len(column) // 2
            lo, hi = wire(column[:mid]), wire(column[mid:])
            cache[column] = c.sel(index[mid.bit_length() - 1], lo, hi)
        return cache[column]

    return [wire(column) for column in truth]


def _ram(c, db, index, write, lanes, sample):
    """One 574 per byte, with a separately decoded write pulse. No power-up fill."""
    rows = []
    for row in range(1 << len(index)):
        hit = c.and_(write, c.eq(index, row))
        bits = []
        for lane, enable in enumerate(lanes):
            clock = c.and_(sample, c.and_(hit, enable))
            bits.extend(c.reg(f"MEM_RAM_{row}_{lane}_", db[8 * lane : 8 * lane + 8], clock))
        rows.append(bits)
    for bit in index:
        rows = [c.mux(bit, rows[i], rows[i + 1]) for i in range(0, len(rows), 2)]
    return rows[0]


def _rotate(c, data, offset, left):
    """Move the addressed low byte to its lane for stores, or back for loads."""
    for bit, shift in zip(offset, (8, 16)):
        cut = -shift if left else shift
        data = c.mux(bit, data, data[cut:] + data[:cut])
    return data


def _load(c, db, addr, funct3, lanes, capture):
    # Retain only selected lanes. The second beat overwrites the complementary
    # lanes, leaving a complete (rotated) word. Unselected unknowns must not
    # leak into the high bytes of a byte or halfword load.
    held = []
    for i, active in enumerate(lanes):
        held.extend(c.reg(f"MEM_READ_{i}_", db[8 * i : 8 * i + 8], c.and_(capture, active)))
    meta = c.reg("MEM_META_", addr[:2] + funct3, capture)
    data = _rotate(c, held, meta[:2], False)
    signed = c.not_(meta[4])
    ext8 = c.and_(signed, data[7])
    ext16 = c.and_(signed, data[15])
    wide = c.mux(meta[2], [ext8] * 24, data[8:16] + [ext16] * 16)
    return data[:8] + c.mux(meta[3], wide, data[8:])


def _unsigned_ge(c, left, right):
    """Compare unsigned, LSB-first buses in parallel four-bit groups.

    Local A + ~B + 1 has carry iff A >= B. A nonzero difference
    distinguishes > from equality. Merge adjacent groups low to high:
    high > wins, high < loses, high == delegates to the low group.
    The least-significant group needs no strict comparison.
    """
    if not left or len(left) != len(right) or len(left) % 4:
        raise ValueError("comparator requires equal nonzero widths divisible by four")
    groups = []
    for i in range(0, len(left), 4):
        diff, ge = c.add(left[i : i + 4], [c.not_(bit) for bit in right[i : i + 4]], V)
        gt = c.and_(ge, c.or_(*diff)) if i else None
        groups.append((gt, ge))
    while len(groups) > 1:
        merged = []
        for (lo_gt, lo_ge), (hi_gt, hi_ge) in zip(groups[::2], groups[1::2]):
            ge = c.or_(hi_gt, c.and_(hi_ge, lo_ge))
            gt = c.or_(hi_gt, c.and_(hi_ge, lo_gt)) if lo_gt is not None else None
            merged.append((gt, ge))
        groups = merged + (groups[-1:] if len(groups) % 2 else [])
    return groups[0][1]


def _timer(c, db, high, write, divider_bits=0, *, pipeline=False):
    """64-bit tick counter, two independent compare words and MTIP."""
    now = c.bus("MEM_TIME_", 64)
    if divider_bits:
        # Carry out of a synchronous prescaler. Never gate CLK itself.
        tick = V
        for q in c.bus("MEM_PRESCALE_", divider_bits):
            c.dff(q, c.xor(q, tick), "CLK")
            tick = c.and_(q, tick)
        next_time, _ = c.add(now, [G] * 64, tick)
    else:
        next_time, _ = c.add(now, c.const(1, 64))
    for q, d in zip(now, next_time):
        c.dff(q, d, "CLK")
    # PRE on each compare bit keeps the timer disarmed throughout reset.
    compare = []
    for half, select in enumerate((c.not_(high), high)):
        clk = c.and_(write, select)
        for i, bit in enumerate(db):
            q = f"MEM_TIMECMP_{32 * half + i}"
            compare.append(c.dff(q, bit, clk, reset=V, preset="RESET_N"))
    # The parallel comparator has the same combinational MTIP semantics.
    # Both timer words and the counter still update on the original edges.
    if pipeline:
        irq = _unsigned_ge(c, now, compare)
    else:
        _, irq = c.add(now, [c.not_(bit) for bit in compare], V)
    return now, compare, irq


def _transmitter(c, db, strobe):
    """8N1, one bit per rising CLK edge. A byte may be accepted when idle."""
    byte = c.reg("MEM_TX_DATA_", db[:8], strobe)
    req = c.dff("MEM_TX_REQ", c.not_("MEM_TX_REQ"), strobe)
    ack = c.dff("MEM_TX_ACK", req, "CLK")
    start = c.xor(req, ack)
    # Request toggle crosses from the low-phase sample to the next rising
    # edge. A one-hot token covers the start, eight payload and stop periods.
    stages = []
    prior = start
    for i in range(10):
        prior = c.dff(f"MEM_TX_BIT_{i}", prior, "CLK")
        stages.append(prior)
    busy = c.or_(start, *stages)
    # A pin flip-flop avoids combinational glitches between bit selections.
    zeros = [c.and_(s, c.not_(d)) for s, d in zip(stages, byte)]
    low = c.dff("MEM_TX_LOW", c.or_(start, *zeros), "CLK")
    return c.not_(low), busy


def _receiver(c, rx, consume):
    """Synchronous 8N1 at one bit per CLK. Preserve an unread byte on overrun."""
    if rx == V:
        return [G] * 8, G
    stages = c.bus("MEM_RX_BIT_", 9)
    last = c.dff("MEM_RX_LAST", rx, "CLK", reset=V, preset="RESET_N")
    start = c.and_(last, c.not_(rx), c.not_(c.or_(*stages)))
    for q, d in zip(stages, [start] + stages[:-1]):
        c.dff(q, d, "CLK")
    # Just before the stop edge the last eight sampled bits are the payload.
    shift = c.bus("MEM_RX_SHIFT_", 8)
    c.reg("MEM_RX_SHIFT_", shift[1:] + [rx], "CLK")
    request = "MEM_RX_REQ"
    seen = c.dff("MEM_RX_SEEN", request, consume)
    # Keep DB stable during the entire read pulse. A new stop edge coinciding
    # with the pulse's release cannot acknowledge the incoming byte by mistake.
    ack = c.dff("MEM_RX_ACK", seen, c.not_(consume))
    ready = c.xor(request, ack)
    free = c.not_(c.xor(request, seen))
    accept = c.and_(stages[-1], rx, free)
    c.dff(request, c.xor(request, accept), "CLK")
    held = c.bus("MEM_RX_DATA_", 8)
    c.reg("MEM_RX_DATA_", c.mux(accept, held, shift), "CLK")
    return c.mux(ready, [G] * 8, held), ready


def _uart_linux(c, addr, db, rx, selected, load, store, sample, *, pipeline=False):
    """Polled 16550 register subset. RX/TX stay synchronous to CLK.

    DLAB banks offsets 0 and 1. The divisor latches retain their values
    for software probing without changing the synchronous serial bit rate.
    """
    bank = c.and_(selected, c.eq(addr[3:8], 0))
    hit = {i: c.and_(bank, c.eq(addr[:3], i)) for i in (0, 1, 3, 4, 7)}

    def register(name, offset, enable=V):
        # SB has already rotated the byte to the addressed DB lane.
        lane = 8 * (offset % 4)
        clk = c.and_(sample, c.and_(store, hit[offset], enable))
        written = c.dff(f"MEM_UART_{name}_VALID", V, clk)
        value = c.reg(f"MEM_UART_{name}_", db[lane : lane + 8], clk)
        return c.mux(written, [G] * 8, value)

    lcr = register("LCR", 3)
    dlab = lcr[7]
    dll = register("DLL", 0, dlab)
    dlm = register("DLM", 1, dlab)
    ier = register("IER", 1, c.not_(dlab))
    mcr = register("MCR", 4)
    scratch = register("SCR", 7)
    data = c.and_(hit[0], c.not_(dlab))
    tx, busy = _transmitter(c, db, c.and_(sample, c.and_(store, data)))
    rx_select = c.and_(load, data)
    if pipeline:
        # Capture the settled SET decode before the falling sample edge.
        # Only the MMIO address is registered, never the pending RX event.
        rx_select = c.dff("MEM_RX_SELECTED", rx_select, "CLK")
    received, ready = _receiver(c, rx, c.and_(sample, rx_select))
    pending = c.and_(ready, ier[0])
    iir = [c.not_(pending), G, pending] + [G] * 5
    idle = c.not_(busy)
    lsr = [ready] + [G] * 4 + [idle, idle, G]
    # The lane transceivers enable exactly one byte for each register read.
    lower = c.mux(dlab, received, dll) + c.mux(dlab, ier, dlm) + iir + lcr
    upper = mcr + lsr + [G] * 8 + scratch
    uart = c.mux(bank, [G] * 32, c.mux(addr[2], lower, upper))
    return tx, busy, ready, uart


def build(
    c,
    image,
    fetch,
    read,
    write,
    second,
    sample,
    funct3,
    store_data=None,
    rx=V,
    *,
    linux=False,
    timer_bits=None,
    pipeline=False,
    expansion=False,
):
    """Attach ROM and scratchpad or external executable SRAM, plus MMIO.

    ADDR and store_data (default RB) must hold the original address and
    store operand through both beats. The CPU transceivers carry D to DB
    on writes, DB to D on instruction fetch, and stay disabled for loads.
    The load pins hold their value after the final sample. Writes to TX
    require busy low. A connected RX samples one bit per rising CLK edge.
    mtime ticks on that same edge, optionally prescaled on legacy external-clock boards.
    Both timer registers use aligned words. Linux uses external DRAM_Q pins
    and DB writes for its entire 64 MiB address range. Only the small board
    embeds image as a combinational ROM. The pipelined Linux board holds
    the same transaction through a SET cycle before each sample edge.
    """
    if not linux and not 0 < len(image) <= RAM_BASE - ROM_BASE:
        raise ValueError("Boot ROM requires 1 to 4096 bytes")
    if len(funct3) != 3 or (store_data is not None and len(store_data) != 32):
        raise ValueError("Expected a 3-bit function and a 32-bit store operand")
    funct3 = list(funct3)
    ram_bits = (LINUX_RAM_BYTES if linux else RAM_BYTES).bit_length() - 1
    ram_base = ROM_BASE if linux else RAM_BASE
    db, addr = c.bus("DB"), c.bus("ADDR")
    offset = addr[:2]
    byte = c.eq(funct3[:2], 0)
    half = c.eq(funct3[:2], 1)
    word = c.eq(funct3, 2)
    width = [V, c.or_(half, word), word, word] + [G] * 4
    for shift, select in enumerate(offset):
        n = 1 << shift
        width = c.mux(select, width, [G] * n + width[:-n])
    split = c.or_(*width[4:])
    phase = c.mux(second, width[:4], width[4:])
    # Keep the CPU's original address untouched. Only the aligned memory
    # side receives the increment, and it never carries across a region.
    plus4, _ = c.add([G, G] + addr[2:], c.const(4))
    address = [G, G] + c.mux(second, addr[2:], plus4[2:])

    def mapped(base, bits):
        hit = c.eq(addr[bits:], base >> bits)
        last = c.and_(*addr[2:bits])
        return c.and_(hit, c.not_(c.and_(split, last)))

    # Decode BOTH ends before enabling any byte of a split store.
    if linux:
        rom = rom_fetch = G
    else:
        rom_bits = max(7, (len(image) - 1).bit_length())
        rom = mapped(ROM_BASE, rom_bits)
        rom_fetch = c.eq(addr[rom_bits:], ROM_BASE >> rom_bits)
    ram = mapped(ram_base, ram_bits)
    ram_fetch = c.eq(addr[ram_bits:], ram_base >> ram_bits)
    fetch_ok = c.and_(c.eq(offset, 0), c.or_(rom_fetch, ram_fetch), c.not_(second))
    byte_store = c.eq(funct3, 0)
    if linux:
        uart_page = c.eq(addr[8:], UART_BASE >> 8)
        tx_port = c.and_(byte_store, uart_page)
        rx_port = c.and_(byte, uart_page)
        status = G
    else:
        tx_port = c.and_(byte_store, c.eq(addr, UART_BASE))
        rx_port = c.and_(byte, c.eq(addr, UART_BASE))
        status = c.and_(byte, c.eq(addr, UART_BASE + 5))
    sys = c.and_(word, c.eq(addr, SYSCON))
    msip = c.and_(word, c.eq(addr, MSIP)) if linux else G
    aligned = c.and_(word, c.eq(offset, 0))
    time_port = c.and_(aligned, c.eq(addr[3:], MTIME >> 3))
    cmp_port = c.and_(aligned, c.eq(addr[3:], MTIMECMP >> 3))
    timer = c.or_(time_port, cmp_port)
    load_ok = c.and_(c.or_(rom, ram, rx_port, status, sys, timer, msip), c.or_(byte, half, word))
    ram_store = c.and_(ram, c.or_(byte_store, c.eq(funct3, 1), word))
    store_ok = c.or_(ram_store, tx_port, sys, cmp_port, msip)
    if expansion:
        import hc_io

        hits, can_read, can_write = hc_io.decode(c, addr, aligned)
        load_ok = c.or_(load_ok, can_read)
        store_ok = c.or_(store_ok, can_write)
    valid_phase = c.or_(c.not_(second), split)
    overlap = c.or_(c.and_(read, write), c.and_(fetch, c.or_(read, write)))
    permit = c.and_("RESET_N", c.not_(overlap))
    get = c.and_(fetch, permit, fetch_ok)
    load = c.and_(read, permit, valid_phase, load_ok)
    store = c.and_(write, permit, valid_phase, store_ok)
    lanes = [c.or_(get, c.and_(bit, c.or_(load, store))) for bit in phase]
    source = c.bus("RB") if store_data is None else store_data
    c.tri(_rotate(c, source, offset, True), c.bus("D"), store)

    if linux:
        tx, busy, ready, uart = _uart_linux(
            c, addr, db, rx, rx_port, load, store, sample, pipeline=pipeline
        )
    else:
        tx, busy = _transmitter(c, db, c.and_(sample, c.and_(store, tx_port)))
        received, ready = _receiver(c, rx, c.and_(sample, c.and_(load, rx_port)))
    cmp_write = c.and_(sample, c.and_(store, cmp_port))
    if timer_bits is None:
        timer_bits = LINUX_TIMER_DIV_BITS if linux else 0
    now, compare, irq = _timer(c, db, addr[2], cmp_write, timer_bits, pipeline=pipeline)
    stop = c.eq(db, 0x5555)
    restart = c.eq(db, 0x7777)
    sys_write = c.and_(store, sys)
    sys_clk = c.and_(sample, sys_write)
    poweroff = c.dff("MEM_POWER_OFF", c.or_("MEM_POWER_OFF", stop), sys_clk)
    reboot = c.dff("MEM_REBOOT", c.or_("MEM_REBOOT", restart), sys_clk)
    fault = c.or_(
        c.and_(fetch, c.not_(get)),
        c.and_(read, c.not_(load)),
        c.and_(write, c.not_(store)),
        c.and_(sys_write, c.not_(c.or_(stop, restart))),
        # Single hart: only a write of zero to clear MSIP is supported.
        c.and_(store, msip, c.or_(*db)) if linux else G,
    )

    if linux:
        memory = c.bus("DRAM_Q")
        ram_read = c.or_(get, c.and_(load, ram))
        ram_target = c.and_(store, ram)
        ram_write = c.and_(sample, ram_target)
    else:
        ram_read = ram_write = ram_target = G  # No external SRAM port on the small board.
        contents = _rom(c, bytes(image), address[2:rom_bits])
        scratch = _ram(c, db, address[2:ram_bits], c.and_(store, ram), lanes, sample)
        # Select the region independently of the fetch instruction's funct3 bits.
        memory = c.mux(ram_fetch, contents, scratch)
        # UART data occupies lane 0. LSR at offset 5 occupies lane 1.
        idle = c.and_(status, c.not_(busy))
        lsr = [c.and_(status, ready)] + [G] * 4 + [idle, idle, G]
        uart = c.mux(rx_port, [G] * 8, received) + lsr + [G] * 16
    timer_value = c.mux(cmp_port, now, compare)
    mmio = c.mux(timer, uart, c.mux(addr[2], timer_value[:32], timer_value[32:]))
    if expansion:
        device_data = hc_io.attach(c, db, hits, load, store, sample)
        # Only 0x12xxxxxx MMIO has A25 set. The exact address, size and
        # direction are checked independently before enabling any driver.
        mmio = c.mux(addr[25], mmio, device_data)
    output = c.mux(addr[31], mmio, memory)
    enables_n = [c.not_(c.and_(active, c.or_(get, load))) for active in lanes]
    c.transceiver(output, db, enables_n)
    result = _load(c, db, addr, funct3, lanes, c.and_(sample, load))
    return {
        "lanes": lanes,
        "split": split,
        "load_result": result,
        "fault": fault,
        "tx": tx,
        "busy": busy,
        "poweroff": poweroff,
        "reboot": reboot,
        "address": address,
        "time": now,
        "timer_irq": irq,
        "rx_ready": ready,
        "ram": ram,
        "ram_read": ram_read,
        "ram_write": ram_write,
        "ram_target": ram_target,
    }
