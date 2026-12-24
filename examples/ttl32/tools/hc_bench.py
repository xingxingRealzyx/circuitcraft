"""Pin observer. No instruction decoder, writable memory image, or CPU callbacks."""

from collections import Counter

from check74 import Simulator, check, pins, word


class Wave:
    """One VCD sample per settled CPU edge, independent of oscillator rate."""

    def __init__(self, probes):
        one = (
            "CLK RESET_N FETCH IR_CLK PC_CLK A_CLK B_CLK WADDR_CLK WCLK DIR "
            "TX TX_BUSY POWER_OFF REBOOT FAULT HALTED S_TRAP S_RETIRE"
        ).split()
        self.nets = {name: [name] for name in one}
        self.nets.update({name: pins(name) for name in "PC ADDR DB IR A B RESULT D".split()})
        self.nets.update({key: probes[key] for key in ("lanes", "address")})
        if "read2" in probes:
            self.nets.update(
                RB=pins("RB"), RB2=probes["read2"], LOAD_COMMIT=[probes["load_commit"]]
            )
        self.lines = ["$comment sample indices only $end", "$scope module hc $end"]
        for i, (name, nets) in enumerate(self.nets.items()):
            self.lines.append(f"$var wire {len(nets)} v{i} {name} $end")
        self.lines.extend(["$upscope $end", "$enddefinitions $end"])
        self.last = {}

    def observe(self, t, s):
        self.lines.append(f"#{t}")
        for i, nets in enumerate(self.nets.values()):
            value = "".join("01xz"[s.v[n]] for n in reversed(nets))
            if value != self.last.get(i):
                self.lines.append(f"{value}v{i}" if len(nets) == 1 else f"b{value} v{i}")
                self.last[i] = value


class _LedCapture:
    """Observe the settled LED driver outputs before the falling capture edge."""

    LIMIT = 512

    def __init__(self, panel):
        self.rows = {row["name"]: row["nets"] for row in panel["rows"]}
        check(len(self.rows) == len(panel["rows"]), "duplicate LED row")
        check(all(len(nets) == 32 for nets in self.rows.values()), "invalid LED row width")
        self.samples = []

    def observe(self, s, t, state, registers, *, beat=None, final=False):
        # Reserve the final slot for the stopped board. Keep checking the
        # active bus even after we stop collecting complete 1,344-bit frames.
        record = final or len(self.samples) < self.LIMIT - 1
        expected = {f"x{i}": value for i, value in enumerate(registers)} if record else {}
        if beat is not None:
            expected.update(ADDR=beat["address"], DB=beat["data"])
        if state == "S_OPA":
            expected.update(RB=s.bus("RB"), RB2=s.bus("RB2_"))
        if state == "S_WB":
            expected["D"] = s.bus("D")

        values = {}
        for name in self.rows if record else expected:
            bits = [s.v[net] for net in self.rows[name]]
            values[name] = word(bits) if max(bits) < 2 else None
        for name, value in expected.items():
            if value is not None:
                check(values.get(name) == value, f"LED {name} mismatch at clock {t}")
        # The 574s have no reset. IR and operands can still be X on the
        # first fetch. Never make an unknown or high-impedance LED look off.
        if not record or None in values.values():
            return
        self.samples.append(
            dict(clock=t, state=state, **{name: f"{v:08x}" for name, v in values.items()})
        )


