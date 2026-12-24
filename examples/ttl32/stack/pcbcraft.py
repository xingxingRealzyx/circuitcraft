#!/usr/bin/env python3
"""Native editable PCBCraft stack trials using the installed, reviewed library."""

import argparse
import collections
import copy
import csv
import hashlib
import json
import math
import os
import shutil
import subprocess
import uuid
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PCB = (
    os.environ.get("PCB")
    or shutil.which("pcb")
    or str(ROOT.parents[2] / "pcbcraft/target/release/pcb")
)
NM = 1_000_000
RULES = {
    "clearance": 150000,
    "min_track_width": 150000,
    "preferred_track_width": 175000,
    "min_drill": 200000,
    "min_via_diameter": 450000,
    "min_annular_ring": 100000,
    "board_edge_clearance": 300000,
    "hole_clearance": 250000,
    "net_classes": [
        {
            "name": "PWR",
            "nets": ["VCC", "GND"],
            "min_track_width": 250000,
            "preferred_track_width": 300000,
        }
    ],
}
POWER = ("GND", "VCC")
DF40 = "C22426477"


def read(path):
    return json.loads(path.read_bytes())


def write(path, obj, indent=None):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(
        json.dumps(obj, ensure_ascii=False, indent=indent, separators=(",", ":")) + "\n"
    )


def pinmap(part):
    if "physical" in part:
        order = part["physical"]
    elif part["part_id"] == "C2286":
        order = ["A", "K"]
    else:
        order = sorted(part["pins"], key=int)
    assert set(order) == set(part["pins"]) and len(set(order)) == len(order)
    return {str(i): part["pins"][key] for i, key in enumerate(order, 1)}


