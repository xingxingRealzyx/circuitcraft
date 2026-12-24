#!/usr/bin/env python3
"""Audit native IDC board envelopes, adjacent mounting faces and initial ribbon exits."""

import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from typing import NamedTuple

if __package__:
    from .clearance import HEADER, HERE, MISSING, NM, check, models, read, rows
    from .pcbcraft import turn
else:
    from clearance import HEADER, HERE, MISSING, NM, check, models, read, rows
    from pcbcraft import turn

IDC = "C5147213"
# Mated and cable allowances follow stack/idc.py. Only the male header has a STEP.
MATED_LENGTH = 38.45
MATED_WIDTH = 6.30
RIBBON_THICKNESS = 0.711


class Box(NamedTuple):
    x: float
    y: float
    w: float
    h: float
    z: float
    ref: str
    pid: str


def planar(a, b):
    """Signed axis separation. A positive value is a lower bound at corners."""
    return max(abs(a.x - b.x) - (a.w + b.w) / 2, abs(a.y - b.y) - (a.h + b.h) / 2)


def radial(a, x, y, radius):
    return math.hypot(max(abs(a.x - x) - a.w / 2, 0), max(abs(a.y - y) - a.h / 2, 0)) - radius


def boxes(item, place, pid, mesh, mated_height):
    x, y = item["x"] / NM, item["y"] / NM
    rot = item["rotation"]
    sign = -1 if place["side"] == "bottom" else 1
    w, h = float(place["w"]), float(place["h"])
    if pid not in mesh:
        bare = Box(x, y, w, h, MISSING[pid], item["name"], pid)
        return bare, bare
    lo, hi = mesh[pid]
    dx, dy = turn(sign * (lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, rot)
    u, v = hi[0] - lo[0], hi[1] - lo[1]
    if rot % 180:
        u, v = v, u
    bare = Box(x + dx, y + dy, u, v, hi[2], item["name"], pid)
    z = hi[2] + 0.10
    if pid == IDC:
        check(rot in (90, 270) and z < mated_height, "unexpected IDC installation")
        w, h, z = max(MATED_WIDTH, w), max(MATED_LENGTH, h), mated_height
    budget = Box(x, y, max(w, u + 2 * abs(dx)), max(h, v + 2 * abs(dy)), z, item["name"], pid)
    return bare, budget


def audit(root, frontend):
    layout = read(root / "layout.json")
    exits = read(root / "interconnect/exits.json")
    review = read(root / "interconnect/review.json")
    plugs = rows(root / "interconnect/placements.csv")
    pin_rows = rows(root / "interconnect/pinout.csv")
    pins = {(p["ref"], p["pin"]): p for p in pin_rows}
    check(len(pins) == len(pin_rows) == len(plugs) * 50, "missing or duplicate connector pins")
    check(review["header_id"] == IDC and review["fitted_pairs"] == len(plugs), "IDC plan mismatch")
    profile = read(root / "connected/models.json")[IDC]
    pad_sizes = {p["number"]: tuple(round(v * NM) for v in p["size_mm"]) for p in profile["pads"]}
    mesh, hashes, pids = models(root, frontend, revision=17)
    for path in (
        "layout.json",
        "interconnect/placements.csv",
        "interconnect/pinout.csv",
        "interconnect/exits.json",
        "interconnect/review.json",
        "connected/models.json",
    ):
        hashes[path] = hashlib.sha256((root / path).read_bytes()).hexdigest()
    check(hashes["layout.json"] == review["layout_sha256"], "layout changed")
    for k in ("placements", "pinout"):
        check(hashes["interconnect/" + k + ".csv"] == review["csv_sha256"][k], "CSV changed")
    ids = [board["id"] for board in layout["boards"]]
    depth = exits["levels"]
    pitch, thickness = layout["pitch_mm"], layout["thickness_mm"]
    check(len(ids) == depth * 2 and pitch == exits["pitch"], "tower size mismatch")
    air = pitch - thickness
    mated_height = review["mated_height_budget_mm"]
    sides = defaultdict(list)
    counts = Counter()
    budgeted = Counter()
    minima = {}
    collisions = []
    mounts = {}

    def record(key, d, *details):
        d = round(d, 6)
        if key not in minima or minima[key]["mm"] > d:
            minima[key] = dict(mm=d, objects=details)
        if d < 0:
            collisions.append(dict(test=key, mm=d, objects=details))

    for board in layout["boards"]:
        bid = board["id"]
        path = root / "connected" / bid / (bid + ".PcbDoc")
        raw = path.read_bytes()
        check(hashlib.sha256(raw).hexdigest() == hashes[bid], bid + " changed")
        data = json.loads(raw)["data"]
        del raw
        check(data["board_thickness_nm"] == round(thickness * NM), bid + " thickness")
        plan = {p["ref"]: p for p in board["parts"]}
        plan.update({p["ref"]: p for p in plugs if p["board"] == bid})
        holes = set()
        parents = {}
        for item in data["objects"]:
            if item["type"] == "outline":
                check(
                    set(map(tuple, item["points"]))
                    == {
                        (x * NM, y * NM)
                        for x in (0, layout["width_mm"])
                        for y in (0, layout["height_mm"])
                    },
                    bid + " outline",
                )
                counts["outlines"] += 1
            if item.get("mount") == "np_thru_hole":
                holes.add((item["x"] / NM, item["y"] / NM, item["drill"] / NM))
            if item["type"] != "footprint":
                continue
            ref = item["name"]
            place = plan.pop(ref)
            pid = pids[item["model_key"]]
            side = place["side"]
            rot = (
                int(place["rotation"]) - (90 if side == "top" else -90) * (pid == "C132267")
            ) % 360
            if ref.startswith("RL"):
                rot = 270 if place["y"] < layout["height_mm"] / 2 else 90
            check(
                (item["x"], item["y"], item["layer"], item["rotation"])
                == (
                    round(float(place["x"]) * NM),
                    round(float(place["y"]) * NM),
                    side.title() + " Layer",
                    rot,
                ),
                bid + " " + ref,
            )
            counts["footprints"] += 1
            if pid not in mesh:
                budgeted[pid] += 1
            pair = boxes(item, place, pid, mesh, mated_height)
            sides[bid, side].append(pair)
            bare, budget = pair
            if pid == HEADER:
                check(side == "top", "unexpected through header")
                tail = max(0, -mesh[pid][0][2] - thickness)
                sides[bid, "bottom"].append(
                    (
                        bare._replace(z=tail, ref=ref + "-tail"),
                        budget._replace(z=tail + 0.2, ref=ref + "-tail"),
                    )
                )
            if pid == IDC:
                check(place["part_id"] == pid and place["model"] == item["value"], ref)
                counts["connectors"] += 1
                parents[item["id"]] = (ref, item["layer"], rot)
                mounts[ref] = (bid, side, budget, place["edge"])
                record(
                    "mated_to_edge",
                    min(
                        budget.x - budget.w / 2,
                        layout["width_mm"] - budget.x - budget.w / 2,
                        budget.y - budget.h / 2,
                        layout["height_mm"] - budget.y - budget.h / 2,
                    ),
                    bid,
                    side,
                    ref,
                )
        check(
            not plan and holes == {(*p, layout["drill_mm"]) for p in layout["holes_mm"]},
            bid + " holes or parts",
        )
        counts["holes"] += len(holes)
        for item in data["objects"]:
            if item.get("parent") not in parents or item["type"] != "pad":
                continue
            ref, layer, rot = parents[item["parent"]]
            p = pins.pop((ref, item["number"]))
            check(
                p["board"] == bid
                and p["mate_pin"] == item["number"]
                and (item["layer"], item["x"], item["y"], item["net"])
                == (layer, round(float(p["x"]) * NM), round(float(p["y"]) * NM), p["net"]),
                item["name"],
            )
            check(
                (item["w"], item["h"]) == pad_sizes[p["pin"]] and item["rotation"] == rot,
                item["name"] + " dimensions",
            )
            counts["connector_pads"] += 1
        del data
    check(
        not pins and counts["connectors"] == len(plugs) and counts["outlines"] == len(ids),
        "incomplete board audit",
    )
    radius = layout["hole_keepout_radius_mm"]
    for (bid, side), pairs in sides.items():
        for bare, body in pairs:
            for i, (x, y) in enumerate(layout["holes_mm"], 1):
                d = radial(body, x, y, radius)
                record("any_body_to_standoff", d, bid, side, body.ref, "H" + str(i))
                if body.pid == IDC:
                    record("mated_to_standoff", d, bid, side, body.ref, "H" + str(i))
                    record(
                        "header_to_standoff",
                        radial(bare, x, y, radius),
                        bid,
                        side,
                        body.ref,
                        "H" + str(i),
                    )
        for (a, aa), (b, bb) in combinations(pairs, 2):
            d = planar(aa, bb)
            if d <= minima.get("any_same_face", {}).get("mm", math.inf):
                record("any_same_face", d, bid, side, a.ref, b.ref)
            if IDC in (a.pid, b.pid):
                suffix = "_to_header" if a.pid == b.pid else "_to_component"
                record("header" + suffix, planar(a, b), bid, side, a.ref, b.ref)
                record("mated" + suffix, d, bid, side, a.ref, b.ref)
    gaps = []
    for col in (0, 1):
        tower = ids[col * depth : (col + 1) * depth]
        for up, down in zip(tower, tower[1:]):
            local = []
            for a, aa in sides[up, "bottom"]:
                for b, bb in sides[down, "top"]:
                    if planar(aa, bb) > 0:
                        continue
                    counts["opposed_body_pairs"] += 1
                    counts["opposed_header_pairs"] += int(a.pid == IDC and b.pid == IDC)
                    d = air - aa.z - bb.z
                    record("mated_adjacent_faces", d, up, down, a.ref, b.ref)
                    local.append((round(d, 6), a.ref, b.ref))
                    if planar(a, b) <= 0:
                        record("bare_adjacent_faces", air - a.z - b.z, up, down, a.ref, b.ref)
            gaps.append(
                dict(
                    tower="LR"[col],
                    upper=up,
                    lower=down,
                    pairs=len(local),
                    worst=min(local, default=None),
                )
            )
    envelopes = []
    seen = set()
    for cable in exits["cables"]:
        ref = cable["ref"]
        bid, side, mount, edge = mounts[ref]
        col, level = divmod(ids.index(bid), depth)
        cx = (col - 0.5) * exits["tower_spacing"]
        cy = layout["height_mm"] / 2
        cz = -level * pitch
        sign = 1 if side == "top" else -1
        check(
            ref not in seen
            and (cable["board"], cable["side"], cable["tower"], cable["level"], cable["edge"])
            == (bid, side, "LR"[col], level + 1, edge),
            ref + " assignment",
        )
        seen.add(ref)
        pts = cable["points"]
        x0, y0, z0 = pts[0]
        check(
            max(
                abs(x0 - cx + layout["width_mm"] / 2 - mount.x),
                abs(y0 + cy - mount.y),
                abs(z0 - cz - sign * exits["z_exit"]),
            )
            < 1e-5,
            ref + " datum",
        )
        lo = [min(a) for a in zip(*pts)]
        hi = [max(a) for a in zip(*pts)]
        # Reserve the wider clamp span across the entire bend, including thickness.
        lo[1] = y0 - max(exits["holder_width"], exits["ribbon_width"]) / 2
        hi[1] = 2 * y0 - lo[1]
        for axis in (0, 2):
            lo[axis] -= RIBBON_THICKNESS / 2
            hi[axis] += RIBBON_THICKNESS / 2
        envelopes.append((lo, hi, ref))
        exit_box = Box(
            (lo[0] + hi[0]) / 2 - cx + layout["width_mm"] / 2,
            mount.y,
            hi[0] - lo[0],
            hi[1] - lo[1],
            max(abs(z0 - cz), abs(lo[2] - cz), abs(hi[2] - cz)) - thickness / 2,
            ref,
            "exit",
        )
        check(
            exit_box.z <= mated_height
            and min(sign * (t - cz) for t in (lo[2], hi[2])) > thickness / 2,
            ref + " exit Z",
        )
        for _, body in sides[bid, side]:
            if ref != body.ref:
                record("exit_to_component_xy", planar(exit_box, body), bid, side, ref, body.ref)
        for i, (x, y) in enumerate(layout["holes_mm"], 1):
            record("exit_to_standoff", radial(exit_box, x, y, radius), bid, side, ref, "H" + str(i))
    check(seen == set(mounts), "missing cable exits")
    for (lo, hi, ref), (low, high, other) in combinations(envelopes, 2):
        d = max(max(lo[i] - high[i], low[i] - hi[i]) for i in range(3))
        record("exit_to_exit", d, ref, other)
    counts.update(
        boards=len(ids),
        registered_step_models=len(mesh),
        ribbon_exits=len(seen),
        adjacent_board_pairs=len(gaps),
    )
    counts["back_to_back_headers"] = sum(
        len(
            {(a.x, a.y) for a, _ in sides[bid, "top"] if a.pid == IDC}
            & {(a.x, a.y) for a, _ in sides[bid, "bottom"] if a.pid == IDC}
        )
        for bid in ids
    )
    return dict(
        format="ttl32.idc.clearance/1",
        units="mm",
        input_sha256=hashes,
        counts=counts,
        towers=2,
        levels=depth,
        pitch_mm=pitch,
        air_between_faces_mm=air,
        registered_step_bounds_mm=mesh,
        height_budgets_mm=MISSING,
        budget_only_instances=budgeted,
        standoff_radius_mm=radius,
        mated_envelope_mm=[MATED_WIDTH, MATED_LENGTH, mated_height],
        ribbon_thickness_mm=RIBBON_THICKNESS,
        reserved_exit_width_mm=max(exits["holder_width"], exits["ribbon_width"]),
        gaps=gaps,
        minimum_clearances=minima,
        collisions=collisions,
        static_check_passed=not collisions,
        limits=[
            "Registered STEP axis-aligned bounds with nominal layout envelopes. Three unregistered models use height budgets.",
            "Male header uses the 6TV01 family model linked to 9TV01 by LCSC. The mated socket and ribbon are reserved envelopes.",
            "Mated checks add 0.10 mm to other STEP heights and 0.20 mm to protruding header tails. Standoffs use layout keepouts.",
            "The cable check ends at each initial bend. Full wire bundles, raceway packing, assembly access and tolerances are outside this check.",
        ],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=HERE.parent / "results/idc")
    parser.add_argument("--frontend", type=Path, default=HERE.parents[3] / "pcbcraft/frontend")
    args = parser.parse_args()
    report = audit(args.root, args.frontend)
    target = args.root / "assembly-clearance.json"
    target.write_text(json.dumps(report, indent=2) + "\n")
    print(report["counts"], len(report["collisions"]), report["collisions"][:5])
    raise SystemExit(bool(report["collisions"]))
