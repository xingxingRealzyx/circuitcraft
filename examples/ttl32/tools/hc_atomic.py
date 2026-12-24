"""Wire the RV32A word operations and a single-hart reservation register.

The controller checks alignment, samples the old word, and commits writes.
The bus has one master and transactions finish in order, so aq/rl don't
need separate fences. All four input vectors are LSB first.
"""


def _reservation(c, address, reserve, invalidate):
    # CLK samples a successful LR address. Hold all bits when idle, including
    # while an unrelated bus transaction puts a different address on ADDR.
    saved = c.bus("AT_ADDR")
    c.reg("AT_ADDR", c.mux(reserve, saved, address), "CLK")
    # A resettable 74 masks the unknown 574 contents until the first LR.
    # Every SC attempt consumes its reservation, even a failed address match.
    keep = c.and_(c.not_(invalidate), c.or_(reserve, "AT_RESERVED"))
    valid = c.dff("AT_RESERVED", keep, "CLK")
    differs = c.or_(*(c.xor(x, y) for x, y in zip(address, saved)))
    return c.and_(valid, c.not_(differs))


def build(c, ir, address, source, prior, reserve, invalidate):
    """Return decode wires, SC success and the word for the store path.

    Present reserve for one rising CLK after a successful LR, invalidate for
    one rising CLK on every SC attempt or store. Sample sc_ok before that
    edge. The old memory value for LR/AMO writeback stays on prior.
    """
    if any(len(bits) != 32 for bits in (ir, address, source, prior)):
        raise ValueError("RV32A requires 32-bit instruction, address and data buses")
    op = ir[27:32]
    f0, f1, f2, f3, compare = op
    word = c.and_(c.eq(ir[:7], 0x2F), c.eq(ir[12:15], 2))
    lr = c.and_(word, c.eq(op, 2), c.eq(ir[20:25], 0))
    sc = c.and_(word, c.eq(op, 3))
    # The eight ALU operations have funct5[1:0]=00. SWAP is 00001.
    alu = c.or_(c.eq(op[:2], 0), c.eq(op, 1))
    valid = c.or_(lr, sc, c.and_(word, alu))
    sc_ok = c.and_(sc, _reservation(c, address, reserve, invalidate))

    # The adder becomes prior - source for MIN/MAX. Carry then means
    # unsigned >=. If the signs differ, signed order is reversed.
    rhs = [c.xor(bit, compare) for bit in source]
    total, carry = c.add(prior, rhs, compare)
    flip = c.and_(c.not_(f3), c.xor(prior[31], source[31]))
    ge = c.xor(carry, flip)
    # f2 selects MAX when set, MIN when clear. SWAP and SC forward rs2.
    take_prior = c.or_(lr, c.and_(compare, c.not_(c.xor(ge, f2))))
    selected = c.mux(take_prior, source, prior)

    xor = [c.xor(a, b) for a, b in zip(prior, source)]
    either = [c.or_(a, b) for a, b in zip(prior, source)]
    both = [c.and_(a, b) for a, b in zip(prior, source)]
    arithmetic = c.mux(f3, c.mux(f2, total, xor), c.mux(f2, either, both))
    value = c.mux(c.or_(compare, f0, f1), arithmetic, selected)
    return {"valid": valid, "lr": lr, "sc": sc, "sc_ok": sc_ok, "value": value}
