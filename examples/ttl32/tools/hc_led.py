"""Hardwired active-high indicator lamps for the AC/ACT dual-read board."""

import csv

from check74 import check
from pins74 import G, nets

# Logical terminals, not an assumed footprint pad numbering convention.
LED = dict(part_id="C2286", mpn="KT-0603R", footprint="LED0603")
CONTROL = (
    "BE0 BE1 BE2 BE3 FETCH READ WRITE SECOND WA0 WA1 WA2 WA3 WA4 READ_EN S_WB S_OPA "
    "S_RETIRE S_TRAP S_PREFETCH S_EXEC TX TX_BUSY POWER_OFF REBOOT FAULT HALTED DIR "
    "S_BOOT S_IDLE S_ZERO_WRITE S_R0 S_W0"
).split()
ROWS = "PC IR A B ADDR DB D RB RB2 CTRL".split() + [f"x{i}" for i in range(32)]
SECTION = "led_panel"


def layout():
    return {
        "rows": [{"name": row, "nets": nets("LED_" + row + "_")} for row in ROWS],
        "control_lsb_first": CONTROL,
        "active_high": True,
    }


def inputs(probes):
    rows = {name: nets(name) for name in ("PC", "IR", "A", "B", "DB", "RB")}
    rows.update(
        ADDR=probes["address"],
        RB2=nets("RB2_"),
        D=nets("LED_DATA_"),
        CTRL=probes["lanes"] + [probes[n] for n in ("fetch", "read", "write", "second")]
        + CONTROL[8:],
        x0=[G] * 32,
    )
    return rows


def pairs(rows):
    for index, row in enumerate(rows):
        for bit, output in enumerate(row["nets"]):
            number = index * 32 + bit + 1
            yield row["name"], bit, output, f"RL{number}", f"LED{number}", f"LED_ANODE_{number}"


def share_data_taps(c):
    # Never split a 245 or SRAM bus. Put the LED receiver and slow GPIO
    # output/direction latches on the same isolated spur of each DB bit.
    shared = {}
    db = set(nets("DB"))
    for chip in c.netlist["chips"]:
        if chip["section"] != "gpio" or chip["model"] != "74HC74":
            continue
        for pin in ("1D", "2D"):
            src = chip["pins"][pin]
            if src in db:
                chip["pins"][pin] = shared.setdefault(src, "LED_SPUR_" + src)
    if not shared:
        return
    check(set(shared) == db, "incomplete DB buffer row")
    old, c.section = c.section, "led_spur"
    for base in range(0, 32, 8):
        pins = {"/OE1": G, "/OE2": G}
        for i in range(8):
            src = f"DB{base + i}"
            pins[f"A{i}"], pins[f"Y{i}"] = src, shared[src]
        c.chip("74ACT244", pins)
    c.section = old


def install(c, probes):
    """Load the datapath with logic inputs only. No time multiplexing or CPU writes."""
    from hc_fast_catalog import models

    c.parts.update(models())
    share_data_taps(c)
    old, c.section = c.section, SECTION
    panel = c.netlist["leds"] = layout()
    # Do not touch the shared four-row RFA/RFB buses or extend either
    # register clock. An independent inverter takes the same decoded write.
    rows = range(1, 32)
    c.gates("74HC04", [f"WRITE{i}_N" for i in rows], [f"LED_X{i}_CLK" for i in rows])
    # A single AC32 receiver per buffered writeback bit, then the normal ACT244 fanout pass.
    c.gates("74HC32", nets("RF_D"), nets("LED_DATA_"), [G] * 32)
    live = inputs(probes)
    if any(p["section"] == "led_spur" for p in c.netlist["chips"]):
        live["DB"] = nets("LED_SPUR_DB")
    for row in panel["rows"]:
        name, outputs = row["name"], row["nets"]
        if name not in live:
            c.register(nets("LED_DATA_"), outputs, f"LED_X{name[1:]}_CLK", G)
            continue
        for start in range(0, 32, 8):
            pins = {"/OE1": G, "/OE2": G}
            for i in range(8):
                pins[f"A{i}"] = live[name][start + i]
                pins[f"Y{i}"] = outputs[start + i]
            c.chip("74ACT244", pins)
    for _, _, output, ref, diode, anode in pairs(panel["rows"]):
        c.netlist["passives"].extend([
            dict(c.catalog["passives"]["10k"], model="10k", ref=ref, section=SECTION,
                 pins={"1": output, "2": anode}),
            dict(LED, model="KT-0603R", ref=diode, section=SECTION, pins={"A": anode, "K": G}),
        ])
    c.section = old


