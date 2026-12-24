"""Static load screening for TTL32 at the physical pin level.

Each possible driver sees every *other* pin on its net. This includes disabled
bus outputs and applies even when several pins belong to one package. The
reported capacitances are design budgets, not extracted layout measurements.
"""

import json
from collections import Counter, defaultdict
from typing import NamedTuple

from check74 import fast_models, pin_function
from pins74 import LIB, G, V

RESERVE_PF = 10
XO_RESERVE_PF = 5
ASSUMED_PF = 10
MEMORIES = {"SRAM512K", "FLASH512K"}
TRANSCEIVERS = {"74HC245", "74HCT245"}
BUFFERS = {"74HCT244", "74ACT244"}

# TI Ci is in the TYP column only (VCC=5 V, 25 C, VI at either rail).
# The ACT244 Co on page 6 is also typical only. Keep all of these separate
# from the capacitance budget used to decide how many receivers to drive.
FAST_INPUTS = {
    # Model: (revision, recommended operation page, electrical limits page, Ci pF)
    "74AC08": ("SCAS536F", 4, 5, 4.5),
    "74AC32": ("SCAS528H", 5, 6, 2.6),
    "74ACT244": ("SCAS517G", 4, 6, 2.5),
}

# TI input capacitance (Ci/CIN) pages for the exact revisions in timing74.
# Each has a 10 pF maximum. HC245 lists only DIR and /OE.
INPUT_PAGES = {
    "74HC283": 6,
    "74HC86": 5,
    "74HC08": 5,
    "74HC32": 6,
    "74HC04": 5,
    "74HC157": 5,
    "74HC138": 6,
    "74HC574": 5,
    "74HC245": 5,
}
# Only the indicated paths have a separate 150 pF switching table. The
# 50 pF delays must never be reused for the larger load.
ALT_LOGIC_NS = {
    "74HC157": dict(ab_y=47, sel_y=52, g_y=47, transition=53),
    "74HC574": dict(clk_q=66, enable=59, transition=53),
    "74HC245": dict(data=34, enable=67, transition=53),
}


class Pin(NamedTuple):
    name: str
    model: str
    pf: int
    drive: bool
    unknown: str = ""


def _catalog(board):
    def read(filename):
        return json.loads((LIB / filename).read_bytes())

    parts = read("74xx.json")["models"]
    parts["74HC74"] = read("74hc74.json")
    parts.update(read("hc_storage.json")["models"])
    parts.update(read("hc_clock.json")["models"])
    parts.update(fast_models(board))
    basic = read("timing74.json")
    extra = read("timing_hc_extra.json")["models"]
    sources = {}
    for name, part in parts.items():
        row = dict(mpn=part["mpn"], datasheet=part["datasheet"])
        if name in INPUT_PAGES:
            data = basic["models"][name]
            row.update(
                revision=data["revision"],
                input_cap_max_pf=10,
                input_page=INPUT_PAGES[name],
                output_load_pf=basic["output_load_pf"],
                timing_pages=data["pages"],
            )
        elif name in FAST_INPUTS:
            data = part["timing"]
            revision, operating_page, page, typ = FAST_INPUTS[name]
            if data["revision"] != revision or data["part_id"] != part["part_id"]:
                raise ValueError(f"unreviewed capacitance data for {name}")
            row.update(
                revision=revision,
                input_cap_typ_pf=typ,
                input_cap_assumed_pf=ASSUMED_PF,
                input_page=page,
                cap_test_c=25,
                cap_test_v=5,
                output_load_pf=50,
                operating_page=operating_page,
                input_transition_max_ns_per_v=8,
                timing_pages=data["pages"],
                timing_vcc_range_v=data["timing_vcc_range_v"],
                test_source_ohm=data["test_source_ohm"],
                test_pulse_rate_max_hz=data["test_pulse_rate_max_hz"],
                test_input_rise_fall_max_ns=data["test_input_rise_fall_max_ns"],
            )
            if name == "74ACT244":
                row.update(output_cap_typ_pf=8, output_cap_assumed_pf=ASSUMED_PF)
        elif name in extra:
            data = extra[name]
            row.update({k: data[k] for k in ("revision", "input_cap_max_pf", "output_load_pf")})
            row["timing_pages"] = data["pages"]
            if name in MEMORIES:
                row.update(
                    io_cap_max_pf=data["io_cap_max_pf"],
                    cap_test_c=data["cap_test_c"],
                    cap_test_mhz=data["cap_test_mhz"],
                )
            if name == "SRAM512K":
                row.update(
                    output_load_ttl=data["output_load_ttl"], z_load_pf=data["high_z_test_load_pf"]
                )
        elif name == "74HCT244":
            row.update(
                input_cap_max_pf=part["input_capacitance_max_pf"],
                input_page=5,
                output_load_pf=50,
                reference=part["timing"]["reference"],
            )
        elif name == "OSC":
            row.update(output_load_pf=part["load_pf"], timing_pages=[part["function_page"]])
        else:
            raise ValueError(f"missing load specification for {name}")
        if name in TRANSCEIVERS:
            row["input_cap_pins"] = ["DIR", "/OE"]
        if name in ALT_LOGIC_NS:
            row["alternate"] = dict(output_load_pf=150, page=6, max_ns=ALT_LOGIC_NS[name].copy())
        if name == "74HCT245":
            row["alternate"] = dict(page=7, **data["alternate_load"])
        if name == "74HCT244":
            timing = part["timing"]
            row["alternate"] = dict(
                output_load_pf=150,
                page=7,
                max_ns=dict(
                    data=timing["tpd_max_ns_at_150pf"],
                    enable=79,
                    transition=timing["transition_max_ns_at_150pf"],
                ),
            )
        sources[name] = row
    return parts, sources


