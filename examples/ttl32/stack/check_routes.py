#!/usr/bin/env python3
"""Read back routed native TTL32 cards, frozen sheet terminals and IDC splices.

The native CLI must have reopened each board and written connectivity.json and
drc.json. This program neither invokes the router nor edits an input document.
"""

import argparse
import csv
import gc
import hashlib
import json
import math
import time
from collections import Counter, defaultdict
from pathlib import Path

if __package__:
    from . import check_escape, idc, pcbcraft as native
else:
    import check_escape
    import idc
    import pcbcraft as native

ROOT = Path(__file__).resolve().parents[1] / "results/idc"
NM = 1_000_000
RAILS = ("VCC", "GND")
COPPER = {"track", "via", "zone"}


def require(test, why):
    if not test:
        raise ValueError(why)


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    with path.open("rb") as fp:
        h = hashlib.sha256()
        for block in iter(lambda: fp.read(1024 * 1024), b""):
            h.update(block)
        return h.hexdigest()


def rows(path):
    with path.open(newline="") as source:
        return list(csv.DictReader(source))


def save(path, items, fields):
    keys = list(dict.fromkeys([*fields, *(k for row in items for k in row)]))
    temp = path.with_suffix(".csv.tmp")
    with temp.open("w", newline="") as f:
        out = csv.DictWriter(f, keys, lineterminator="\n")
        out.writeheader()
        out.writerows(items)
    temp.replace(path)


def board_ids(cards):
    ids = [c["id"] for c in cards]
    require(ids and ids == [f"B{i + 1:02}" for i in range(len(ids))], "nonconsecutive board IDs")
    return ids


def numeric(row, *fields):
    return {key: json.loads(v) if key in fields else v for key, v in row.items()}


def check_table(path, expected):
    actual = rows(path)
    require(len(actual) == len(expected), f"{path.name}: row count")
    for i, (got, want) in enumerate(zip(actual, expected), 2):
        require(got == {k: str(v) for k, v in want.items()}, f"{path.name}:{i}: mismatch")


