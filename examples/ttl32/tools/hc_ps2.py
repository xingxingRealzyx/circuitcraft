"""PS/2 keyboard receiver. All state except bus acknowledgements uses CLK.

Read word 0 to consume the oldest of up to eight bytes. Word 1 holds ready, bad frame and
overrun in bits 0..2. A write to word 2 clears errors, never unread data.
This is a receive-only port, with no host command transmitter.
"""

from hc_net import G, V


def _synchronize(c, pin):
    first = c.dff(pin + "_META", pin, "CLK", reset=V, preset="RESET_N")
    return c.dff(pin + "_SYNC", first, "CLK", reset=V, preset="RESET_N")


def _odd(c, bits):
    while len(bits) > 1:
        bits = [c.xor(a, b) for a, b in zip(bits[::2], bits[1::2])] + (
            bits[-1:] if len(bits) % 2 else []
        )
    return bits[0]


def build(c, db, wr, rd):
    prev, c.section = c.section, "ps2"
    inputs = ["PS2_CLK", "PS2_DATA"]
    clock, data = [_synchronize(c, pin) for pin in inputs]
    last = c.dff("PS2_PREV", clock, "CLK", reset=V, preset="RESET_N")
    fall = c.and_(last, c.not_(clock))

    # The keyboard supplies the wire clock. Only a synchronized falling
    # edge advances the shift register. Abort a partial frame after 256
    # CPU clocks of silence to recover from a disconnected keyboard.
    index = c.bus("PS2_INDEX_", 4)
    gap = c.bus("PS2_GAP_", 8)
    waiting = c.and_(c.or_(*index), c.not_(fall))
    timeout = c.and_(waiting, *gap)
    end = c.and_(fall, c.eq(index, 10))
    next_gap, _ = c.add(gap, c.const(1, 8))
    next_index, _ = c.add(index, c.const(0, 4), fall)
    keep = c.not_(c.or_(timeout, end))
    for q, d in zip(gap, next_gap):
        c.dff(q, c.and_(waiting, d), "CLK")
    for q, d in zip(index, next_index):
        c.dff(q, c.and_(keep, d), "CLK")

    # Immediately before the stop edge the register holds start, D0..7
    # and odd parity. Uninitialized bits cannot escape before ten shifts.
    bits = c.bus("PS2_SHIFT_", 10)
    c.reg("PS2_SHIFT_", c.mux(fall, bits, bits[1:] + [data]), "CLK")
    good = c.and_(c.not_(bits[0]), _odd(c, bits[1:]), data)
    frame = c.and_(end, good)

    # The read pulse arrives on a falling CPU edge. Dequeue on the
    # subsequent rise so the byte stays stable for the whole read pulse.
    drain = c.dff("PS2_DRAIN", c.not_("PS2_DRAIN"), rd[0])
    drained = c.dff("PS2_DRAINED", drain, "CLK")
    # AC32 taps allow the board to distribute the shared FIFO signals.
    pop = c.drive("PS2_POP", c.xor(drain, drained))
    payload = [c.drive(f"PS2_PAYLOAD_{i}", bit) for i, bit in enumerate(bits[1:9])]
    # Thermometer-coded occupancy keeps valid bytes contiguous. First
    # remove a consumed head, then insert a received byte into the first
    # vacant slot. At capacity a concurrent read still permits a push.
    full = c.bus("PS2_FULL_", 8)
    slots = [c.bus(f"PS2_BYTE_{i}_", 8) for i in range(8)]
    prior = V
    for i, slot in enumerate(slots):
        after_pop = slots[i + 1] if i + 1 < len(slots) else slot
        occupied = c.sel(pop, full[i], full[i + 1] if i + 1 < len(slots) else G)
        retained = c.mux(pop, slot, after_pop)
        c.reg(f"PS2_BYTE_{i}_", c.mux(occupied, payload, retained), "CLK")
        c.dff(full[i], c.or_(occupied, c.and_(frame, prior)), "CLK")
        prior = occupied
    ready = full[0]
    value = c.mux(ready, [G] * 8, slots[0])

    clear = c.dff("PS2_CLEAR", c.not_("PS2_CLEAR"), wr[2])
    cleared = c.dff("PS2_CLEARED", clear, "CLK")
    retain = c.not_(c.xor(clear, cleared))

    def sticky(q, event):
        return c.dff(q, c.or_(event, c.and_(q, retain)), "CLK")

    bad = sticky("PS2_BAD", c.or_(timeout, c.and_(end, c.not_(good))))
    overflow = sticky("PS2_OVERRUN", c.and_(frame, prior))
    c.section = prev
    return {0: value + [G] * 24, 1: [ready, bad, overflow] + [G] * 29}, inputs, []
