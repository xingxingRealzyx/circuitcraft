"""Wire the eight RV32M operations from HC packages, with no CPU callback.

Hold A, B and funct3 stable through result capture. Assert load before the
start pulse, release load after start falls, then pulse tick 32 times. The
upper and lower registers are shared by multiply and restoring divide.
All bit vectors are LSB first. This module runs only during netlist generation.
"""


def _negate_if(c, bits, negate, carry):
    inverted = [c.xor(x, negate) for x in bits]
    return c.add(inverted, c.const(0), carry)[0]


def build(c, a, b, funct3, start, tick, load):
    """Return the result wires and a registered completion signal."""
    if len(a) != 32 or len(b) != 32 or len(funct3) != 3:
        raise ValueError("RV32M needs two 32-bit operands and three function bits")
    f0, f1, divide = funct3
    signed_div = c.and_(divide, c.not_(f0))
    # MUL's low word is invariant under signed/unsigned interpretation.
    # Only MULH and MULHSU need the magnitude of a negative first operand.
    neg_a = c.and_(a[31], c.sel(divide, c.xor(f0, f1), c.not_(f0)))
    neg_b = c.and_(b[31], c.or_(c.eq(funct3, 1), signed_div))
    dividend = _negate_if(c, a, neg_a, neg_a)
    operand = _negate_if(c, b, neg_b, neg_b)

    # The 574s have no reset or clock-enable input. Preselect every D input
    # before START, then hold the state at count 32 by feedback through muxes.
    # Gating TICK directly with counter bit 5 could truncate a clock pulse.
    clock = c.or_(start, tick)
    count = c.bus("MD_COUNT", 8)
    done = count[5]
    advance, _ = c.add(count, c.const(0, 8), c.not_(done))
    c.reg("MD_COUNT", c.mux(load, advance, c.const(0, 8)), clock)
    lo = c.bus("MD_LO")
    hi = c.bus("MD_HI")

    # Multiply: conditionally add B, then shift {carry, sum, lo} right.
    # Divide: shift {hi, lo} left, subtract B and keep the difference only
    # when there was no borrow. Before the 32nd shift the unsigned remainder
    # contains at most 31 dividend bits, so bit 31 cannot be shifted out.
    trial = [lo[31]] + hi[:31]
    left = c.mux(divide, hi, trial)
    partial = [c.and_(lo[0], bit) for bit in operand]
    right = c.mux(divide, partial, [c.not_(bit) for bit in operand])
    total, carry = c.add(left, right, divide)
    next_hi = c.mux(divide, total[1:] + [carry], c.mux(carry, trial, total))
    next_lo = c.mux(divide, lo[1:] + [total[0]], [carry] + lo[:31])
    c.reg("MD_HI", c.mux(load, c.mux(done, next_hi, hi), c.const(0)), clock)
    c.reg("MD_LO", c.mux(load, c.mux(done, next_lo, lo), dividend), clock)

    # Division by zero produces 32 successful subtractions of zero, hence
    # an all-ones quotient. Preserve it even if the dividend is negative.
    # The signed overflow INT_MIN / -1 wraps to INT_MIN at this width.
    negative = c.xor(neg_a, neg_b)
    div_sign = c.sel(f1, c.and_(negative, c.or_(*b)), neg_a)
    negate = c.sel(divide, negative, div_sign)
    upper = c.sel(divide, c.or_(f0, f1), f1)
    magnitude = c.mux(upper, lo, hi)
    # Negating a full 64-bit product propagates +1 into the upper word
    # exactly when the lower word was zero. DIV/REM negate one word.
    correction = c.and_(negate, c.or_(divide, c.eq(lo, 0)))
    return _negate_if(c, magnitude, negate, correction), done
