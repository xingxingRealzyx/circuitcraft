#!/usr/bin/env python3
"""Audit native R16 connector placements, adjacent faces, and proposed flex corridors."""

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
import math
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / "results/stack"
NM = 1_000_000
HEADER = "C2905416"
PLUG = "C22426477"
# R16 parts with no registered STEP use **budgets**, not their unregistered visual meshes.
MISSING = {"C132267": 3.0, "C1349756": 1.6, "C2286": 1.0}


def check(test, why):
    if not test:
        raise ValueError(why)


def read(path):
    return json.loads(path.read_bytes())


def models(root, frontend, revision=16):
    source = root / "connected"
    inventory = read(source / "installed.json")
    check(inventory["release_revision"] == revision, f"expected R{revision}")
    expected = {row["model_key"]: pid for pid, row in read(source / "models.json").items()}
    board_ids = {board["id"] for board in read(root / "layout.json")["boards"]}
    parts = {}
    files = {}
    for doc in sorted(source.glob("*/*.PcbDoc")):
        check(doc.parent.name == doc.stem and doc.stem not in files, str(doc))
        raw = doc.read_bytes()
        files[doc.stem] = hashlib.sha256(raw).hexdigest()
        data = json.loads(raw)["data"]
        for key, model in data["models"].items():
            pid = model["manifest"]["id"]
            check(expected.get(key) == pid, f"{pid} model mismatch")
            body = model["manifest"]["facets"]["body"]
            if body["status"] == "ready":
                step = model["resources"][body["source"]["path"]]
                check(
                    hashlib.sha256(step.encode()).hexdigest() == body["source"]["sha256"],
                    f"{pid} STEP mismatch",
                )
                if pid in parts:
                    check(parts[pid]["body"] == body, f"{pid} STEP registration changed")
                else:
                    parts[pid] = dict(body=body, step=step)
            else:
                check(pid in MISSING, f"{pid} has no body or height budget")
        del raw, data
    check(set(files) == board_ids, "missing boards")
    check(set(parts) == set(expected.values()) - MISSING.keys(), "missing STEP")
    proc = subprocess.run(
        ["node", HERE / "step_bounds.cjs", frontend],
        input=json.dumps(parts).encode(),
        stdout=subprocess.PIPE,
        check=True,
    )
    return json.loads(proc.stdout), files, expected


def rows(path):
    with path.open() as f:
        return list(csv.DictReader(f))


def gap(a, b):
    return max(abs(a[0] - b[0]) - (a[2] + b[2]) / 2, abs(a[1] - b[1]) - (a[3] + b[3]) / 2)


