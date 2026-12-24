"""Physical XO, toggle divider and equal-depth distribution for the HC board."""

import json
from collections import Counter

from check74 import check
from pins74 import LIB, G, V, digest

CLOCK = LIB / "hc_clock.json"
FANOUT = 4


def tree_widths(count):
    # Size from the bottom up, allocate from the root down.
    widths = []
    n = count
    while True:
        n = (n + FANOUT - 1) // FANOUT
        widths.insert(0, n)
        if n <= FANOUT:
            break
    return widths


def _design(divider, count):
    osc = json.loads(CLOCK.read_bytes())["models"]["OSC"]
    freq = osc["frequency_hz"]
    check(
        type(divider) is int
        and divider >= 2
        and not divider & (divider - 1)
        and freq % divider == 0,
        "expected an exact integral power-of-two XO division",
    )
    check(count > 0, "missing clock loads")
    stages = divider.bit_length() - 1
    parts = [("OSC", dict(OE=V, OUT="XO_OUT"))]
    previous = "XO_OUT"
    for first in range(0, stages, 2):
        pins = {}
        for lane in ("1", "2"):
            i = first + int(lane)
            used = i <= stages
            out = ("CLK" if i == stages else f"DIV_Q{i}") if used else "NC_DIV_Q"
            inv = f"DIV_N{i}" if used else "NC_DIV_N"
            pins.update(
                {
                    lane + "Q": out,
                    "/" + lane + "Q": inv,
                    lane + "D": inv if used else G,
                    lane + "CLK": previous if used else G,
                    "/" + lane + "PRE": V,
                    "/" + lane + "CLR": "RESET_N" if used else V,
                }
            )
            previous = out
        parts.append(("74HC74", pins))

    widths = tree_widths(count)
    parents = ["CLK"]
    for depth, width in enumerate(widths):
        children = [f"CT_{depth}_{i}" for i in range(width)]
        for base in range(0, width, 8):
            pins = {"/OE1": G, "/OE2": G}
            for j in range(8):
                i = base + j
                pins[f"A{j}"] = parents[i // FANOUT] if i < width else G
                pins[f"Y{j}"] = children[i] if i < width else f"NC_CT_{depth}_{i}"
            parts.append(("74HCT244", pins))
        parents = children
    config = dict(
        source_hz=freq,
        divider=divider,
        cpu_hz=freq // divider,
        reset_ms=5,
        timebase_hz=freq // divider,
        uart_baud=freq // divider,
        tolerance_ppm=osc["tolerance_ppm"],
        levels=widths,
        sinks=count,
    )
    return config, parts, [parents[i // FANOUT] for i in range(count)]


def install(c, divider):
    taps = [
        (chip["pins"], pin)
        for chip in c.netlist["chips"]
        for pin, wire in chip["pins"].items()
        if wire == "CLK"
    ]
    config, parts, leaves = _design(divider, len(taps))
    c.parts.update(json.loads(CLOCK.read_bytes())["models"])
    c.netlist.update(clock_sha256=digest(CLOCK), clock=config)
    c.section = "clock"
    for model, pins in parts:
        c.chip(model, pins)
    for (pins, pin), leaf in zip(taps, leaves):
        pins[pin] = leaf


def verify_clock(board):
    """Prove the fixed ripple divider before compiling its periodic output."""
    config = board["clock"]
    taps = [
        wire
        for chip in board["chips"]
        if chip["section"] != "clock"
        for wire in chip["pins"].values()
        if wire in ("XO_OUT", "CLK") or wire.startswith(("CT_", "DIV_"))
    ]
    expected, parts, leaves = _design(config["divider"], len(taps))
    check(
        expected == config and digest(CLOCK) == board["clock_sha256"],
        "clock specification mismatch",
    )
    check("CLK" not in board["ports"]["inputs"], "XO and external clock conflict")
    tree = [x for x in board["chips"] if x["section"] == "clock"]
    check(len(tree) == len(parts), "missing clock package")
    for chip, (model, pins) in zip(tree, parts):
        if model == "74HCT244" and "fast74_sha256" in board:
            model = "74ACT244"
        check(
            chip["model"] == model and chip["pins"] == dict(pins, GND=G, VCC=V),
            f"clock wiring at {chip['ref']}",
        )
    check(Counter(taps) == Counter(leaves), "clock bypass or unbalanced leaf loads")
    return config