def _pin(chip, pin, outputs, source):
    model, p = chip["model"], chip["pins"]
    name = chip["ref"] + "." + pin
    if model in MEMORIES and pin.startswith("DQ"):
        drive = p["/CE"] != V and p["/OE"] != V and p["/WE"] != G
        return Pin(name, model, source["io_cap_max_pf"], drive)
    if model in TRANSCEIVERS and pin not in ("DIR", "/OE"):
        # A fixed DIR restricts drive direction, never the physical capacitance.
        opposite = V if pin.startswith("A") else G
        drive = p["/OE"] != V and p["DIR"] != opposite
        return Pin(name, model, ASSUMED_PF, drive, "transceiver_io")
    if model == "OSC":
        if pin == "OUT":
            return Pin(name, model, 0, p["OE"] != G)
        return Pin(name, model, ASSUMED_PF, False, "osc_enable")
    if model in BUFFERS and pin.startswith("Y"):
        enabled = p["/OE1" if int(pin[1:]) < 4 else "/OE2"] != V
        if model == "74ACT244":
            return Pin(name, model, source["output_cap_assumed_pf"], enabled, "act_output")
        return Pin(name, model, ASSUMED_PF, enabled, "tristate_output")
    if pin in outputs:
        if model == "74HC574":
            return Pin(name, model, ASSUMED_PF, p["/OE"] != V, "tristate_output")
        return Pin(name, model, 0, True)
    if model in FAST_INPUTS:
        return Pin(name, model, source["input_cap_assumed_pf"], False, "ac_act_input")
    return Pin(name, model, source["input_cap_max_pf"], False)


def _collect(board, parts, sources):
    nets = defaultdict(list)
    ordinary = parts.keys() - MEMORIES - TRANSCEIVERS - BUFFERS - {"OSC"}
    outputs = {m: set(pin_function(m, "catalog")[1]) for m in ordinary}
    ignored = Counter()
    for chip in board["chips"]:
        model, pins = chip["model"], chip["pins"]
        if model not in parts or pins.keys() != set(parts[model]["pins"]):
            raise ValueError(f"{chip['ref']} unrecognized part or terminal set: {model}")
        for key in ("mpn", "part_id"):
            if key in chip and chip[key] != parts[model][key]:
                raise ValueError(f"{chip['ref']} incorrect {key} for {model}")
        for pin, net in pins.items():
            if net in (V, G):
                ignored["rail_pins"] += 1
            elif net.startswith("NC_"):
                ignored["nc_pins"] += 1
            else:
                nets[net].append(_pin(chip, pin, outputs.get(model, ()), sources[model]))
    return nets, ignored


