#!/usr/bin/env python3
"""Estimate parallel straight raceways at fixed tower coordinates.

This estimates cross-section only. An IDC50-equivalent group reserves fifty
circular core areas per 36 signals, including a full final partial group.
The trial pitch/diameter is not a measured wire size. Actual ribbon shape,
bends, joins, power distribution, supports, access and balancing remain open.
"""

import argparse
import csv
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "results/idc4"
GAP = 4.0
OFFSET = 16.0


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def load(root):
    folder = root / "interconnect"
    review = json.loads((folder / "review.json").read_bytes())
    raw = (root / "layout.json").read_bytes()
    require(hashlib.sha256(raw).hexdigest() == review["layout_sha256"], "Layout changed")
    spec = json.loads(raw)

    def read(name):
        path = folder / (name + ".csv")
        require(
            hashlib.sha256(path.read_bytes()).hexdigest() == review["csv_sha256"][name],
            "Changed " + name,
        )
        with path.open(newline="") as f:
            return list(csv.DictReader(f))

    towers = read("towers")
    cuts = read("boundaries")
    old = read("raceways")
    nets = read("nets")
    require(
        review["trial_wire_diameter_mm"] == 0.635 and review["trial_fill"] == 0.60,
        "Changed trial assumptions",
    )
    require(
        min(int(r["remaining"]) for r in old) == review["trial_raceway_minimum_remaining_cores"],
        "Baseline discrepancy",
    )
    require(
        len(towers) == review["boards"] and len(cuts) == len(towers) - 1, "Unexpected tower count"
    )
    require([c["id"] for c in spec["boards"]] == [t["board"] for t in towers], "Card order changed")
    require(len(nets) == review["networks"], "Missing net")
    indexes = {r["board"]: i for i, r in enumerate(towers)}
    changes = Counter()
    for n in nets:
        path = [indexes[b] for b in n["boards"].split()]
        changes[min(path)] += 1
        changes[max(path)] -= 1
    running = 0
    legs = defaultdict(list)
    stations = defaultdict(list)
    old_peaks = Counter()
    for i, cut in enumerate(cuts):
        running += changes[i]
        a, b = towers[i : i + 2]
        require((a["board"], b["board"]) == (cut["start"], cut["end"]), "Inconsistent cut order")
        require(running == int(cut["signal_cores"]), "Signal mismatch at " + a["board"])
        bridge = a["tower"] != b["tower"]
        expected = "bridge" if bridge else a["tower"]
        require(cut["leg"] == expected, "Unexpected boundary")
        old_peaks[expected] = max(old_peaks[expected], running)
        name = a["tower"] + "-" + b["tower"] if bridge else a["tower"]
        legs[name].append(cut)
        stations[name].extend([a, b])
    require(dict(old_peaks) == review["peak_signal_wires"], "Peaks disagree with the frozen table")
    return review, spec, old, legs, stations


def estimate(signals, diameter, fill, inner, existing, per_group, contacts):
    # Recreate the published continuously divisible estimate first. Size the
    # new ducts for whole equivalent groups, balanced over parallel channels.
    area = math.pi * (diameter / 2) ** 2
    cap = math.floor(inner**2 * fill / area)
    prior = math.ceil(signals * contacts / per_group)
    groups = math.ceil(signals / per_group)
    groups_per_duct = cap // contacts
    require(groups_per_duct > 0, "One equivalent group exceeds a duct")
    count = max(existing, math.ceil(groups / groups_per_duct))
    peak = math.ceil(groups / count) * contacts
    fill_pct = 100 * area * peak / inner**2
    require(0 < fill_pct <= 100 * fill, "Proposed fill exceeds limit")
    return {
        "signal_cores": signals,
        "trial_wire_mm": diameter,
        "max_fill_pct": 100 * fill,
        "baseline_ducts": existing,
        "baseline_with_returns": prior,
        "baseline_remaining_cores": cap * existing - prior,
        "parallel_ducts": count,
        "additional_ducts": count - existing,
        "cores_per_duct": cap,
        "capacity_cores": count * cap,
        "equivalent_groups": groups,
        "whole_group_demand": contacts * groups,
        "peak_cores_per_duct": peak,
        "peak_fill_pct": round(fill_pct, 3),
        "remaining_cores": cap * count - groups * contacts,
        "remaining_whole_groups": count * groups_per_duct - groups,
    }