def frozen_plan(d, *, require_four_layers=False):
    """Validate the native plan against its complete request, including all pins and rules."""
    req = read(d / "requirements.json")
    result = read(d / "plan.json")
    plan = result["plan"]
    expected = dict(req, exempt_layers={})
    digest = hashlib.sha256(
        json.dumps(plan, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    if expected != plan or digest != result["plan_sha256"]:
        raise ValueError(f"{d.name}: frozen project plan differs from its request or digest")
    fab = plan["policy"]["brief"]["items"]["manufacturing"]
    if (
        plan["layer_count"] != 4
        or fab["layer_count"] != 4
        or (require_four_layers and fab["state"] != "required")
        or plan["routing_rules"] != RULES
    ):
        raise ValueError(f"{d.name}: layer or routing requirements changed")
    return plan, digest


def freeze(out, layout, parts, *, require_four_layers=False):
    brief = {
        "format": "pcbcraft.requirements/1",
        "items": {
            "function": {
                "state": "required",
                "note": "TTL32 real IC stack, one LED per observed bit",
            },
            "mechanical": {
                "state": "required",
                "width_mm": layout.get("width_mm", 100),
                "height_mm": layout.get("height_mm", 100),
            },
            "manufacturing": {
                "state": "required" if require_four_layers else "preference",
                "layer_count": 4,
            },
            "electrical": {
                "state": "preference",
                "note": "5 V logic, 4 MHz oscillator. Inter-board SI and PI pending.",
            },
        },
    }
    report = json.loads(
        subprocess.check_output([PCB, "project", "requirements", "--brief", json.dumps(brief)])
    )
    write(out / "brief.json", report, 2)
    layers = {
        name: {"net": net, "min_coverage": 0.60 if name.startswith("In") else 0.10}
        for name, net in zip(["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"], ["GND", "GND", "VCC", "GND"])
    }
    policy = {
        "brief": report["brief"],
        "goal": "sufficient",
        "max_iterations": 12,
        "copper_pour": {
            "required": True,
            "layers": layers,
            "remove_islands": True,
            "max_floating_islands": 0,
            "require_ground_stitching": True,
            "require_reference_continuity": True,
            "refill_after_routing": True,
        },
        "simulations": [],
    }
    for board in layout["boards"]:
        pins = {
            item["ref"] + "-" + num: net
            for item in board["parts"]
            for num, net in pinmap(parts[item["ref"]]).items()
            if net
        }
        taps = collections.defaultdict(list)
        for pin, net in pins.items():
            taps[net].append(pin)
        sig = max(
            (net for net in taps if net not in POWER and len(taps[net]) > 1),
            key=lambda n: len(taps[n]),
            default=None,
        )
        supplies = [pin for pin in taps["VCC"] if pin.startswith("U")]
        if len(supplies) < 2:
            # Passive breakout cards distribute power between real connector terminals.
            supplies = [pin for pin in taps["VCC"] if pin.startswith("J")] + supplies
        # Explicit screening assumptions, not measured or approved operating points.
        policy["simulations"] = []
        if sig:
            path = {"signal_net": sig, "from_pad": taps[sig][0], "to_pad": taps[sig][1]}
            policy["simulations"] += [
                {"name": "Trial SI", "params": dict(mode="si", **path, max_overshoot_pct=10)},
                {
                    "name": "Trial EMC",
                    "params": dict(
                        mode="emc", **path, probe_mm=2, signal_current_ma=5, max_field_ut=1
                    ),
                },
            ]
        if len(supplies) >= 2:
            policy["simulations"] += [
                {
                    "name": "Trial PI",
                    "params": {
                        "mode": "pi",
                        "net": "VCC",
                        "source": supplies[0],
                        "loads": [{"pad": supplies[-1], "current_a": 0.01}],
                        "max_drop_mv": 100,
                    },
                },
                {
                    "name": "Trial thermal",
                    "params": {
                        "mode": "thermal",
                        "ambient_c": 25,
                        "max_temp_c": 70,
                        "heat_sources": [{"reference": supplies[0].split("-")[0], "watts": 0.01}],
                    },
                },
            ]
        d = out / board["id"]
        req = {
            "objective": "TTL32 "
            + board["id"]
            + " "
            + board["name"]
            + (" / four-layer IDC" if require_four_layers else " draft / interconnect pending"),
            "layer_count": 4,
            "required_nets": sorted(set(pins.values())),
            "required_pins": pins,
            "routing_rules": RULES,
            "policy": policy,
        }
        if (d / "plan.json").exists():
            if req != read(d / "requirements.json"):
                raise ValueError(f"Existing plan differs, use a new output directory: {d}")
            frozen_plan(d, require_four_layers=require_four_layers)
            continue
        write(d / "requirements.json", req, 2)
        subprocess.run(
            [
                PCB,
                "project",
                "plan",
                "--params",
                "@" + str(d / "requirements.json"),
                "--result",
                str(d / "plan.json"),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        frozen_plan(d, require_four_layers=require_four_layers)


class Session:
    def __init__(self):
        self.proc = subprocess.Popen(
            [PCB, "design", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )

    def __call__(self, method, **params):
        self.proc.stdin.write(json.dumps({"method": method, "params": params}) + "\n")
        self.proc.stdin.flush()
        obj = json.loads(self.proc.stdout.readline())
        if "error" in obj:
            raise ValueError(f"{method}: {str(obj['error'])[:700]}")
        return obj["result"]

    def close(self):
        self.proc.stdin.close()
        if self.proc.wait():
            raise ValueError("PCBCraft batch failed")


def templates(out, models, layout=None):
    call = Session()
    inspection = {pid: call("parts.inspect", part_id=pid) for pid in models}
    write(out / "models.json", inspection)
    call("document.new", kind="sch", name="Parts.SchDoc")
    for i, (pid, part) in enumerate(models.items()):
        meta = inspection[pid]
        if meta["mpn"] != part["mpn"]:
            raise ValueError((pid, meta["mpn"], part["mpn"]))
        call(
            "parts.place",
            part_id=pid,
            reference=part["ref"],
            value=part["mpn"],
            expected_model_key=meta["model_key"],
            x=i * 75 * NM,
            y=0,
        )
    sheet = call("document.get")
    write(out / "template-sch.json", sheet)
    call("sheet.to_pcb", layer_count=4)
    layout = layout or {}
    w, h = nm(layout.get("width_mm", 100)), nm(layout.get("height_mm", 100))
    call("board.outline", x=w // 2, y=h // 2, w=w, h=h, board_thickness_nm=1600000)
    layers = [
        {"name": name, "role": role, "copper_nm": 35000, "er": 4.25, "z_nm": z}
        for name, role, z in [
            ("F.Cu", "signal", 0),
            ("In1.Cu", "ground", 122500),
            ("In2.Cu", "power", 1477500),
            ("B.Cu", "signal", 1600000),
        ]
    ]
    call("board.set_stackup", layers=layers, board_thickness_nm=1600000)
    call("document.rules", rules=RULES)
    board = call("document.get")
    write(out / "template-pcb.json", board)
    call.close()
    return sheet, board


def nm(v):
    return round(v * NM)


def turn(x, y, rot):
    return {0: (x, y), 90: (-y, x), 180: (-x, -y), 270: (y, -x)}[rot]


@lru_cache(maxsize=32)
def inspect_connector(part_id):
    """Use the installed land definition. Pin order in the JSON is not physical order."""
    return json.loads(subprocess.check_output([PCB, "parts", "inspect", "--part-id", part_id]))


def connector_xy(part_id, x, y, side, rotation, *, model=None):
    """Map pin number to board (x, y) in mm. Bottom reflects local X before CCW rotation.

    The optional model is the parts.inspect result or its pads subset for planning.
    Native board generation always rechecks coordinates against the installed library.
    """
    if model is None:
        model = inspect_connector(part_id)
    if model.get("part_id", part_id) != part_id:
        raise ValueError(f"Wrong connector model for {part_id}")
    if any(pair["symbol_pin"] != pair["land_pad"] for pair in model.get("pin_pad_map", [])):
        raise ValueError(f"Connector symbol and pad numbers must agree on {part_id}")
    if side not in ("top", "bottom") or rotation % 90:
        raise ValueError(f"Invalid connector pose: {side} {rotation}")
    sign = -1 if side == "bottom" else 1
    result = {}
    for pad in model["pads"]:
        number = int(pad.get("number") or pad["id"])
        if number < 1 or number in result:
            raise ValueError(f"Invalid or duplicate pad {number} on {part_id}")
        px, py = map(nm, pad["xy_mm"])
        dx, dy = turn(sign * px, py, rotation % 360)
        result[number] = ((nm(x) + dx) / NM, (nm(y) + dy) / NM)
    if not result or set(result) != set(range(1, len(result) + 1)):
        raise ValueError(f"Non-sequential connector pads on {part_id}")
    return result


def build(out, layout, spec, parts, sheet_template, pcb_template):
    bid = spec["id"]
    d = out / bid
    plan, digest = frozen_plan(d)
    namespace = "circuitcraft/ttl32/"
    if plan["policy"]["brief"]["items"]["manufacturing"]["state"] == "required":
        # Keep a card distinct from other partitions that reuse the same board number.
        namespace += digest + "/"

    def uid(name):
        return str(uuid.uuid5(uuid.NAMESPACE_URL, namespace + bid + "/" + name))

    sch = {"objects": [], "models": {}, "design_id": uid("sch")}
    pcb = {k: v for k, v in pcb_template["data"].items() if k not in ("objects", "models", "nets")}
    pcb.update(objects=[], models={}, design_id=uid("pcb"), source_sheet=sch["design_id"], nets=[])
    sitems = sheet_template["data"]["objects"]
    templates_by_part = {obj["component_id"]: obj for obj in sitems if obj["type"] == "component"}
    footprints, children = {}, collections.defaultdict(list)
    for obj in pcb_template["data"]["objects"]:
        if obj["type"] == "footprint":
            footprints[obj["model_key"]] = obj
        elif obj["type"] == "pad":
            children[obj["parent"]].append(obj)
        elif obj["type"] == "outline":
            pcb["objects"].append(dict(obj, id=uid("outline")))
        else:
            raise ValueError(obj["type"])
    nets, pads = collections.defaultdict(list), collections.defaultdict(list)
    for i, place in enumerate(spec["parts"]):
        ref = place["ref"]
        part = parts[ref]
        pid = part["part_id"]
        mapping = pinmap(part)
        symbol = dict(
            templates_by_part[pid],
            id=uid("s" + ref),
            name=ref,
            x=(i % 20 - 10) * 80 * NM,
            y=(11 - i // 20) * 70 * NM,
        )
        if "checks" in part:
            row, column = divmod(place["column"], 20)
            symbol.update(x=(-10 + column) * 80 * NM, y=(960 + row * 190) * NM)
        key = symbol["model_key"]
        fp = footprints[key]
        sch["models"][key] = pcb["models"][key] = sheet_template["data"]["models"][key]
        sch["objects"].append(symbol)
        assert set(mapping) == {p["number"] for p in symbol["pins"]}, (ref, mapping, symbol["pins"])
        for pin in symbol["pins"]:
            n = pin["number"]
            net = mapping[n]
            x, y = symbol["x"] + pin["x"], symbol["y"] + pin["y"]
            nets[net or ("Net-" + ref + "-" + n)].append(
                {
                    "electrical_type": pin["electrical_type"],
                    "name": pin["name"],
                    "object_id": symbol["id"],
                    "pin": n,
                    "reference": ref,
                    "xy_nm": [x, y],
                }
            )
            if not net:
                sch["objects"].append(
                    {"type": "no_connect", "id": uid("nc" + ref + "-" + n), "x": x, "y": y}
                )
                continue
            dx, dy = pin["x"] - pin["x2"], pin["y"] - pin["y2"]
            x2, y2 = x + 2540000 * ((dx > 0) - (dx < 0)), y + 2540000 * ((dy > 0) - (dy < 0))
            labelid = ref + "-" + n
            if (x2, y2) != (x, y):
                sch["objects"].append(
                    {"type": "wire", "id": uid("w" + labelid), "x": x, "y": y, "x2": x2, "y2": y2}
                )
            sch["objects"].append(
                {
                    "type": "power" if net in POWER else "net_label",
                    "id": uid("n" + labelid),
                    "name": net,
                    "x": x2,
                    "y": y2,
                }
            )
        sign = -1 if place["side"] == "bottom" else 1
        rot = (place["rotation"] - 90 * sign * (pid == "C132267")) % 360
        if ref.startswith("RL"):
            rot = 270 if place["y"] < layout.get("height_mm", 100) / 2 else 90
        layer = "Top Layer" if sign == 1 else "Bottom Layer"
        foot = dict(
            fp,
            id=uid("f" + ref),
            name=ref,
            source_instance=symbol["id"],
            layer=layer,
            x=nm(place["x"]),
            y=nm(place["y"]),
            rotation=rot,
        )
        if sign < 0 and foot.get("paste_apertures"):
            foot["paste_apertures"] = copy.deepcopy(foot["paste_apertures"])
            for region in foot["paste_apertures"]:
                assert region["layer"] == "F.Paste"
                region["layer"] = "B.Paste"
                for point in region["points_nm"]:
                    point[0] *= -1
        pcb["objects"].append(foot)
        assert set(mapping) == {pad["number"] for pad in children[fp["id"]]}
        for pad in children[fp["id"]]:
            n = pad["number"]
            dx, dy = turn(sign * (pad["x"] - fp["x"]), pad["y"] - fp["y"], rot)
            obj = dict(
                pad,
                id=uid("p" + ref + "-" + n),
                parent=foot["id"],
                name=ref + "-" + n,
                layer=layer,
                x=foot["x"] + dx,
                y=foot["y"] + dy,
                net=mapping[n],
                rotation=(rot + sign * pad.get("rotation", 0)) % 360,
            )
            if "checks" in part:
                x, y = part["checks"][n]
                if abs(obj["x"] - x) > 1000 or abs(obj["y"] - y) > 1000:
                    raise ValueError((ref, n, x, y, obj))
            pcb["objects"].append(obj)
            if mapping[n]:
                pads[mapping[n]].append(obj)
            else:
                obj["intentional_nc"] = True
    for net, p in sorted(nets.items()):
        pcb["nets"].append({"name": net, "pins": p})
        if not net.startswith("LED_ANODE_"):
            continue
        a, b = pads[net]
        assert a["layer"] == b["layer"] and abs(a["x"] - b["x"]) < 1000, (net, a, b)
        assert abs(a["y"] - b["y"]) < 2 * NM, (net, a, b)
        pcb["objects"].append(
            {
                "id": uid(net),
                "type": "track",
                "net": net,
                "layer": a["layer"],
                "x": a["x"],
                "y": a["y"],
                "x2": a["x"],
                "y2": b["y"],
                "width": 175000,
            }
        )
    drill = nm(layout["drill_mm"])
    for i, (x, y) in enumerate(layout["holes_mm"], 1):
        pcb["objects"].append(
            {
                "id": uid("H" + str(i)),
                "type": "pad",
                "name": "H" + str(i),
                "x": nm(x),
                "y": nm(y),
                "w": drill,
                "h": drill,
                "drill": drill,
                "shape": "circle",
                "layer": "Top Layer",
                "mount": "np_thru_hole",
                "plated": False,
                "mask": False,
                "paste": False,
                "locked": True,
            }
        )
        # Keep copper outside the standoff. A solid disk would also prohibit its own NPTH.
        outer = layout["hole_keepout_radius_mm"] / math.cos(math.pi / 32)
        inner = layout["drill_mm"] / 2 + 0.40
        assert outer > inner
        for stack_layer in pcb["layers"]:
            layer = stack_layer["name"]
            for sector in range(8):
                a = sector * 4
                pts = [
                    [
                        nm(x + r * math.cos(math.tau * t / 32)),
                        nm(y + r * math.sin(math.tau * t / 32)),
                    ]
                    for r, angles in [(outer, range(a, a + 5)), (inner, range(a + 4, a - 1, -1))]
                    for t in angles
                ]
                bounds = {}
                for axis, (pos, size) in enumerate([("x", "w"), ("y", "h")]):
                    values = [q[axis] for q in pts]
                    bounds[pos] = (max(values) + min(values)) // 2
                    bounds[size] = max(values) - min(values)
                pcb["objects"].append(
                    dict(
                        type="keepout",
                        id=uid(f"H{i}-{layer}-{sector}"),
                        layer=layer,
                        points=pts,
                        locked=True,
                        **bounds,
                    )
                )
    assert plan["required_pins"] == {
        p["name"]: p["net"] for group in pads.values() for p in group
    }
    docs = []
    for kind, data, ext in [("pcb", pcb, "PcbDoc"), ("sch", sch, "SchDoc")]:
        name = bid + "." + ext
        docs.append({"file": name, "kind": kind, "design_id": data["design_id"]})
        write(
            d / name,
            {
                "format": "pcbcraft.design",
                "version": 1,
                "kind": kind,
                "name": name,
                "revision": 1,
                "data": data,
            },
        )
    write(
        d / "project.json",
        {"format": "pcbcraft.project/1", "active": pcb["design_id"], "documents": docs[::-1]},
        2,
    )
    print(bid, len(spec["parts"]), len(nets), sum(map(len, pads.values())), flush=True)


def compare_nets(data, netlist, needed):
    """The generated native nets, CLI sheet extraction and frozen pins must agree."""

    def terminal_map(nets):
        return [
            (
                p["reference"] + "-" + p["pin"],
                n["name"],
                p["object_id"],
                p["name"],
                p["electrical_type"],
                tuple(p["xy_nm"]),
            )
            for n in nets
            for p in n["pins"]
        ]

    expected = terminal_map(data["nets"])
    extracted = terminal_map(netlist["nets"])
    if not netlist["valid"] or sorted(expected) != sorted(extracted):
        raise ValueError("Sheet labels differ from native PCB nets")
    pads = [obj for obj in data["objects"] if obj["type"] == "pad" and obj.get("parent")]
    by_name = {obj["name"]: obj for obj in pads}
    if len(by_name) != len(pads) or set(by_name) != {pin[0] for pin in extracted}:
        raise ValueError("Missing or duplicate physical pads")
    if len(extracted) != len(pads):
        raise ValueError("A terminal belongs to multiple nets")
    for name, net, *_ in extracted:
        pad = by_name[name]
        if name in needed:
            if needed[name] != net or pad.get("net") != net or pad.get("intentional_nc"):
                raise ValueError(f"Connected pad mismatch: {name} on {net}")
        elif net != "Net-" + name or not pad.get("intentional_nc") or pad.get("net"):
            raise ValueError(f"Unexpected pad or wired NC terminal: {name}")
    if needed.keys() - by_name.keys():
        raise ValueError("Required pad absent on both schematic and PCB")
    return len(pads) - len(needed)


def validate(d, *, require_four_layers=False):
    bid = d.name

    def query(kind, method):
        result = json.loads(
            subprocess.check_output([PCB, "design", method, "--open", str(d / (bid + "." + kind))])
        )
        write(d / (method + ".json"), result)
        return result

    plan, digest = frozen_plan(d, require_four_layers=require_four_layers)
    needed = plan["required_pins"]
    netlist = query("SchDoc", "sheet.netlist")
    data = read(d / (bid + ".PcbDoc"))["data"]
    layers = [(layer["name"], layer["role"]) for layer in data["layers"]]
    if layers != [
        ("F.Cu", "signal"), ("In1.Cu", "ground"), ("In2.Cu", "power"), ("B.Cu", "signal")
    ] or data["rules"] != plan["routing_rules"]:
        raise ValueError(f"{bid}: layer roles or routing rules differ from frozen requirements")
    mechanical = plan["policy"]["brief"]["items"]["mechanical"]
    outlines = [o for o in data["objects"] if o["type"] == "outline"]
    if (
        len(outlines) != 1
        or outlines[0]["w"] != nm(mechanical["width_mm"])
        or outlines[0]["h"] != nm(mechanical["height_mm"])
    ):
        raise ValueError(f"{bid}: outline differs from frozen dimensions")
    nc = compare_nets(data, netlist, needed)
    footprint_count = sum(o["type"] == "footprint" for o in data["objects"])
    del data
    erc = query("SchDoc", "sheet.erc")
    drc = query("PcbDoc", "board.drc")
    conn = query("PcbDoc", "board.connectivity")
    audit = query("PcbDoc", "parts.audit")
    counts = audit["counts"]
    if counts["baseline"] != footprint_count or any(
        counts[name] for name in ("changed", "unbound", "unknown")
    ):
        raise ValueError(f"{bid}: model audit {counts}")
    led = [n for n in conn["nets"] if n["name"].startswith("LED_ANODE_")]
    assert all(n["component_count"] == 1 and n["unconnected_count"] == 0 for n in led)
    expected_leds = sum(net.startswith("LED_ANODE_") for net in set(needed.values()))
    if len(led) != expected_leds or not conn["complete"]:
        raise ValueError(f"{bid}: incomplete copper connectivity report")
    row = {
        "board": bid,
        "plan_sha256": digest,
        "layer_count": len(layers),
        "manufacturing": plan["policy"]["brief"]["items"]["manufacturing"]["state"],
        "parts": counts["baseline"],
        "pins": len(needed),
        "intentional_nc": nc,
        "nets": len(set(needed.values())),
        "connected_led_anodes": len(led),
        "drc": collections.Counter(x["code"] for x in drc["diagnostics"]),
        "erc": collections.Counter(x["code"] for x in erc["diagnostics"]),
        "unconnected": conn["unconnected_count"],
    }
    write(d / "validation.json", row, 2)
    print(row, flush=True)
    return row


def inputs(board_path, layout_path, links):
    source, layout = read(board_path), read(layout_path)
    rows = [p for group in ("chips", "passives", "connectors") for p in source[group]]
    parts = {p["ref"]: p for p in rows}
    by_board = {b["id"]: b for b in layout["boards"]}
    placed = [p["ref"] for b in layout["boards"] for p in b["parts"]]
    assert len(parts) == len(rows) == len(placed) and set(placed) == parts.keys()
    if len(by_board) != len(layout["boards"]) or not by_board:
        raise ValueError("Missing or repeated board ID")
    if links:
        add_connectors(links, by_board, parts)
    return layout, parts


def add_connectors(links, by_board, parts):
    """Read each 2×N IDC or DF40 assignment, including unwired physical pads."""
    expected = {}
    columns = collections.Counter()
    with (links / "placements.csv").open(newline="") as f:
        for row in csv.DictReader(f):
            ref, pid, bid = row["ref"], row["part_id"], row["board"]
            if not ref or ref in parts or bid not in by_board:
                raise ValueError(f"Bad connector reference {ref} on {bid}")
            model = inspect_connector(pid)
            if model["mpn"] != row["model"]:
                raise ValueError(f"Library MPN mismatch: {ref} {pid}")
            place = dict(
                ref=ref,
                x=float(row["x"]),
                y=float(row["y"]),
                side=row["side"],
                rotation=int(row["rotation"]),
                column=columns[bid],
            )
            if pid != DF40 or "w" in row or "h" in row:
                # CSV dimensions are already rotated. Never swap them twice.
                place.update(w=float(row["w"]), h=float(row["h"]))
                if not all(math.isfinite(place[k]) and place[k] > 0 for k in ("w", "h")):
                    raise ValueError(f"Invalid installed envelope: {ref}")
            xy = connector_xy(
                pid, place["x"], place["y"], place["side"], place["rotation"], model=model
            )
            if pid == DF40:
                if len(xy) != 124:
                    raise ValueError(f"DF40 must include all four mechanical tabs: {ref}")
            else:
                centres = set(xy.values())
                axes = [len(set(axis)) for axis in zip(*centres)]
                if (
                    len(centres) != len(xy)
                    or 2 not in axes
                    or math.prod(axes) != len(xy)
                    or any(p["mount"] != "smd" for p in model["pads"])
                ):
                    raise ValueError(f"Expected a surface-mount 2×N IDC: {ref}")
            expected[ref] = {str(k): (nm(x), nm(y)) for k, (x, y) in xy.items()}
            parts[ref] = dict(
                ref=ref,
                model=row["model"],
                mpn=row["model"],
                part_id=pid,
                pins={},
                checks={},
                board=bid,
            )
            by_board[bid]["parts"].append(place)
            columns[bid] += 1
    with (links / "pinout.csv").open(newline="") as f:
        for row in csv.DictReader(f):
            ref, n = row["ref"], row["pin"]
            if ref not in expected or n not in expected[ref]:
                raise ValueError(f"Unknown connector terminal: {ref}-{n}")
            part = parts[ref]
            if row["board"] != part["board"] or n in part["pins"]:
                raise ValueError(f"Misplaced or duplicate terminal: {ref}-{n}")
            mechanical = part["part_id"] == DF40 and int(n) > 120
            if mechanical != (row["kind"] == "mechanical"):
                raise ValueError(f"Mechanical pin assignment: {ref}-{n}")
            if part["part_id"] != DF40 and row["mate_pin"] != n:
                raise ValueError(f"Expected straight IDC cable: {ref}-{n}")
            if row["kind"] not in ("signal", "power", "mechanical", "spare"):
                raise ValueError(f"Unknown connector pin role at {ref}-{n}")
            if bool(row["net"]) != (row["kind"] in ("signal", "power")):
                raise ValueError(f"Unexpected net on {ref}-{n}")
            position = (nm(float(row["x"])), nm(float(row["y"])))
            if any(abs(a - b) > 1000 for a, b in zip(position, expected[ref][n])):
                raise ValueError(
                    f"Library coordinate mismatch at {ref}-{n}: {position} vs {expected[ref][n]}"
                )
            part["pins"][n] = row["net"]
            part["checks"][n] = position
    for ref, pads in expected.items():
        if parts[ref]["pins"].keys() != pads.keys():
            raise ValueError(f"Missing connector pin assignment on {ref}")


def cross_board(out, layout, parts, *, require_endpoints=False):
    connector_pins = {f"{ref}-{n}" for ref, part in parts.items() for n in part.get("checks", {})}
    rows = collections.defaultdict(lambda: collections.defaultdict(list))
    for b in layout["boards"]:
        for item in b["parts"]:
            ref = item["ref"]
            for n, net in pinmap(parts[ref]).items():
                if net:
                    rows[net][b["id"]].append(ref + "-" + n)
    with (out / "interboard.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(("net", "board", "device_pins", "connector_pins", "external_status"))
        for net, boards in sorted(rows.items()):
            if len(boards) > 1:
                for bid, pins in sorted(boards.items()):
                    terminals = [p for p in pins if p in connector_pins]
                    if require_endpoints and not terminals:
                        raise ValueError(f"{bid}: missing IDC endpoint for {net}")
                    writer.writerow(
                        (
                            net,
                            bid,
                            " ".join(p for p in pins if p not in connector_pins),
                            " ".join(terminals),
                            "mate_pending" if terminals else "no_connector",
                        )
                    )


def pin_audit(out, layout, parts, reports):
    """Independently match physical endpoints to the original pin map and CLI netlist."""
    records, positions = [], []
    if len(layout["boards"]) != len(reports):
        raise ValueError("Missing board reports")
    for spec, report in zip(layout["boards"], reports):
        bid = spec["id"]
        if report["board"] != bid:
            raise ValueError("Invalid board order")
        d = out / bid
        board = d / (bid + ".PcbDoc")
        sheet = d / (bid + ".SchDoc")
        data = read(board)["data"]
        expected = {}
        coordinates = {}
        for place in spec["parts"]:
            ref = place["ref"]
            part = parts[ref]
            for n, net in pinmap(part).items():
                name = ref + "-" + n
                expected[name] = net
                if "checks" in part:
                    coordinates[name] = part["checks"][n]
        pins = {name: net for name, net in expected.items() if net}
        netlist = read(d / "sheet.netlist.json")
        nc = compare_nets(data, netlist, pins)
        if nc != report["intentional_nc"] or len(pins) != report["pins"]:
            raise ValueError(f"Terminal count mismatch on {bid}")
        by_pad = {
            pad["name"]: pad
            for pad in data["objects"]
            if pad["type"] == "pad" and pad.get("parent")
        }
        if set(expected) != set(by_pad):
            raise ValueError(f"Pad inventory mismatch on {bid}")
        for name, (x, y) in coordinates.items():
            if abs(by_pad[name]["x"] - x) > 1000 or abs(by_pad[name]["y"] - y) > 1000:
                raise ValueError(f"Connector coordinate mismatch at {name}")
            pad = by_pad[name]
            ref, num = name.rsplit("-", 1)
            positions.append(
                (bid, ref, num, pad["net"], pad["layer"], pad["x"] / NM, pad["y"] / NM)
            )
        records.append(
            {
                "board": bid,
                "terminals": len(expected),
                "wired_netlist": len(pins),
                "intentional_nc": nc,
                "checked_connector_centres": len(coordinates),
                "pcb_sha256": hashlib.sha256(board.read_bytes()).hexdigest(),
                "schematic_sha256": hashlib.sha256(sheet.read_bytes()).hexdigest(),
            }
        )
    with (out / "connector-pads.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(("board", "ref", "pin", "net", "layer", "x", "y"))
        writer.writerows(positions)
    totals = {
        k: sum(r[k] for r in records)
        for k in ("terminals", "wired_netlist", "intentional_nc", "checked_connector_centres")
    }
    write(
        out / "pin-audit.json",
        {
            "scope": "Hardware pin map, connector pinout, schematic extraction and native pad nets. Copper connectivity is checked separately.",
            "match": True,
            "totals": totals,
            "boards": records,
        },
        2,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT / "results/led-quick12/board.json")
    parser.add_argument("--layout", type=Path, default=ROOT / "results/stack/layout.json")
    parser.add_argument("--links", type=Path, help="Folder with placements.csv and pinout.csv")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument(
        "--require-four-layers", action="store_true",
        help="Treat four layers as a hard manufacturing constraint in every native project plan",
    )
    parser.add_argument("--jobs", type=int, default=1)
    args = parser.parse_args()
    out = args.out.resolve()
    layout, parts = inputs(args.source, args.layout, args.links)
    if not __debug__:
        raise ValueError("Run without -O to enable all geometric assertions")
    inputs_used = [args.source, args.layout]
    if args.links:
        inputs_used += [args.links / "placements.csv", args.links / "pinout.csv"]
    fingerprints = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in inputs_used
    }
    if args.require_four_layers:
        if layout.get("source_sha256", fingerprints[args.source.name]) != fingerprints[args.source.name]:
            raise ValueError("Card partition belongs to another source netlist")
        if layout.get("layers", []) != ["signal", "GND", "VCC", "signal"]:
            raise ValueError("The layout must reserve GND and VCC on its two inner layers")
        if layout.get("thickness_mm") != 1.6:
            raise ValueError("The card layout and native 1.6 mm stack disagree")
    if (out / "inputs.json").exists() and read(out / "inputs.json") != fingerprints:
        raise ValueError("Inputs changed since planning. Use a clean output directory.")
    if not args.validate_only:
        if any(out.glob("*/*.PcbDoc")) or any(out.glob("*/*.SchDoc")):
            raise ValueError("Use a new output folder to preserve existing boards.")
        write(out / "inputs.json", fingerprints, 2)
        freeze(out, layout, parts, require_four_layers=args.require_four_layers)
        cross_board(out, layout, parts, require_endpoints=args.require_four_layers and bool(args.links))
        if args.plan_only:
            return
        lib = json.loads(subprocess.check_output([PCB, "parts", "list"]))
        write(out / "installed.json", lib)
        models = {p["part_id"]: p for p in parts.values()}
        for p in parts.values():
            assert models[p["part_id"]]["mpn"] == p["mpn"]
        sheet, board = templates(out, models, layout)
        for spec in layout["boards"]:
            build(out, layout, spec, parts, sheet, board)
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        reports = list(pool.map(
            lambda board: validate(out / board["id"], require_four_layers=args.require_four_layers),
            layout["boards"],
        ))
    pin_audit(out, layout, parts, reports)
    write(out / "validation.json", reports, 2)


if __name__ == "__main__":
    main()