def loads(board):
    """Return a JSON-safe report. net_pf is the largest external load per net.

    Compare each driver with its own timing table before reducing to a
    per-net result. A bus can have both TTL SRAM and CMOS buffer drivers.
    """
    parts, sources = _catalog(board)
    nets, ignored = _collect(board, parts, sources)
    ports = board.get("ports", {})
    external = set(ports.get("inputs", ())) | set(ports.get("inout", ()))
    headers = {net for c in board.get("connectors", ()) for net in c["pins"].values()}
    clock_refs = {c["ref"] for c in board["chips"] if c.get("section") == "clock"}
    net_pf, overloaded, budgets = {}, [], {}
    uncertain = defaultdict(set)
    memory = defaultdict(list)
    clock = {}
    overloaded_drivers = 0
    above_largest = 0
    overloaded_by_model = Counter()
    for net, pins in sorted(nets.items()):
        drivers = [p for p in pins if p.drive]
        if net in external:
            drivers.append(Pin("external", "external", 0, True))
            uncertain["external_source"].add(net)
        if net in headers:
            uncertain["connector"].add(net)
        if not drivers:
            uncertain["undriven"].add(net)
        # Only the directly driven oscillator trace gets the tighter budget.
        margin = XO_RESERVE_PF if any(p.model == "OSC" for p in drivers) else RESERVE_PF
        if margin != RESERVE_PF:
            budgets[net] = margin
        total = margin + sum(p.pf for p in pins)
        net_pf[net] = total - min((d.pf for d in drivers), default=0)
        for p in pins:
            if p.unknown and not (p.drive and len(drivers) == 1):
                uncertain[p.unknown].add(net)

        # Group equivalent drivers on the same physical net. Keep the pin
        # list to identify which table applies to each bus direction.
        groups = defaultdict(list)
        for d in drivers:
            if d.model != "external":
                groups[(d.model, total - d.pf)].append(d.name)
        excess = []
        for (model, pf), refs in sorted(groups.items()):
            spec = sources[model]
            limit = spec["output_load_pf"]
            if model in MEMORIES:
                devices = sum(p.model == model and ".DQ" in p.name for p in pins)
                memory[model].append(
                    dict(
                        net=net,
                        devices=devices,
                        load_pf=pf,
                        peer_pf=(devices - 1) * spec["io_cap_max_pf"],
                    )
                )
            if model == "OSC" or refs[0].split(".")[0] in clock_refs:
                clock[net] = dict(
                    driver=refs[0], load_pf=pf, limit_pf=limit, receivers=len(pins) - 1
                )
            if pf > limit:
                overloaded_drivers += len(refs)
                overloaded_by_model[model] += 1
                alternate = spec.get("alternate", {})
                paths = (
                    sorted(alternate["max_ns"]) if pf <= alternate.get("output_load_pf", 0) else []
                )
                excess.append(
                    dict(
                        model=model,
                        driver=refs[0],
                        drivers=refs,
                        load_pf=pf,
                        limit_pf=limit,
                        alternate_150pf_paths=paths,
                        largest_limit_pf=alternate.get("output_load_pf", limit),
                    )
                )
        if excess:
            excess.sort(key=lambda x: -x["load_pf"] / x["limit_pf"])
            assumed = any(net in v for v in uncertain.values())
            outside = any(row["load_pf"] > row["largest_limit_pf"] for row in excess)
            above_largest += int(outside)
            overloaded.append(
                dict(
                    net=net,
                    **excess[0],
                    other_drivers=excess[1:],
                    includes_unknown=assumed,
                    above_largest=outside,
                )
            )
    overloaded.sort(key=lambda x: (x["limit_pf"] - x["load_pf"], x["net"]))
    reasons = {
        "ac_act_input": (
            ASSUMED_PF,
            "TI AC08, AC32 and ACT244 Ci values at 5 V and 25 C are typical only.",
        ),
        "act_output": (
            ASSUMED_PF,
            "TI ACT244 Co is typically 8 pF at 5 V and 25 C, with no maximum specified.",
        ),
        "transceiver_io": (
            ASSUMED_PF,
            "The 245 Ci specification covers DIR and /OE only. A/B load is estimated.",
        ),
        "tristate_output": (ASSUMED_PF, "Disabled 574 or 244 output capacitance is unspecified."),
        "osc_enable": (ASSUMED_PF, "Oscillator OE input capacitance is unspecified."),
        "connector": (
            0,
            "Header stray capacitance is included in the route reserve. External equipment is excluded.",
        ),
        "external_source": (
            None,
            "The external source drive and its allowed load are unspecified.",
        ),
        "undriven": (None, "No active driver was identified. No output timing limit is available."),
    }
    unknowns = [
        dict(kind=k, assumed_pf=reasons[k][0], reason=reasons[k][1], count=len(v), nets=sorted(v))
        for k, v in sorted(uncertain.items())
    ]
    memory_buses = {}
    for model, rows in sorted(memory.items()):
        spec = sources[model]
        limit = spec["output_load_pf"]
        z_limit = spec.get("z_load_pf", limit)
        memory_buses[model] = dict(
            nets=len(rows),
            shared_nets=sum(r["devices"] > 1 for r in rows),
            max_devices=max(r["devices"] for r in rows),
            max_load_pf=max(r["load_pf"] for r in rows),
            max_peer_pf=max(r["peer_pf"] for r in rows),
            access_limit_pf=limit,
            access_overloaded=sum(r["load_pf"] > limit for r in rows),
            z_limit_pf=z_limit,
            z_overloaded=sum(r["load_pf"] > z_limit for r in rows),
            details=rows,
        )
    last = max(net_pf, key=net_pf.get, default=None)
    summary = dict(
        nets=len(net_pf),
        signal_pins=sum(map(len, nets.values())),
        **ignored,
        passive_pins=sum(len(c["pins"]) for c in board.get("passives", ())),
        connector_pins=sum(len(c["pins"]) for c in board.get("connectors", ())),
        max_net=last,
        max_pf=net_pf.get(last, 0),
        overloaded=len(overloaded),
        overloaded_drivers=overloaded_drivers,
        overloaded_by_model=dict(sorted(overloaded_by_model.items())),
        above_largest=above_largest,
        unknown_nets=len(set().union(*uncertain.values())),
    )
    return dict(
        net_pf=net_pf,
        summary=summary,
        overloaded=overloaded,
        unknowns=unknowns,
        memory_buses=memory_buses,
        clock_nets=clock,
        sources=sources,
        reserve_pf=RESERVE_PF,
        reserve_overrides_pf=budgets,
        assumptions=[
            "Each signal reserves 10 pF for routing, pads, pull-downs and test parasitics. Rails and unconnected pins are excluded.",
            "Place the oscillator immediately beside its load. Its trace reserves only 5 pF to keep the total at or below 15 pF. This layout target is unverified.",
            "A driving pin does not load itself. Other pins remain connected even in high impedance. Assumed capacitances are estimates without guaranteed bounds.",
            "Supply bypass capacitors do not load signals. Pull-down parasitics are within the routing reserve. DC drive current is a separate check.",
            "Overloaded means above the baseline output timing test load. The availability of a slower 150 pF table does not validate the baseline delay.",
            "The 150 pF logic limits use 4.5 V at -40 to 85 C. No 150 pF disable limit is assumed.",
            "Memory pin capacitances are characterized at 25 C and 1 MHz. SRAM access assumes one TTL load in addition to 30 pF. Its impedance transitions use 5 pF.",
        ]
        + (
            [
                "AC/ACT inputs and inactive ACT244 outputs use a 10 pF estimate per pin. The 5 V, 25 C typicals are not guaranteed maxima.",
                "The AC/ACT test pulse rate and edge times describe the timing fixture. Receiver slew (8 ns/V maximum) remains unverified.",
            ]
            if FAST_INPUTS.keys() & sources.keys()
            else []
        ),
    )