def verify(board, terminals):
    """Trace each LED back through its dedicated driver and the physical fanout trees."""
    panel = board["leds"]
    check(board.get("pipeline") and panel == layout(), "invalid LED panel layout")
    parts = {p["ref"]: p for p in board["passives"] if p["section"] == SECTION}
    check(len(parts) == len(ROWS) * 64, "missing or excess LED panel components")
    buffers, q, taps, clocks, branch = {}, {}, {}, {}, {}
    for chip in board["chips"]:
        p, model = chip["pins"], chip["model"]
        if chip["section"] == "led_spur":
            check(model == "74ACT244" and p["/OE1"] == p["/OE2"] == G, "invalid DB spur")
            for i in range(8):
                check(p[f"Y{i}"] == "LED_SPUR_" + p[f"A{i}"], "crossed DB spur")
        if chip["section"] in ("logic_distribution", "led_spur"):
            branch.update({p[f"Y{i}"]: p[f"A{i}"] for i in range(8)})
        if chip["section"] != SECTION:
            continue
        if model == "74ACT244":
            check(p["/OE1"] == p["/OE2"] == G, "disabled LED buffer")
            buffers.update({p[f"Y{i}"]: p[f"A{i}"] for i in range(8)})
        elif model == "74HC574":
            check(p["/OE"] == G, "disabled LED register")
            q.update({p[f"{i}Q"]: (p[f"{i}D"], p["CLK"]) for i in range(1, 9)})
        elif model == "74HC04":
            clocks.update({p[f"{i}Y"]: p[f"{i}A"] for i in range(1, 7)})
        elif model == "74AC32":
            taps.update({p[f"{i}Y"]: (p[f"{i}A"], p[f"{i}B"]) for i in range(1, 5)})
        else:
            raise ValueError("invalid LED driver")

    def root(net):
        seen = set()
        while net in branch:
            check(net not in seen, "loop in LED buffer tree")
            seen.add(net)
            net = branch[net]
        return net

    live = inputs(board["probes"])
    for bit in range(32):
        src, low = taps.get(f"LED_DATA_{bit}", (None, None))
        check(root(src) == f"RF_D{bit}" and low == G, f"LED data tap {bit}")
    for name, bit, out, resistor, diode, anode in pairs(panel["rows"]):
        r, led = parts.get(resistor, {}), parts.get(diode, {})
        check(r.get("model") == "10k" and r.get("pins") == {"1": out, "2": anode}
              and led.get("model") == "KT-0603R" and led.get("pins") == {"A": anode, "K": G}
              and terminals[anode] == terminals[out] == 2, f"LED circuit {name}[{bit}]")
        if name in live:
            check(root(buffers.get(out)) == live[name][bit], f"LED buffer {name}[{bit}]")
        else:
            data, clk = q.get(out, (None, None))
            check(root(data) == f"LED_DATA_{bit}" and clk == f"LED_X{name[1:]}_CLK"
                  and clocks.get(clk) == f"WRITE{name[1:]}_N", f"LED mirror {name}[{bit}]")
    count = len(panel["rows"]) * 32
    return dict(count=count, rows=len(ROWS), series_ohms=10000, mirror_packages=31*4,
                nominal_all_on_ma=round(count * (5.0-2.0) / 10, 2),
                worst_case_all_on_ma=round(count * 5.5 / 9.9, 2))


def write_map(board, path):
    drivers = {}
    for chip in board["chips"]:
        if chip["section"] == SECTION:
            for i, pin in enumerate(chip["physical"], 1):
                drivers[chip["pins"][pin]] = f"{chip['ref']}.{i}"
    with path.open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["row", "bit", "signal", "driver_pin", "output", "resistor", "diode", "anode"])
        for name, bit, out, r, led, anode in pairs(board["leds"]["rows"]):
            signal = CONTROL[bit] if name == "CTRL" else f"{name}[{bit}]"
            w.writerow([name, bit, signal, drivers[out], out, r, led, anode])