def replay_loom(link, cards, ends, units, layout, pins, record):
    towers = None
    if "towers" in record["csv_sha256"]:
        mounts = [
            numeric(row, "level", "x_mm", "y_mm", "z_mm") for row in rows(link / "towers.csv")
        ]
        require([m["board"] for m in mounts] == board_ids(cards), "invalid tower order")
        towers = {m["board"]: m for m in mounts}
        require(
            len(set((m["tower"], m["level"]) for m in mounts)) == len(cards), "duplicate tower slot"
        )
        require(
            all(
                1 <= m["level"] <= record["max_cards_per_tower"] <= 15
                and m["z_mm"] == layout["pitch_mm"] * (1 - m["level"])
                for m in mounts
            ),
            "tower pitch",
        )
    nets, joints, jumpers, labels, cuts = idc.loom(ends, len(cards) // 2, towers=towers)
    cables, _ = idc.exits(units, layout, towers=towers)
    require(cables == read(link / "exits.json")["cables"], "cable exit geometry")
    wires = idc.fanout(cables, pins, labels)
    tables = dict(
        nets=nets,
        joints=joints,
        jumpers=jumpers,
        wiremap=wires,
        boundaries=cuts,
        raceways=idc.raceways(cuts),
        cables=[{k: v for k, v in c.items() if k != "points"} for c in cables],
    )
    for name, table in tables.items():
        check_table(link / (name + ".csv"), table)
    # Trace the same wire ends independently, without trusting net order or labels.
    idc.continuity(wires, pins, joints, jumpers)
    counts = dict(
        boards=len(cards),
        contacts_per_pair=len(idc.PINS),
        signals_per_pair=len(idc.SIGNALS),
        gnd_per_pair=len(idc.GND),
        vcc_per_pair=len(idc.VCC),
        fitted_pairs=len(units),
        networks=len(nets),
        joints=len(joints),
        jumpers=len(jumpers),
        signal_terminals=len(labels),
        ground_terminals=len(idc.GND) * len(units),
        supply_terminals=len(idc.VCC) * len(units),
        insulated_ends=sum(p["kind"] == "spare" for p in pins),
    )
    for name, expected in counts.items():
        require(record[name] == expected, f"harness count mismatch: {name}")
    require(len(pins) == len(wires) == len(units) * len(idc.PINS), "incomplete IDC wire table")


def ribbon(root):
    original = root / "connected"
    link = root / "interconnect"
    record = read(link / "review.json")
    hashes = read(original / "inputs.json")
    require(record["pad_source"] == "installed library", "not an installed connector")
    require(
        {
            "placements",
            "pinout",
            "wiremap",
            "joints",
            "jumpers",
            "nets",
            "capacity",
            "cables",
            "boundaries",
            "raceways",
        }
        <= record["csv_sha256"].keys(),
        "incomplete harness digests",
    )
    for name, digest in record["csv_sha256"].items():
        require(sha(link / (name + ".csv")) == digest, f"changed harness table {name}")
    for f in (link / "placements.csv", link / "pinout.csv", root / "layout.json"):
        require(sha(f) == hashes[f.name], "changed native input " + f.name)
    require(
        sha(root / "interboard.csv") == record["interboard_sha256"], "changed cross-board source"
    )
    cards, points, digest = idc.source(root)
    layout = read(root / "layout.json")
    ids = board_ids(cards)
    require(record["layout_sha256"] == digest, "loom built for a different layout")
    require(
        record["pin_assignment_passed"] and record["logical_splice_continuity_passed"],
        "harness review failed",
    )
    units = [numeric(r, "rotation", "x", "y", "w", "h") for r in rows(link / "placements.csv")]
    pins = [numeric(r, "mate_pin", "pin", "x", "y") for r in rows(link / "pinout.csv")]
    selected = {bid: [] for bid in ids}
    for u in units:
        selected[u["board"]].append(int(u["ref"][-2:]) - 1)
    models = read(original / "models.json")
    ends = idc.audit(
        cards, points, units, pins, idc.sites(models[idc.PART]), layout, selected=selected
    )
    replay_loom(link, cards, ends, units, layout, pins, record)
    positions = defaultdict(dict)
    terminals = defaultdict(dict)
    for p in rows(link / "placements.csv"):
        positions[p["board"]][p["ref"]] = p
    for p in pins:
        terminals[p["board"]][p["ref"] + "-" + str(p["pin"])] = p
    require(set(positions) == set(ids), "missing connector on one or more boards")
    graph = {
        net: {bid: f"{ref}-{pin}" for bid, (ref, pin) in branches.items()}
        for net, branches in ends.items()
    }
    cross = defaultdict(dict)
    for row in rows(original / "interboard.csv"):
        n, bid = row["net"], row["board"]
        if n in RAILS:
            continue
        require(row["connector_pins"] == graph[n][bid], f"unexpected end of {n} on {bid}")
        require(bid not in cross[n], f"duplicate {n} on {bid}")
        cross[n][bid] = set(row["device_pins"].split()) | {row["connector_pins"]}
    require(
        set(cross) == set(graph) and all(set(cross[n]) == set(graph[n]) for n in graph),
        "incomplete native cross-board netlist",
    )
    return positions, terminals, cross


def original_pins(root, terminals, cross):
    """Reconstruct physical pin numbers and every LED bit from the circuit, before partitioning."""
    layout = read(root / "layout.json")
    assembly = read(root / "assembly-check.json")
    cards = layout["boards"]
    source = root.parent / "led-quick12"
    require(
        sha(source / "board.json")
        == layout["source_sha256"]
        == read(root / "connected/inputs.json")["board.json"],
        "circuit source changed",
    )
    require(
        assembly["geometry_passed"] and board_ids(assembly["boards"]) == board_ids(cards),
        "layout check changed",
    )
    circuit = read(source / "board.json")
    parts = [p for group in ("chips", "connectors", "passives") for p in circuit[group]]
    by_ref = {p["ref"]: p for p in parts}
    require(len(parts) == len(by_ref) == assembly["part_count"], "circuit inventory mismatch")
    lamps = rows(source / "led-map.csv")
    leds = {r["output"]: r for r in lamps}
    groups = circuit["leds"]["rows"]
    require(
        len(groups) == assembly["led_rows"] and len(groups) * 32 == len(lamps) == len(leds),
        "LED count changed",
    )
    wanted = {}
    for group in groups:
        row = group["name"]
        require(row not in wanted and len(group["nets"]) == 32, "invalid LED word")
        wanted[row] = []
        for bit, output in enumerate(group["nets"]):
            lamp = leds[output]
            require(lamp["row"] == row and int(lamp["bit"]) == bit, "LED bit mismatch")
            wanted[row].append(lamp["diode"])
    expected = {}
    active = defaultdict(lambda: defaultdict(set))
    for card in cards:
        bid = card["id"]
        refs = {p["ref"] for p in card["parts"]}
        for row in card["led_rows"]:
            require(
                row["bits"] == wanted.pop(row["name"]) and set(row["bits"]) <= refs,
                f"{bid}: LED placement",
            )
        pins = {}
        for placement in card["parts"]:
            ref = placement["ref"]
            part = by_ref.pop(ref)
            require(part["model"] == placement["model"], f"{ref} changed part")
            for index, net in native.pinmap(part).items():
                name = f"{ref}-{index}"
                pins[name] = net
                if net and net not in RAILS:
                    active[net][bid].add(name)
        for name, row in terminals[bid].items():
            require(name not in pins, "overlapping IDC and device names")
            pins[name] = row["net"]
            if row["kind"] == "signal":
                net = row["net"]
                require(active[net][bid], f"orphan {name}")
                active[net][bid].add(name)
        expected[bid] = pins
    require(not by_ref and not wanted, "unplaced components or LED rows")
    require(
        {net: ends for net, ends in active.items() if len(ends) > 1} == cross,
        "interboard taps differ from original circuit",
    )
    return expected, leds


def verify_fixed(before, after, *, four=False):
    for key in ("board_thickness_nm", "design_id", "source_sheet", "models"):
        require(before[key] == after[key], f"changed {key}")
    require(before["board_thickness_nm"] == 1600000, "incorrect board thickness")
    require(before["rules"] == after["rules"], "changed design rules")
    frozen = {o["id"]: o for o in before["objects"] if o["type"] not in COPPER | {"keepout"}}
    placed = {o["id"]: o for o in after["objects"] if o["type"] not in COPPER | {"keepout"}}
    if frozen != placed:
        delta = [
            (frozen.get(k) or placed[k]).get("name", k)
            for k in frozen.keys() | placed.keys()
            if frozen.get(k) != placed.get(k)
        ]
        raise ValueError(f"{len(delta)} changed or missing objects including {delta[:4]}")
    outline = [o for o in placed.values() if o["type"] == "outline"]
    require(
        len(outline) == 1
        and set(map(tuple, outline[0]["points"]))
        == {(x * NM, y * NM) for x in (0, 100) for y in (0, 100)},
        "wrong board outline",
    )
    require(sum(o.get("mount") == "np_thru_hole" for o in placed.values()) == 4, "wrong hole count")
    stack = after["layers"]
    if four:
        require(
            stack == before["layers"]
            and [(x["name"], x["role"]) for x in stack]
            == [("F.Cu", "signal"), ("In1.Cu", "ground"), ("In2.Cu", "power"), ("B.Cu", "signal")],
            "fixed four-layer stack changed",
        )
        require(after["rules"] == native.RULES, "four-layer routing rules changed")
    layers = {s["name"]: s for s in stack}
    require(
        len(stack) == len(layers) >= len(before["layers"])
        and stack[0]["name"] == "F.Cu"
        and stack[-1]["name"] == "B.Cu",
        "invalid stack",
    )
    require(all(a["z_nm"] < b["z_nm"] for a, b in zip(stack, stack[1:])), "layers out of order")

    def barriers(data, layer):
        return Counter(
            json.dumps({k: v for k, v in o.items() if k not in ("id", "layer")}, sort_keys=True)
            for o in data["objects"]
            if o["type"] == "keepout" and o["layer"] == layer
        )

    reference = barriers(before, "F.Cu")
    require(reference, "missing reference keepouts")
    for name in layers:
        require(not (reference - barriers(after, name)), f"reduced mounting keepouts on {name}")
    return layers


def verify_pads(before, data, base, bid, positions, terminals):
    sheet = read(base / "sheet.netlist.json")
    require(read(base / "sheet.erc.json")["valid"], "frozen ERC failed")
    pads = {o["name"]: o for o in data["objects"] if o["type"] == "pad" and o.get("parent")}
    fps = {o["name"]: o for o in data["objects"] if o["type"] == "footprint"}
    require(
        len(pads) == sum(o["type"] == "pad" and bool(o.get("parent")) for o in data["objects"]),
        "duplicate pad",
    )
    require(len(fps) == sum(o["type"] == "footprint" for o in data["objects"]), "duplicate part")
    needed = {
        p["name"]: p["net"]
        for p in before["objects"]
        if p["type"] == "pad" and p.get("parent") and p["net"]
    }
    nc = native.compare_nets(data, sheet, needed)
    schematic = read(base / (bid + ".SchDoc"))["data"]
    symbols = {o["name"]: o for o in schematic["objects"] if o["type"] == "component"}
    require(
        schematic["design_id"] == data["source_sheet"] and symbols.keys() == fps.keys(),
        "sheet reference set mismatch",
    )
    for ref, fp in fps.items():
        require(
            fp["source_instance"] == symbols[ref]["id"]
            and fp["model_key"] == symbols[ref]["model_key"],
            f"{ref} changed symbol",
        )
    nc_xy = Counter((o["x"], o["y"]) for o in schematic["objects"] if o["type"] == "no_connect")
    actual = Counter(
        tuple(pin["xy_nm"])
        for net in sheet["nets"]
        for pin in net["pins"]
        if pads[pin["reference"] + "-" + pin["pin"]].get("intentional_nc")
    )
    require(nc_xy == actual and sum(actual.values()) == nc, "sheet NC markers disagree")
    require({k for k in fps if k.startswith("JX")} == positions.keys(), "wrong connectors")
    require({k for k in pads if k.startswith("JX")} == terminals.keys(), "missing IDC pads")
    for ref, pose in positions.items():
        o = fps[ref]
        require(
            (o["x"], o["y"], o["rotation"], o["layer"])
            == (
                round(float(pose["x"]) * NM),
                round(float(pose["y"]) * NM),
                int(pose["rotation"]),
                pose["side"].title() + " Layer",
            ),
            f"{ref} changed placement",
        )
    for name, r in terminals.items():
        p = pads[name]
        require(
            (p["net"], p["x"], p["y"])
            == (r["net"], round(float(r["x"]) * NM), round(float(r["y"]) * NM)),
            f"{name} wrong cable contact",
        )
    nets = defaultdict(set)
    for name, p in pads.items():
        ref, pin = name.rsplit("-", 1)
        require(p["parent"] == fps[ref]["id"] and p["number"] == pin, f"wrong parent of {name}")
        if p["net"]:
            nets[p["net"]].add(name)
    return nets, {
        "parts": len(fps),
        "pins": len(pads),
        "wired": len(needed),
        "intentional_nc": nc,
        "named_nc": sum(k.startswith("NC_") for k in nets),
        "headers": len(positions),
        "idc_pads": len(terminals),
    }


def copper(data, layers, nets, *, four=False):
    rules = data["rules"]
    classes = {n: v["min_track_width"] for v in rules["net_classes"] for n in v["nets"]}
    tally = Counter()
    length = Counter()
    widths = Counter()
    per_layer = Counter()
    spine = Counter()
    pwr_widths = Counter()
    active = set()
    for obj in data["objects"]:
        kind = obj["type"]
        if kind not in COPPER:
            continue
        net = obj["net"]
        require(net in nets and not net.startswith("NC_"), f"orphan or NC copper on {net}")
        active.add(net)
        layer = {"Top Layer": "F.Cu", "Bottom Layer": "B.Cu"}.get(obj["layer"], obj["layer"])
        require(layer in layers, f"{net} unknown layer {layer}")
        tally[kind] += 1
        if kind == "track":
            require(
                obj["width"] >= max(rules["min_track_width"], classes.get(net, 0)), f"narrow {net}"
            )
            if four:
                require(
                    obj["width"] >= (250000 if net in RAILS else 175000),
                    f"reduced track width on {net}",
                )
            width = obj["width"] / NM
            widths[width] += 1
            per_layer[layer] += 1
            if net in RAILS:
                pwr_widths[width] += 1
            length[layer] += math.hypot(obj["x2"] - obj["x"], obj["y2"] - obj["y"]) / NM
        elif kind == "via":
            require(
                obj["drill"] >= rules["min_drill"]
                and obj["diameter"] >= rules["min_via_diameter"]
                and obj["diameter"] - obj["drill"] >= 2 * rules["min_annular_ring"],
                f"undersize via on {net}",
            )
            require(
                len(set(obj["layers"])) >= 2 and set(obj["layers"]) <= layers.keys(),
                f"unknown via span on {net}",
            )
            spine["/".join(obj["layers"])] += 1
        elif kind == "zone":
            require(obj.get("filled") and obj.get("filled_polygons"), f"empty zone {net}")
            require(obj["clearance"] >= rules["clearance"], f"reduced zone clearance on {net}")
    return active, {
        "layers": len(layers),
        "tracks": tally["track"],
        "vias": tally["via"],
        "zones": tally["zone"],
        "length_mm": round(sum(length.values()), 4),
        "layer_length_mm": {k: round(v, 4) for k, v in length.items()},
        "widths_mm": dict(widths),
        "power_widths_mm": dict(pwr_widths),
        "tracks_by_layer": dict(per_layer),
        "via_spans": dict(spine),
    }


def reports(folder, doc, objects, nets, active, record):
    conn = read(folder / "connectivity.json")
    drc = read(folder / "drc.json")
    require(
        conn["revision"] == doc["revision"] == drc["revision"]
        and conn["document_id"] == drc["document_id"],
        "stale CLI report pair",
    )
    summary = {}
    if (folder / "summary.json").is_file():
        summary = read(folder / "summary.json")
        if "pcb_sha256" in summary:
            require(summary["pcb_sha256"] == record["pcb_sha256"], "stale reopening summary")
            record["summary_sha_matches"] = True
    require(conn["complete"] and not conn["limitations"], "incomplete connectivity check")
    require(drc["engine"] == "pcbcraft", "expected PCBCraft DRC")
    require(
        all(d["severity"] in {"error", "warning", "info"} for d in drc["diagnostics"]),
        "unknown DRC severity",
    )
    state = {r["name"]: r for r in conn["nets"]}
    require(
        len(state) == len(conn["nets"]) and set(state) == nets.keys(),
        "missing or duplicate reported nets",
    )
    air = Counter(a["net"] for a in conn["airwires"])
    require(not air.keys() - state.keys(), "unlisted open net")
    require(
        sum(air.values()) == conn["unconnected_count"] == drc["unconnected_count"],
        "airwire totals disagree",
    )
    require(conn["fully_connected"] == (not air), "wrong connection flag")
    for name, s in state.items():
        require(
            s["component_count"] == s["unconnected_count"] + 1 == air[name] + 1,
            f"incorrect open count {name}",
        )
        if len(nets[name]) > 1 and not air[name]:
            require(name in active, f"{name} reported joined but no copper")
    errors = [d for d in drc["diagnostics"] if d["severity"] == "error"]
    warnings = [d for d in drc["diagnostics"] if d["severity"] == "warning"]
    require(drc["valid"] == (not errors), "DRC status mismatch")
    require(
        Counter(d["net"] for d in errors if d["code"] == "UNROUTED") == air,
        "DRC open nets disagree",
    )
    failed = []
    for a in conn["airwires"]:
        terminals = []
        for tag in ("from", "to"):
            p = a[tag]
            o = objects[p["object_id"]]
            require(o.get("net") == a["net"], f"unknown endpoint {o['id']}")
            terminals.append(o.get("name", o["id"]))
        failed.append((a["net"], "UNROUTED", "error", " → ".join(terminals)))
    for d in drc["diagnostics"]:
        if d["code"] != "UNROUTED":
            failed.append((d.get("net", ""), d["code"], d["severity"], d.get("message", "")))
    record.update(
        nets=len(state),
        open_nets=len(air),
        airwires=sum(air.values()),
        drc_errors=len(errors),
        warnings=len(warnings),
        drc_codes=dict(Counter(d["code"] for d in drc["diagnostics"])),
        reported_revision=doc["revision"],
    )
    for key, expected in (
        ("revision", doc["revision"]),
        ("unconnected_count", sum(air.values())),
        ("errors", len(errors)),
        ("warnings", len(warnings)),
        ("codes", record["drc_codes"]),
    ):
        if key in summary:
            require(summary[key] == expected, f"stale summary {key}")
    if "planes" in summary:
        require(
            {row["net"] for row in summary["planes"]} == set(RAILS), "plane net inventory changed"
        )
        outer = [row for row in summary["planes"] if row["layer"] in ("F.Cu", "B.Cu")]
        inner = [row for row in summary["planes"] if row not in outer]
        require(
            len(inner) == 2
            and {p["net"] for p in inner} == set(RAILS)
            and len({p["layer"] for p in summary["planes"]}) == len(summary["planes"]),
            "missing or duplicate plane",
        )
        record.update(
            outer_plane_coverage={row["layer"]: row["coverage"] for row in outer},
            outer_contacts_checked=sum(row["same_net_vias"] for row in outer),
            outer_contacts_made=sum(row["contacted_vias"] for row in outer),
            plane_seams_ok=summary.get("plane_seams_ok", True),
            power_vias_ok=summary["power_vias_ok"],
            plane_coverage={row["net"]: row["coverage"] for row in inner},
            power_vias_checked=sum(row["same_net_vias"] for row in inner),
            power_vias_contacted=sum(row["contacted_vias"] for row in inner),
        )
        for row in summary["planes"]:
            n = row["net"]
            require(
                row["component_count"] == state[n]["component_count"],
                f"{n} stale plane contact report",
            )
            if row in inner and not row["all_vias_contacted"]:
                failed.append(
                    (n, "POWER_CONTACT", "error", "Missing, partial or foreign via contact")
                )
            if not row.get("seam_ok", True):
                failed.append(
                    (n, "PLANE_SEAM", "error", "Insufficient shared width between plane regions")
                )
        require(
            summary["power_vias_ok"] == all(p["all_vias_contacted"] for p in inner),
            "inconsistent power contacts",
        )
        require(
            record["plane_seams_ok"] == all(p.get("seam_ok", True) for p in summary["planes"]),
            "inconsistent plane seams",
        )
    return {n for n in nets if not air[n]}, failed


def channels(nets, joined, leds, bid):
    result = []
    for name, m in leds.items():
        if name not in nets:
            continue
        driver, pin = m["driver_pin"].split(".")
        r = m["resistor"]
        d = m["diode"]
        anode = m["anode"]
        require(
            nets[name] == {driver + "-" + pin, r + "-1"}
            and nets[anode] == {r + "-2", d + "-1"}
            and d + "-2" in nets["GND"],
            f"wrong LED chain {d}",
        )
        require(
            all(any(k.startswith(driver + "-") for k in nets[rail]) for rail in RAILS),
            f"{driver} missing rails",
        )
        result.append(
            dict(
                board=bid,
                **m,
                driver_to_resistor=name in joined,
                resistor_to_anode=anode in joined,
                gnd="GND" in joined,
                vcc="VCC" in joined,
                joined={name, anode, *RAILS} <= joined,
            )
        )
    return result


def check_four(folder, source, data, nets, info):
    plan, digest = native.frozen_plan(folder, require_four_layers=True)
    require(digest == read(source / "validation.json")["plan_sha256"], "changed plan digest")
    for name in ("requirements.json", "plan.json", "project.json"):
        require(sha(folder / name) == sha(source / name), f"changed {name}")
    require(
        set(plan["required_nets"]) == set(nets)
        and plan["required_pins"] == {pin: net for net, pins in nets.items() for pin in pins},
        "PCB differs from required pins",
    )
    summary = read(folder / "summary.json")
    require(
        info.get("summary_sha_matches")
        and summary["board"] == folder.name
        and summary["layers"] == [layer["name"] for layer in data["layers"]]
        and summary["tracks"] == info["tracks"]
        and summary["vias"] == info["vias"],
        "four-layer summary mismatch",
    )
    for name in (
        "project.json",
        "plan.json",
        "requirements.json",
        folder.name + ".SchDoc",
        "routes.json",
    ):
        require(
            sha(folder / name) == summary["companions"][name], f"stale project companion {name}"
        )
    require(
        summary["board_area_mm2"] == 10000
        and summary["power_nets_joined"] == (not summary["power_gaps"]),
        "inconsistent plane summary",
    )
    areas = Counter()
    power_vias = defaultdict(set)
    for o in data["objects"]:
        if o["type"] == "zone":
            require(o["remove_islands"] and not o["thermal_deficits"], "unverified copper fill")
            areas[o["layer"], o["net"]] += o["area_mm2"]
        if o["type"] == "via" and o["net"] in RAILS:
            power_vias[o["net"]].add(o["id"])
    policy = plan["policy"]["copper_pour"]
    target = policy["layers"]
    require(
        policy["required"] and set(target) == {layer["name"] for layer in data["layers"]},
        "incomplete copper plan",
    )
    coverage = {name: areas[name, rule["net"]] / 10000.0 for name, rule in target.items()}
    required_planes = {"In1.Cu": "GND", "In2.Cu": "VCC", "F.Cu": "GND", "B.Cu": "GND"}
    require({k: v["net"] for k, v in target.items()} == required_planes, "changed reference planes")
    failed = []
    for name in sorted(required_planes.keys() - {p["layer"] for p in summary["planes"]}):
        failed.append(
            (required_planes[name], "MISSING_PLANE", "error", f"Missing {name} plane or its audit")
        )
    for plane in summary["planes"]:
        name, net = plane["layer"], plane["net"]
        limit = 0.1 if name in ("F.Cu", "B.Cu") else 0.6
        require(
            target[name]["net"] == net
            and plane["same_net_vias"] == len(power_vias[net])
            and math.isclose(plane["coverage"], coverage[name], abs_tol=1e-7)
            and math.isclose(plane["area_mm2"], areas[name, net], abs_tol=1e-5)
            and plane["min_coverage"] == target[name]["min_coverage"] >= limit,
            f"{name} plane geometry or contacts differ",
        )
        if not plane["coverage_ok"] or coverage[name] < target[name]["min_coverage"]:
            failed.append((net, "PLANE_COVERAGE", "error", f"{name} coverage {coverage[name]:.4f}"))
        absent = set(plane["missing_contact"])
        partial = set(plane["partial_contact"])
        require(
            (absent | partial) <= power_vias[net]
            and plane["contacted_vias"] == len(power_vias[net] - absent),
            "invalid via detail",
        )
        if plane["foreign_overlap"] or plane["span_excludes_plane"]:
            failed.append((net, "PLANE_VIA", "error", f"Defective via contact on {name}"))
        if name in ("F.Cu", "B.Cu"):
            # Surface fills may stop short of an individual GND via. Each face still
            # needs a fully contacted plated path back to the dedicated ground plane.
            stitches = len(power_vias[net] - absent - partial)
            if not stitches or plane.get("stitching_vias", stitches) != stitches:
                failed.append((net, "PLANE_STITCH", "error", f"No valid anchors on {name}"))
            info.setdefault("outer_stitching_vias", {})[name] = stitches
        elif absent or partial:
            failed.append((net, "PLANE_VIA", "error", f"Defective via contact on {name}"))
    for field in ("outer_coverage_ok", "ground_stitching_ok"):
        if not summary.get(field, True):
            failed.append(("GND", "LAYOUT_CHECK", "error", field))
    for test in (
        "plane_seams_ok",
        "power_vias_ok",
        "inner_coverage_ok",
        "power_nets_joined",
        "layout_checks_ok",
    ):
        if not summary[test]:
            failed.append(("", "LAYOUT_CHECK", "error", test))
    info.update(
        plan_sha256=digest,
        copper_coverage={k: round(v, 8) for k, v in coverage.items()},
        coverage_targets_met=all(coverage[k] >= v["min_coverage"] for k, v in target.items()),
    )
    return failed


def board(
    root, results, bid, expected, positions, terminals, cross, leds, *, four=False, source_pins=None
):
    folder = results / bid
    source = root / "connected" / bid
    sch = bid + ".SchDoc"
    pcb = bid + ".PcbDoc"
    require(
        sha(folder / sch) == sha(source / sch) == expected["schematic_sha256"],
        "schematic hash differs",
    )
    require(sha(source / pcb) == expected["pcb_sha256"], "frozen PCB hash differs")
    before = read(source / pcb)["data"]
    raw = (folder / pcb).read_bytes()
    info = {
        "board": bid,
        "pcb_sha256": hashlib.sha256(raw).hexdigest(),
        "schematic_sha256": expected["schematic_sha256"],
        "connectivity_sha256": sha(folder / "connectivity.json"),
        "drc_sha256": sha(folder / "drc.json"),
    }
    # Native triangle arrays are acyclic. Avoid repeatedly scanning millions of
    # coordinates during parsing; restore the caller's GC state on all paths.
    collect = gc.isenabled()
    gc.disable()
    try:
        doc = json.loads(raw)
    finally:
        if collect:
            gc.enable()
    del raw
    require(doc["kind"] == "pcb", "wrong native document")
    data = doc["data"]
    layers = verify_fixed(before, data, four=four)
    nets, inventory = verify_pads(before, data, source, bid, positions, terminals)
    require(
        inventory["pins"] == expected["terminals"]
        and inventory["intentional_nc"] == expected["intentional_nc"]
        and inventory["wired"] == expected["wired_netlist"]
        and inventory["idc_pads"] == expected["checked_connector_centres"],
        "terminal count mismatch",
    )
    info.update(inventory)
    if source_pins is not None:
        actual = {
            o["name"]: o["net"] for o in data["objects"] if o["type"] == "pad" and o.get("parent")
        }
        require(source_pins == actual, "endpoint differs from original circuit or loom")
    active, stats = copper(data, layers, nets, four=four)
    info.update(stats)
    objects = {o["id"]: o for o in data["objects"]}
    require(len(objects) == len(data["objects"]), "duplicate object UUID")
    joined, failed = reports(folder, doc, objects, nets, active, info)
    require(set(RAILS) <= nets.keys(), "missing power rails")
    if four:
        failed.extend(check_four(folder, source, data, nets, info))
    for n, branches in cross.items():
        if bid in branches:
            require(nets[n] == branches[bid], f"local pin set mismatch {n}")
    lamp = channels(nets, joined, leds, bid)
    info.update(
        leds=len(lamp),
        leds_joined=sum(r["joined"] for r in lamp),
        vcc_joined="VCC" in joined,
        gnd_joined="GND" in joined,
        status="FAIL" if any(severity == "error" for _, _, severity, _ in failed) else "PASS",
    )
    inventory = []
    for p in data["objects"]:
        if p["type"] != "pad" or not p.get("parent"):
            continue
        net = p["net"]
        status = (
            "intentional_nc"
            if not net
            else "single"
            if len(nets[net]) == 1
            else "joined"
            if net in joined
            else "open_net"
        )
        inventory.append(
            {
                "board": bid,
                "ref_pin": p["name"],
                "net": net,
                "status": status,
                "native_pad_id": p["id"],
                "x_nm": p["x"],
                "y_nm": p["y"],
                "layer": p["layer"],
            }
        )
    return info, joined, failed, lamp, inventory


def ready_cards(results, ids, wait_seconds):
    """Consume atomically published projects during a batch, with a bounded wait."""
    remaining = list(ids)
    deadline = time.monotonic() + wait_seconds
    while remaining:
        if time.monotonic() >= deadline:
            yield from remaining
            return
        ready = [bid for bid in remaining if (results / bid / "summary.json").is_file()]
        if not ready:
            time.sleep(2)
        for bid in ready:
            remaining.remove(bid)
            yield bid


def run(root, results, out, *, four=False, wait_seconds=0):
    original = root / "connected"
    require(
        out.resolve() not in {original.resolve(), (root / "interconnect").resolve()},
        "invalid output directory",
    )
    positions, terminals, cross = ribbon(root)
    pre = read(original / "pin-audit.json")
    expected = {row["board"]: row for row in pre["boards"]}
    cards = read(root / "layout.json")["boards"]
    ids = board_ids(cards)
    link = read(root / "interconnect/review.json")
    validation = read(original / "validation.json")
    require(
        pre["match"] and [r["board"] for r in pre["boards"]] == ids,
        "native pin audit board mismatch",
    )
    require([r["board"] for r in validation] == ids, "native validation board mismatch")
    require(read(original / "installed.json")["release_revision"] == 17, "not the R17 baseline")
    four = (
        four
        or any(r.get("manufacturing") == "required" for r in validation)
        or "towers" in link["csv_sha256"]
    )
    if four:
        require(
            all(
                r["manufacturing"] == "required" and r["layer_count"] == 4 and not r["erc"]
                for r in validation
            ),
            "invalid four-layer baseline",
        )
        require(
            link["model_snapshot_sha256"] == sha(original / "models.json"),
            "changed component model snapshot",
        )
    for name in ("terminals", "wired_netlist", "intentional_nc", "checked_connector_centres"):
        require(
            pre["totals"][name] == sum(row[name] for row in pre["boards"]),
            f"stale pin audit total {name}",
        )
    source_pins, leds = original_pins(root, terminals, cross)
    require(
        sum(map(len, source_pins.values())) == pre["totals"]["terminals"]
        and sum(map(len, terminals.values())) == pre["totals"]["checked_connector_centres"],
        "incorrect original pin totals",
    )
    details = []
    passed = {}
    issues = []
    channels_checked = []
    endpoints = []

    def issue(bid, name, code, severity, message):
        issues.append(
            {"board": bid, "net": name, "code": code, "severity": severity, "message": message}
        )

    extras = sorted(
        p.name for p in results.glob("B[0-9]*") if p.is_dir() and p.name not in expected
    )
    if extras:
        issue("*", "", "BOARD_SET", "error", f"unexpected boards {extras}")
    geometry = {}
    for bid in ready_cards(results, ids, wait_seconds):
        try:
            info, joined, failed, strip, pads = board(
                root,
                results,
                bid,
                expected[bid],
                positions[bid],
                terminals[bid],
                cross,
                leds,
                four=four,
                source_pins=source_pins[bid],
            )
            if four:
                card = check_escape.inspect(
                    results / bid / (bid + ".PcbDoc"), True, check_components=True
                )
                geometry[bid] = card
                require(card["pcb_sha256"] == info["pcb_sha256"], "copper changed during readback")
                require(not card["issues"], f"copper geometry {card['issues']}")
                require(
                    card["inner_plane_components"] == {"In1.Cu": 1, "In2.Cu": 1}
                    and card["outer_ground_zones"] == {"F.Cu": 1, "B.Cu": 1},
                    "incomplete four-plane geometry",
                )
        except (OSError, ValueError, KeyError, TypeError, IndexError) as ex:
            issue(bid, "", "READBACK", "error", str(ex))
            details.append({"board": bid, "status": "UNVERIFIED", "reason": str(ex)})
            print(bid, "UNVERIFIED", str(ex), flush=True)
            continue
        passed[bid] = joined
        details.append(info)
        channels_checked.extend(strip)
        endpoints.extend(pads)
        for row in failed:
            issue(bid, *row)
        print(
            bid,
            info["status"],
            "airwires",
            info["airwires"],
            "DRC errors",
            info["drc_errors"],
            "warnings",
            info["warnings"],
            flush=True,
        )
    if wait_seconds:
        for group in (details, channels_checked, endpoints):
            group.sort(key=lambda row: int(row["board"][1:]))
    rows_cross = []
    for net, branches in sorted(cross.items()):
        missing = [b for b in branches if b not in passed]
        gaps = [b for b in branches if b in passed and net not in passed[b]]
        rows_cross.append(
            {
                "net": net,
                "boards": len(branches),
                "terminals": sum(map(len, branches.values())),
                "local_copper_joined": not missing and not gaps,
                "open_boards": " ".join(gaps),
                "unverified_boards": " ".join(missing),
                "pins": " ".join(
                    f"{b}:{p}"
                    for b in sorted(branches, key=lambda k: int(k[1:]))
                    for p in sorted(branches[b])
                ),
            }
        )
    if set(leds) != {r["output"] for r in channels_checked} or len(channels_checked) != len(leds):
        issue(
            "*", "", "LED_COUNT", "error", f"not all {len(leds):,} LED channels were checked once"
        )
    if len(endpoints) != pre["totals"]["terminals"]:
        issue("*", "", "PIN_COUNT", "error", "not every schematic terminal could be verified")
    counters = (
        "parts",
        "pins",
        "wired",
        "intentional_nc",
        "named_nc",
        "headers",
        "idc_pads",
        "tracks",
        "vias",
        "zones",
        "power_vias_checked",
        "power_vias_contacted",
        "outer_contacts_checked",
        "outer_contacts_made",
        "nets",
        "open_nets",
        "airwires",
        "drc_errors",
        "warnings",
        "leds",
        "leds_joined",
    )
    totals = {key: sum(r.get(key, 0) for r in details) for key in counters}
    totals.update(
        board_count=len(ids),
        wiremap_rows=sum(map(len, terminals.values())),
        harness_gnd=link["ground_terminals"],
        harness_vcc=link["supply_terminals"],
        splice_joints=link["joints"],
        splice_jumpers=link["jumpers"],
        harness_spares=link["insulated_ends"],
        coverage_targets_met_boards=sum(r.get("coverage_targets_met", False) for r in details),
    )
    totals["length_mm"] = round(sum(r.get("length_mm", 0) for r in details), 4)
    totals["cross_board_nets"] = len(rows_cross)
    totals["cross_board_joined"] = sum(r["local_copper_joined"] for r in rows_cross)
    totals["vcc_joined_boards"] = sum(r.get("vcc_joined", False) for r in details)
    totals["gnd_joined_boards"] = sum(r.get("gnd_joined", False) for r in details)
    totals["verified_boards"] = len(passed)
    totals["cross_board_branches"] = sum(len(v) for v in cross.values())
    totals["cross_board_branches_joined"] = sum(
        n in passed.get(bid, ()) for n, v in cross.items() for bid in v
    )
    totals["verified_named_nc"] = sum(
        e["net"].startswith("NC_") and e["status"] == "single" for e in endpoints
    )
    totals["pre_route_airwires"] = sum(r["unconnected"] for r in validation)
    totals["verified_reopen_summary_digests"] = sum(
        r.get("summary_sha_matches", False) for r in details
    )
    totals["routed_clean_of_errors"] = sum(r["status"] == "PASS" for r in details)
    ready = (
        not any(r["severity"] == "error" for r in issues)
        and totals["cross_board_joined"] == len(cross)
        and totals["cross_board_branches_joined"] == link["signal_terminals"]
        and totals["headers"] == link["fitted_pairs"]
        and totals["idc_pads"] == totals["wiremap_rows"]
        and totals["named_nc"] == totals["verified_named_nc"]
        and totals["intentional_nc"] == pre["totals"]["intentional_nc"]
        and totals["wired"] == pre["totals"]["wired_netlist"]
        and totals["leds_joined"] == len(leds)
        and (
            not four
            or totals["coverage_targets_met_boards"]
            == totals["verified_reopen_summary_digests"]
            == len(ids)
        )
        and totals["vcc_joined_boards"]
        == totals["gnd_joined_boards"]
        == totals["routed_clean_of_errors"]
        == len(ids)
    )
    merged = {}
    for name in (
        "drc_codes",
        "widths_mm",
        "power_widths_mm",
        "tracks_by_layer",
        "via_spans",
        "layer_length_mm",
    ):
        count = Counter()
        for d in details:
            count.update(d.get(name, {}))
        merged[name] = {k: round(v, 4) for k, v in count.items()}
    report = {
        "format": "ttl32.route-audit/1",
        "route_statistics": merged,
        "board_level_passed": ready,
        "strict_zero_diagnostics": ready and not issues,
        "totals": totals,
        "codes": Counter(r["code"] for r in issues),
        "stackup_layer_counts": Counter(r["layers"] for r in details if "layers" in r),
        "splice_graph_verified": True,
        "fixed_four_layer": four,
        "scope": "Replayed frozen schematic terminals, actual pad geometry, and IDC splice tables. Copper connectivity and DRC are read from the supplied native reports. Counts exclude unreadable boards.",
        "limitations": "No manufacturing release. Off-board wire continuity, rail distribution, timing and SI are untested. A joined network denotes local board copper and a logical harness mapping only.",
        "boards": details,
        "inputs_sha256": {
            p.name: sha(p)
            for p in (
                original / "pin-audit.json",
                original / "validation.json",
                original / "inputs.json",
                original / "models.json",
                root / "assembly-check.json",
                root / "interboard.csv",
                root.parent / "led-quick12/board.json",
                root / "interconnect/review.json",
                root / "layout.json",
                root.parent / "led-quick12/led-map.csv",
            )
        },
    }
    out.mkdir(parents=True, exist_ok=True)
    if four:
        counts, failures = Counter(), Counter()
        for card in geometry.values():
            counts.update(card["counts"])
            failures.update(card["issues"])
        path = out / "route-geometry.json"
        temp = path.with_suffix(".json.tmp")
        temp.write_text(
            json.dumps(
                {
                    "cards": {b: geometry[b] for b in ids if b in geometry},
                    "counts": counts,
                    "issues": failures,
                },
                indent=2,
            )
            + "\n"
        )
        temp.replace(path)
        report["geometry_sha256"] = sha(path)
    summary_rows = [
        {k: json.dumps(v, sort_keys=True) if isinstance(v, dict) else v for k, v in entry.items()}
        for entry in details
    ]
    save(out / "route-boards.csv", summary_rows, ["board", "status"])
    save(out / "route-crossboard.csv", rows_cross, ["net", "local_copper_joined"])
    save(out / "route-endpoints.csv", endpoints, ["board", "ref_pin", "net", "status"])
    save(out / "route-leds.csv", channels_checked, ["board", "row", "bit", "output", "joined"])
    save(out / "route-failures.csv", issues, ["board", "net", "code", "severity", "message"])
    report["csv_sha256"] = {
        f: sha(out / (f + ".csv"))
        for f in (
            "route-boards",
            "route-crossboard",
            "route-endpoints",
            "route-leds",
            "route-failures",
        )
    }
    path = out / "route-audit.json"
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(report, indent=2) + "\n")
    temp.replace(path)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument(
        "--four",
        action="store_true",
        help="Require fixed four-layer plans, rules and pours (automatic on multi-tower projects)",
    )
    parser.add_argument(
        "--wait",
        type=int,
        default=0,
        help="Wait up to this many seconds for atomically published board folders",
    )
    parser.add_argument("--strict", action="store_true", help="Treat warnings as failures too")
    parser.add_argument("--results", type=Path, help="Routed directory with native re-open reports")
    parser.add_argument("--out", type=Path, help="Output directory for the audit only")
    args = parser.parse_args()
    folder = args.results or args.root / "final"
    result = run(args.root, folder, args.out or folder, four=args.four, wait_seconds=args.wait)
    print(json.dumps(result["totals"], indent=2))
    raise SystemExit(
        0 if result["strict_zero_diagnostics" if args.strict else "board_level_passed"] else 1
    )