def run(board, limit=5000, wave=None, rx_bits=()):
    """Release RESET_N, advance the board clock and monitor actual pin levels."""
    s = Simulator(board)
    p = board["probes"]
    serial = iter(rx_bits)
    external = "RX" in s.controls
    expected = {"RESET_N"} if "clock" in board else {"CLK", "RESET_N"}
    if external:
        expected.add("RX")
    open_drain = set()
    if board.get("expansion"):
        import hc_io

        expected.update(hc_io.check_ports(board))
        open_drain = set(hc_io.OPEN_DRAIN)
    check(s.controls == expected, "unexpected stimulus port")
    check(s.v["S_RESET"] == 1, "power-on reset failed")
    if wave:
        wave.observe(0, s)
    if external:
        s.step(RX=1)
    s.step(RESET_N=1)
    if wave:
        wave.observe(1, s)
    registers = [0] + [None] * 31
    leds = _LedCapture(board["leds"]) if board.get("leds") else None
    tx, frame, beats, traps = [], [], [], []
    fetches = retired = splits = 0
    prefetches = discarded = 0
    phases = Counter()
    halt = "timeout"

    def probe(nets):
        return word([s.v[n] for n in nets])

    for t in range(1, limit + 1):
        if external:
            s.step(RX=next(serial, 1))
        s.clock(1)
        selected = [n for n in board["states"] if s.v[n] != 0]
        check(
            len(selected) == 1 and s.v[selected[0]] == 1, f"invalid state at clock {t}: {selected}"
        )
        state = selected[0]
        phases[state] += 1
        if wave:
            wave.observe(2 * t, s)
        for signal in board["ports"]["outputs"]:
            if signal in open_drain:
                from check74 import Z

                check(s.v[signal] in (0, Z), f"illegal open drain {signal}")
                continue
            check(s.v[signal] < 2, f"unresolved {signal} at {t}")
        # Decode only the TX pin, including start and stop. Ignore TX data registers.
        tx_level = s.v["TX"]
        if frame or tx_level == 0:
            frame.append(tx_level)
            if len(frame) == 10:
                check(frame[-1] == 1, f"bad stop bit at {t}")
                tx.append(word(frame[1:9]))
                frame = []
        if s.v["HALTED"] or s.v["FAULT"]:
            if s.v["FAULT"]:
                halt = "unhandled_trap"
            else:
                check(s.v["POWER_OFF"] != s.v["REBOOT"], "invalid system state")
                halt = "poweroff" if s.v["POWER_OFF"] else "reboot"
            check(not frame and not s.v["TX_BUSY"], "incomplete serial frame")
            if leds:
                leds.observe(s, t, state, registers, final=True)
            break
        if state == "S_RETIRE":
            retired += 1
        if state == "S_TRAP":
            traps.append(dict(pc=s.bus("PC"), cause=probe(p["cause"]), tval=s.bus("TVAL_Q")))
        for n in ("IR_CLK", "PC_CLK", "WCLK", "WADDR_CLK", "A_CLK", "B_CLK"):
            check(s.v[n] == 0, f"{n} not released at {t}")
        # The data and byte selects must already be stable BEFORE the active edge.
        prefetch = state == "S_PREFETCH"
        if prefetch:
            prefetches += 1
            check(not s.v[p["fault"]], "illegal speculative read")
        discard = prefetch and s.v[p["irq"]]
        discarded += int(discard)
        capture = prefetch or state in ("S_FETCH_DATA", "S_R0", "S_R1", "S_W0", "S_W1")
        valid = capture and not s.v[p["fault"]]
        if discard:
            s.drivers_on("DB", 15)
            check(s.v[p["fetch"]] and not s.v[p["write"]], "invalid discarded fetch")
        if valid and not discard:
            fetch, write = bool(s.v[p["fetch"]]), bool(s.v[p["write"]])
            check(sum(s.v[p[k]] for k in ("fetch", "read", "write")) == 1, "bus operation")
            fetches += int(fetch)
            splits += s.v[p["second"]]
            lanes = probe(p["lanes"])
            check(lanes != 0 and s.v["DIR"] == write, "direction or lane mask")
            s.drivers_on("DB", lanes)
            beats.append(
                dict(
                    number=len(beats) + 1,
                    step=fetches,
                    fetch=fetch,
                    write=write,
                    byte_enable=lanes,
                    address=probe(p["address"]),
                    data=s.bus("DB"),
                )
            )
            if leds:
                leds.observe(s, t, state, registers, beat=beats[-1])
        elif leds and state in ("S_OPA", "S_WB"):
            leds.observe(s, t, state, registers)
        d = None
        pc_data = [s.v[n] for n in p["pc_input"]] if "pc_input" in p else None
        load_commit = "load_commit" in p and s.v[p["load_commit"]]
        if (
            load_commit
            or state in ("S_WB", "S_ZERO_WRITE", "S_ARG_WRITE")
            or (pc_data is None and state in ("S_ADV", "S_VECTOR", "S_BOOT"))
        ):
            s.drivers_on("D", 15)
            d = s.bus("D")
        s.clock(0)
        if wave:
            wave.observe(2 * t + 1, s)
        if valid and not discard:
            if state in ("S_FETCH_DATA", "S_PREFETCH"):
                check(s.v["IR_CLK"] and s.bus("IR") == beats[-1]["data"], "IR capture")
            else:
                check(s.v[p["sample"]] == 1, "missing data strobe")
        if s.v["PC_CLK"]:
            check(s.bus("PC") == (word(pc_data) if pc_data is not None else d), "PC capture")
        # Log what each individual 574 bank actually sampled on its physical clock.
        if load_commit:
            check(s.v["WCLK"] and s.v["PC_CLK"], "missing load writeback")
        if s.v["WCLK"]:
            row = probe(pins("WA", 5))
            check(d is not None and s.v["WEN_Q"] == 1, "unprepared write")
            for i in range(1, 32):
                check(s.v[f"X{i}_CLK"] == int(i == row), f"incorrect row select x{i}")
                if "read2" in p:
                    check(s.v[f"X2_{i}_CLK"] == int(i == row), f"incorrect mirror select x{i}")
            if row:
                registers[row] = d
        if state == "S_OPA" or state == "S_OPB":
            row = probe(pins("RSEL", 5))
            s.drivers_on("RB", 15)
            check(s.bus("RB") == registers[row], f"physical register read x{row}")
            if "read2" in p:
                s.drivers_on("RB2_", 15)
                row2 = (s.bus("IR") >> 20) & 31
                check(probe(p["read2"]) == registers[row2], f"second register read x{row2}")
    if "clock" in board:
        check(s.clock_edges["CLK"] == t, "unexpected number of onboard clock edges")
    result = dict(
        halt=halt,
        clocks=t,
        retired=retired,
        prefetches=prefetches,
        discarded_prefetches=discarded,
        pc=s.bus("PC"),
        registers=registers,
        uart=bytes(tx).decode("latin1"),
        trace=beats,
        traps=traps,
        bus=dict(beats=len(beats), fetch=fetches, split=splits),
        states=dict(phases),
        delta_max=s.delta_max,
        package_evaluations=s.ops_run,
        clock_edges=dict(s.clock_edges),
        inputs=sorted(s.controls),
    )
    if leds:
        result["led_samples"] = leds.samples
    return result
