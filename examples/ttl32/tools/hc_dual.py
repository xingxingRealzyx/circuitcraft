"""Two independent reads of the same physical, synchronously written words."""

from hc_backplane import _pulled
from pins74 import G, V


def _read(c, groups, group_select, dest, oe):
    # Four outputs and one mux input per local bus. Only the selected
    # row's group drives data. Unselected groups have real pull-downs.
    for bit in group_select:
        groups = [c.mux(bit, a, b) for a, b in zip(groups[::2], groups[1::2])]
    c.transceiver(groups[0], dest, oe)


def install(c, rs1, rs2):
    """Add the rs2 mirror before hc_fast.install distributes the data buses.

    The caller wires RSEL to rs1 and keeps both addresses stable whenever
    READ_EN is high. A common /WRITE decoder clocks both copies through
    separate inverters. Neither copy has storage or a clock for x0.
    """
    if len(rs1) != 5 or len(rs2) != 5:
        raise ValueError("dual register addresses must be five bits")
    old_section, c.section = c.section, "dual_regfile"
    rb = c.bus("RB")
    rb2 = _pulled(c, "RB2_")
    left = [_pulled(c, f"RFA_{i}_") for i in range(8)]
    right = [_pulled(c, f"RFB_{i}_") for i in range(8)]
    # A single tap per D bit replaces the original 31 loads. AC32 outputs
    # get balanced ACT244 trees in the final high-speed population pass.
    data = [c.drive(f"RF_D{i}", d) for i, d in enumerate(c.bus("D"))]
    selectors = [c.drive(f"RF_B{i}", pin) for i, pin in enumerate(rs2)]
    a_high = [c.drive(f"RF_A{i}", rs1[i]) for i in range(2, 5)]
    rows = {f"ROW{i}_N": i for i in range(32)}
    bits = {name: i for i, name in enumerate(rb)}
    seen = set()
    b_inputs = dict(zip(rb, rb2))
    for chip in c.netlist["chips"]:
        p = chip["pins"]
        if chip["model"] == "74HC157" and p["SEL"] == "BSRC_IMM":
            for j in "1234":
                p[j + "A"] = b_inputs.pop(p[j + "A"])
        row = rows.get(p.get("/OE"))
        if row is None:
            continue
        for j in "12345678":
            out = j + "Q" if row else "B" + j
            bit = bits[p[out]]
            seen.add((row, bit))
            p[out] = left[row // 4][bit]
            if row:
                p[j + "D"] = data[bit]
    if len(seen) != 32 * 32 or b_inputs:
        raise ValueError("incomplete original register file or B operand mux")

    c.decode(selectors, "ROW2_", "READ_EN", V)
    c.gates(
        "74HC04",
        [f"WRITE{i}_N" for i in range(1, 32)],
        [f"X2_{i}_CLK" for i in range(1, 32)],
    )
    c.transceiver([G] * 32, right[0], "ROW2_0_N")
    for i in range(1, 32):
        c.register(data, right[i // 4], f"X2_{i}_CLK", f"ROW2_{i}_N")
    c.gates("74HC04", ["READ_EN"] * 2, ["RF_OE_A_N", "RF_OE_B_N"])
    _read(c, left, a_high, rb, "RF_OE_A_N")
    _read(c, right, selectors[2:], rb2, "RF_OE_B_N")
    c.section = old_section
    return rb2