def audit(root, frontend):
    mesh, hashes, pids = models(root, frontend)
    layout = read(root / "layout.json")
    gap_z = layout["pitch_mm"] - layout["thickness_mm"]
    check(gap_z == 14.4 and layout["pitch_mm"] == 16, "pitch")
    for source in ("layout.json", "interconnect/placements.csv", "interconnect/pinout.csv"):
        hashes[source] = hashlib.sha256((root / source).read_bytes()).hexdigest()
    plugs = rows(root / "interconnect/placements.csv")
    pins = {(p["ref"], p["pin"]): p for p in rows(root / "interconnect/pinout.csv")}
    faces = defaultdict(list)
    counts = Counter()
    collisions = []
    side_dist = []
    standoff = []
    tightest = (math.inf,)
    tongue_width = 27
    height = 1.5 + 0.15 + 0.45
    turn_r = 4
    outer_margin = 0.2
    straight = 1
    for board in layout["boards"]:
        bid = board["id"]
        doc = root / "connected" / bid / (bid + ".PcbDoc")
        raw = doc.read_bytes()
        check(hashlib.sha256(raw).hexdigest() == hashes[bid], bid + " changed while measuring")
        data = json.loads(raw)["data"]
        del raw
        check(data["board_thickness_nm"] == 1600000, bid + " thickness")
        plan = {r["ref"]: r for r in board["parts"]}
        plan.update({r["ref"]: r for r in plugs if r["board"] == bid})
        holes = set()
        parents = {}
        for item in data["objects"]:
            if item["type"] == "outline":
                check(
                    set(map(tuple, item["points"]))
                    == {(x * NM, y * NM) for x in (0, 100) for y in (0, 100)},
                    bid,
                )
                counts["outlines"] += 1
            if item.get("mount") == "np_thru_hole":
                holes.add((item["x"] / NM, item["y"] / NM, item["drill"] / NM))
            if item["type"] != "footprint":
                continue
            ref = item["name"]
            r = plan.pop(ref)
            x, y, side = float(r["x"]), float(r["y"]), r["side"]
            pid = pids[item["model_key"]]
            rot = (int(r["rotation"]) - (90 if side == "top" else -90) * (pid == "C132267")) % 360
            if ref.startswith("RL"):
                rot = 270 if y < 50 else 90
            check(
                (item["x"], item["y"], item["layer"], item["rotation"])
                == (round(x * NM), round(y * NM), side.title() + " Layer", rot),
                bid + " " + ref,
            )
            counts["footprints"] += 1
            if pid == PLUG:
                check(y in (22.5, 50, 77.5) and (x == 4) == (r["edge"] == "left"), ref + " slot")
                check(
                    r["part_id"] == pid
                    and item["value"] == r["model"]
                    and x in (4, 96)
                    and rot == 90,
                    ref,
                )
                counts["connectors"] += 1
                parents[item["id"]] = (ref, item["layer"])
                # Entire tongue from board edge to 2 mm beyond plug centre.
                box = (3 if x == 4 else 97, y, 6, tongue_width, height, ref, True)
            else:
                w, h = r["w"], r["h"]
                if pid in mesh:
                    lo, hi = mesh[pid]
                    u, v = [2 * max(abs(a), abs(b)) for a, b in zip(lo[:2], hi[:2])]
                    if rot % 180:
                        u, v = v, u
                    w, h = max(w, u), max(h, v)
                    z = hi[2] + 0.10
                    if pid == HEADER:
                        check(side == "top", ref)
                        faces[bid, "bottom"].append(
                            (x, y, w, h, abs(lo[2]) - 1.6 + 0.2, ref + "-tail", False)
                        )
                else:
                    z = MISSING[pid]
                box = (x, y, w, h, z, ref, False)
            faces[bid, side].append(box)
        check(
            not plan and holes == {tuple(p) + (layout["drill_mm"],) for p in layout["holes_mm"]},
            bid + " holes or parts",
        )
        counts["holes"] += len(holes)
        for obj in data["objects"]:
            if obj.get("parent") not in parents or obj["type"] != "pad":
                continue
            ref, layer = parents[obj["parent"]]
            p = pins.pop((ref, obj["number"]))
            check(
                p["board"] == bid
                and (obj["layer"], obj["x"], obj["y"], obj["net"])
                == (layer, round(float(p["x"]) * NM), round(float(p["y"]) * NM), p["net"]),
                obj["name"],
            )
            check(
                (obj["w"], obj["h"], obj["rotation"])
                == (350000 if p["kind"] == "mechanical" else 230000, 660000, 90),
                obj["name"] + " dimensions",
            )
            counts["connector_pads"] += 1
    check(
        not pins and counts["connectors"] == 171 and counts["outlines"] == 25,
        "incomplete connectors",
    )
    for (bid, side), parts in faces.items():
        for index, a in enumerate(parts):
            for b in parts[:index]:
                separation = round(gap(a, b), 4)
                tightest = min(tightest, (separation, bid, side, a[5], b[5]))
                if separation < 0:
                    collisions.append([bid, side, a[5], b[5]])
            for x, y in layout["holes_mm"]:
                d = (
                    math.hypot(max(abs(a[0] - x) - a[2] / 2, 0), max(abs(a[1] - y) - a[3] / 2, 0))
                    - layout["hole_keepout_radius_mm"]
                )
                standoff.append((round(d, 4), bid, a[5], a[6]))
                if d < -1e-6:
                    collisions.append([bid, side, a[5], "standoff"])
            if not a[6]:
                continue
            for b in parts:
                if a is b:
                    continue
                side_dist.append((round(gap(a, b), 4), bid, a[5], b[5], b[6]))

    gaps = []
    ids = sorted(board["id"] for board in layout["boards"])
    cards = []
    for bid in ids:
        top = {p[:2]: p[5] for p in faces[bid, "top"] if p[6]}
        bottom = {p[:2]: p[5] for p in faces[bid, "bottom"] if p[6]}
        cards.append(
            dict(
                board=bid,
                top=len(top),
                bottom=len(bottom),
                back_to_back=[(top[k], bottom[k]) for k in sorted(top.keys() & bottom.keys())],
            )
        )
    for upper, lower in zip(ids, ids[1:]):
        pairs = []
        aligned = []
        for a in faces[upper, "bottom"]:
            for b in faces[lower, "top"]:
                if gap(a, b) > 0:
                    continue
                free = round(gap_z - a[4] - b[4], 4)
                pairs.append((free, a[5], b[5]))
                if a[6] and b[6]:
                    aligned.append((a[5], b[5]))
                if free < 0:
                    collisions.append([upper, lower, a[5], b[5]])
        gaps.append(
            dict(
                upper=upper,
                lower=lower,
                overlap_pairs=len(pairs),
                worst_mm_and_refs=min(pairs),
                opposed_plugs=aligned,
            )
        )
    return dict(
        input_sha256=hashes,
        counts=counts,
        registered_step_bounds_mm=mesh,
        budget_height_mm=MISSING,
        limits="Static board envelopes, mating fingers and first turn only. No sideboard, tool, full harness, FPC fatigue, board bow or tolerance sign-off.",
        estimated_finger_mm=dict(
            width=tongue_width,
            mated=1.5,
            margin=0.15,
            reinforcement_and_flex=0.45,
            edge_to_bend=straight,
            radius=turn_r,
            outer_allowance=outer_margin,
        ),
        air_between_faces_mm=gap_z,
        minimum_adjacent_clearance_mm=min(g["worst_mm_and_refs"][0] for g in gaps),
        opposed_plug_pairs=sum(len(g["opposed_plugs"]) for g in gaps),
        opposed_turn_gap_mm={
            str(r): round(gap_z - 2 * (height + r + outer_margin), 3) for r in (3, 4, 4.4, 5)
        },
        minimum_outboard_room_each_side_mm=straight + turn_r + outer_margin,
        closest_same_face_mm_and_refs=tightest,
        minimum_face_clearance_mm_and_refs=min(v for v in side_dist if not v[-1]),
        minimum_finger_spacing_mm_and_refs=min(v for v in side_dist if v[-1]),
        minimum_standoff_gap_mm_and_ref=min(standoff),
        minimum_finger_standoff_mm_and_ref=min(v for v in standoff if v[-1]),
        top_height_mm=max(a[4] for a in faces[ids[0], "top"]),
        bottom_height_mm=max(a[4] for a in faces[ids[-1], "bottom"]),
        cards=cards,
        back_to_back_pairs=sum(len(c["back_to_back"]) for c in cards),
        gaps=gaps,
        collisions=collisions,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--frontend", type=Path, default=HERE.parents[3] / "pcbcraft/frontend")
    opt = parser.parse_args()
    report = audit(opt.root, opt.frontend)
    (opt.root / "connector-clearance.json").write_text(json.dumps(report, indent=2) + "\n")
    print(
        {
            k: v
            for k, v in report.items()
            if k not in ("gaps", "cards", "registered_step_bounds_mm", "input_sha256", "collisions")
        }
    )
    print(len(report["collisions"]), report["collisions"][:6])
    raise SystemExit(bool(report["collisions"]))
