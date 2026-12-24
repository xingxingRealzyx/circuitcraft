"""Populate the R14 high-speed option after elaborating all original packages."""

from collections import defaultdict

from check74 import FAST_LOGIC, check, pin_function
from hc_clock import FANOUT, tree_widths
from hc_fast_catalog import FAST, models
from pins74 import G, digest, nets


INDICATOR_SOURCES = {n for row in ("IR", "WA") for n in nets(row)}


def _source(chip, pin, overlap, leds=False):
    """Only fan out unidirectional outputs. Never break a bidirectional bus."""
    model = chip["model"]
    if leds and model == "74HC574" and pin.endswith("Q") and chip["pins"]["/OE"] == G:
        return chip["pins"][pin] in INDICATOR_SOURCES
    if model in ("74AC08", "74AC32"):
        return pin.endswith("Y")
    if overlap and chip["section"] in ("controller", "sequencer"):
        if model == "74HC04":
            return pin.endswith("Y")
        if model == "74HC74":
            return pin in ("1Q", "2Q") and chip["pins"][pin].startswith("S_")
    return False


def install(c, *, overlap=False):
    library = models()
    replacements = {old: new for new, old in FAST_LOGIC.items()}
    c.parts.update(library)
    c.netlist["fast74_sha256"] = digest(FAST)
    # Collect terminals before adding buffers. Limit this pass to ordinary
    # single-driver gates, never split a bus, XO or existing clock tree.
    outputs = {}
    taps = defaultdict(list)
    for chip in c.netlist["chips"]:
        old = chip["model"]
        new = replacements.get(old)
        if new:
            spec = library[new]
            check(spec["pins"] == chip["physical"], f"pin order changed at {chip['ref']}")
            chip.update(model=new, physical=spec["pins"])
            for key in ("part_id", "mpn", "footprint"):
                chip[key] = spec[key]
        for pin in chip["physical"]:
            net = chip["pins"][pin]
            if _source(chip, pin, overlap, "leds" in c.netlist):
                check(net not in outputs, f"shared gate output {net}")
                outputs[net] = (chip["ref"], pin)
            else:
                taps[net].append((chip, pin))

    lanes = []
    for net, (ref, driver) in outputs.items():
        sinks = taps[net]
        if len(sinks) <= FANOUT:
            continue
        parents = [net]
        for level, width in enumerate(tree_widths(len(sinks))):
            children = [f"AF_{ref}_{driver}_{level}_{i}" for i in range(width)]
            lanes.extend((parents[i // FANOUT], wire) for i, wire in enumerate(children))
            parents = children
        for i, (chip, pin) in enumerate(sinks):
            ins, outs, _ = pin_function(chip["model"], chip["ref"])
            check(pin in ins and pin not in outs, f"cannot buffer bidirectional net {net}")
            chip["pins"][pin] = parents[i // FANOUT]

    # Both banks permanently enabled. Share spare channels across trees.
    c.section = "logic_distribution"
    for base in range(0, len(lanes), 8):
        pins = {"/OE1": G, "/OE2": G}
        for j in range(8):
            i = base + j
            pins[f"A{j}"], pins[f"Y{j}"] = lanes[i] if i < len(lanes) else (G, f"NC_AF_{i}")
        c.chip("74ACT244", pins)


def verify_distribution(packages, loads, *, leds=False):
    """A swapped ACT input can leave pin counts and all electrical checks intact."""
    for part in packages.values():
        p = part["pins"]
        if part["section"] != "logic_distribution":
            continue
        ref = part["ref"]
        check(
            part["model"] == "74ACT244" and p["/OE1"] == p["/OE2"] == G,
            f"invalid logic distribution buffer {ref}",
        )
        for i in range(8):
            a, y = p[f"A{i}"], p[f"Y{i}"]
            error = f"logic distribution wiring at {ref}.A{i}"
            if y.startswith("NC_"):
                check(a == G, error)
                continue
            fields = y.split("_")
            check(
                len(fields) == 5
                and fields[0] == "AF"
                and fields[3].isdecimal()
                and fields[4].isdecimal(),
                error,
            )
            _, origin, pin, depth, lane = fields
            gate = packages.get(origin)
            check(
                gate and pin in gate["pins"] and _source(gate, pin, True, leds),
                error,
            )
            parent = (
                gate["pins"][pin]
                if depth == "0"
                else f"AF_{origin}_{pin}_{int(depth) - 1}_{int(lane) // FANOUT}"
            )
            check(a == parent and 0 < loads.get(y, 0) <= FANOUT and loads[a] <= FANOUT, error)


def write_changes(board, path):
    """Reference-level delta against the same image, divider and HC build."""
    import csv
    import json

    from hc_clock import CLOCK
    from pins74 import LIB

    baseline = json.loads((LIB / "74xx.json").read_bytes())["models"]
    baseline.update(json.loads(CLOCK.read_bytes())["models"])
    new = {p["ref"] for p in board["chips"] if p["section"] == "logic_distribution"}
    with path.open("w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        keys = ("part_id", "mpn", "footprint")
        writer.writerow(["ref", "section", "action", *("old_" + k for k in keys), *keys])
        for item in board["chips"] + board["passives"]:
            added = item["ref"] in new or item.get("near") in new
            if not added and item["model"] not in FAST_LOGIC:
                continue
            before = {} if added else baseline[FAST_LOGIC[item["model"]]]
            writer.writerow(
                [
                    item["ref"],
                    item["section"],
                    "add" if added else "replace",
                    *(before.get(k, "") for k in keys),
                    *(item[k] for k in keys),
                ]
            )