def rows(root):
    review, spec, old, legs, stations = load(root)
    base = {
        (r["leg"], float(r["diameter_mm"])): r
        for r in old
        if r["scenario"] == "signals_plus_14_per_36"
    }
    trials = sorted({d for leg, d in base})
    require(trials == [0.635, 0.711], "Changed baseline diameters")
    centers = sorted({float(r["x_mm"]) for entries in stations.values() for r in entries})
    pitch = min(centers[i] - centers[i - 1] for i in range(1, len(centers)))
    for name, segments in legs.items():
        peak = max(segments, key=lambda c: int(c["signal_cores"]))
        records = stations[name]
        a, b = records[0], records[-1]
        x0, y0, z0 = (float(a[k + "_mm"]) for k in "xyz")
        x1, y1, z1 = (float(b[k + "_mm"]) for k in "xyz")
        bridge = peak["leg"] == "bridge"
        require(
            y0 == y1 and ((z0 == z1 and x0 != x1) if bridge else (x0 == x1 and z0 != z1)),
            "Unsupported tower axes",
        )
        for diameter in trials:
            source = base[peak["leg"], diameter]
            outer, wall, inner = (int(source[k + "_mm"]) for k in ("outer", "wall", "clear"))
            require(inner == outer - 2 * wall, "Wrong duct wall thickness")
            estimate_row = estimate(
                int(peak["signal_cores"]),
                diameter,
                review["trial_fill"],
                inner,
                int(source["ducts"]),
                review["signals_per_pair"],
                review["contacts_per_pair"],
            )
            if estimate_row["signal_cores"] == review["peak_signal_wires"][peak["leg"]]:
                require(
                    estimate_row["baseline_remaining_cores"] == int(source["remaining"]),
                    "Original capacity differs",
                )
            n = estimate_row["parallel_ducts"]
            span = n * outer + (n - 1) * GAP
            # Place vertical banks behind each board on +Y. Cross-tower banks
            # are a second, more distant row, without elbows or termination boxes.
            rear = y0 + spec["height_mm"] / 2 + OFFSET
            axes = []
            if bridge:
                edge = rear + float(base[a["tower"], diameter]["outer_mm"]) + GAP
                for j in range(n):
                    y = edge + outer / 2 + j * (outer + GAP)
                    axes.append([[x0, y, z0], [x1, y, z1]])
            else:
                require(span < pitch, "Vertical bank exceeds tower pitch")
                for j in range(n):
                    x = x0 + (j - (n - 1) / 2) * (outer + GAP)
                    axes.append([[x, rear + outer / 2, z0], [x, rear + outer / 2, z1]])
            yield {
                "scope": "cross_section_estimate_only",
                "option": "nominal" if diameter == 0.635 else "sensitivity",
                "segment": name,
                "axis": "X" if bridge else "Z",
                "start": a["board"],
                "end": b["board"],
                "peak_start": peak["start"],
                "peak_end": peak["end"],
                **estimate_row,
                "outer_mm": outer,
                "wall_mm": wall,
                "clear_side_mm": inner,
                "bank_span_mm": span,
                "gap_mm": GAP,
                "straight_axes_mm": json.dumps(axes, separators=(",", ":")),
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    target = args.out or args.root / "raceway-options.csv"
    data = list(rows(args.root))
    with target.open("x", newline="") as f:
        out = csv.DictWriter(f, fieldnames=list(data[0]), lineterminator="\n")
        out.writeheader()
        out.writerows(data)
    for option in ("nominal", "sensitivity"):
        sample = [r for r in data if r["option"] == option]
        print(
            option,
            "worst baseline",
            min(r["baseline_remaining_cores"] for r in sample),
            "min remaining",
            min(r["remaining_cores"] for r in sample),
            "max fill %",
            max(r["peak_fill_pct"] for r in sample),
        )


if __name__ == "__main__":
    main()
