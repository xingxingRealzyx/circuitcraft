#!/usr/bin/env python3
"""Allocate physical IDC50 terminals to four-layer cards and regenerate all loom tables."""

import argparse
from collections import defaultdict
from itertools import combinations
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile

if __package__:
    from . import idc, pcbcraft as native
else:
    import idc
    import pcbcraft as native

for var in (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
):
    os.environ[var] = "1"
import numpy as np  # noqa: E402
from scipy.optimize import linear_sum_assignment  # noqa: E402

RESULTS = Path(__file__).resolve().parents[1] / "results"
ROOT = RESULTS / "idc4"
MODELS = RESULTS / "idc/connected/models.json"
SOURCE = RESULTS / "led-quick12/board.json"


def towers(layout, maximum=15):
    """Physical lookup in electrical service order, including a partial last tower."""
    cards = layout["boards"]
    idc.require(1 <= maximum <= 15 and cards, "invalid tower size")
    idc.require(
        [c["id"] for c in cards] == [f"B{i + 1:02}" for i in range(len(cards))],
        "nonconsecutive board IDs",
    )
    height = min(len(cards), maximum)
    cols = math.ceil(len(cards) / height)
    result = {}
    for index, card in enumerate(cards):
        col, offset = divmod(index, height)
        used = min(height, len(cards) - height * col)
        level = height - 1 - offset if col % 2 else height - used + offset
        result[card["id"]] = dict(
            board=card["id"],
            tower=f"T{col + 1:02}",
            level=level + 1,
            x_mm=(col - (cols - 1) / 2) * idc.STACK_SPACING,
            y_mm=0,
            z_mm=-level * layout["pitch_mm"],
        )
    return result


def local_pads(card, parts, models):
    """Project released R17 pad centres exactly like the editable board importer."""
    result = defaultdict(list)
    for p in card["parts"]:
        ref = p["ref"]
        part = parts[ref]
        mid = part["part_id"]
        model = models[mid]
        sign = -1 if p["side"] == "bottom" else 1
        rotation = (p["rotation"] - 90 * sign * (mid == "C132267")) % 360
        if ref.startswith("RL"):
            rotation = 270 if p["y"] < 50 else 90
        names = native.pinmap(part)
        idc.require(
            part["mpn"] == model["mpn"] and set(names) == {k["number"] for k in model["pads"]},
            f"{ref} pin set",
        )
        for pad in model["pads"]:
            n = names[pad["number"]]
            if not n or n in native.POWER or n.startswith("NC_"):
                continue
            x, y = map(native.nm, pad["xy_mm"])
            dx, dy = native.turn(sign * x, y, rotation)
            result[n].append(
                (
                    (native.nm(p["x"]) + dx) / native.NM,
                    (native.nm(p["y"]) + dy) / native.NM,
                    0 if pad["mount"] == "thru_hole" else sign,
                )
            )
    return result


def choose(names, devices, slots, links=None, top=True, *, spare=False):
    """Use exact rectangular assignment within each candidate set of physical sockets."""
    names = sorted(names)
    count = max(
        math.ceil(len(names) / len(idc.SIGNALS)),
        math.ceil(sum(map(idc.critical, names)) / len(idc.SHIELDED)),
    )
    available = [i for i, (u, _) in enumerate(slots) if not top or u["side"] == "top"]
    if spare and count and count < len(available):
        count += 1
    if top and count > len(available):
        available = list(range(len(slots)))
    idc.require(count <= len(available), f"{len(names)} signals require {count} sockets")
    if not names:
        return (), {}
    columns = [
        (i, p, *slots[i][1][p], 1 if slots[i][0]["side"] == "top" else -1)
        for i in available
        for p in idc.SIGNALS
    ]
    idx, pin, x, y, z = np.array(columns).T
    prohibited = np.array([p not in idc.SHIELDED for p in pin])
    # Penalise extensions across already heavily occupied cuts.
    allboxes = boxes(devices)
    prices = []
    for dim in range(2):
        grid = np.arange(0.5, 100.0)
        demand = np.sum(
            (allboxes[:, dim, None] < grid) & (allboxes[:, dim + 2, None] > grid), axis=0
        )
        prices.append(np.r_[0.0, np.cumsum(np.square(demand / 100.0) * 0.75)])
    matrix = np.empty((len(names), len(columns)))
    for i, n in enumerate(names):
        px, py, pz = np.array(devices[n]).T
        dx, dy = np.abs(px[:, None] - x), np.abs(py[:, None] - y)
        side = pz[:, None] * z < 0
        near = np.min(np.maximum(dx, dy) + 0.4142 * np.minimum(dx, dy) + side * 9, axis=0)
        delta = np.zeros_like(x)
        for u, v, price in zip((x, y), (px, py), prices):
            w = u.clip(v.min(), v.max())
            delta += np.abs(u - w) + np.abs(
                price[np.rint(u).astype(int)] - price[np.rint(w).astype(int)]
            )
        # A weak wire-order tie breaker discourages crossings along the same edge.
        cost = (
            delta
            + 0.47 * near
            + 0.012 * np.square((y - py.mean()) / 3)
            + 2 * (pin % 2 == 0)
            + 4 * np.all(side, axis=0)
        )
        if links and n in links:
            tx, ty = links[n]
            cost += 0.012 * np.abs(x - tx) + 0.026 * np.abs(y - ty)
        if idc.critical(n):
            cost[prohibited] = np.inf
        matrix[i] = cost
    best = None
    for group in combinations(available, count):
        if top and sum(slots[i][0]["side"] == "top" for i in group) < min(4, count):
            continue
        eligible = np.flatnonzero(np.isin(idx, group))
        dest = eligible[linear_sum_assignment(matrix[:, eligible])[1]]
        score = matrix[np.arange(len(names)), dest].sum()
        if best is None or score < best[0]:
            best = (score, group, dest)
    return best[1], {n: (int(idx[j]), int(pin[j])) for n, j in zip(names, best[2])}


def boxes(devices):
    def rect(vals):
        xs, ys, _ = zip(*vals)
        return min(xs), min(ys), max(xs), max(ys)

    return np.array([rect(v) for v in devices.values()]).reshape((-1, 4))


def metrics(devices, assignment, slots):
    total = {n: list(pts) for n, pts in devices.items()}
    extension = 0.0
    lead = 0.0
    for n, (i, pin) in assignment.items():
        x, y = slots[i][1][pin]
        xx, yy, _ = zip(*devices[n])
        extension += max(0, x - max(xx), min(xx) - x) + max(0, y - max(yy), min(yy) - y)
        lead += min(
            max(abs(x - u), abs(y - v)) + 0.4142 * min(abs(x - u), abs(y - v))
            for u, v, z in devices[n]
        )
        total[n].append((x, y, 0))
    rect = boxes(total)
    cuts = np.arange(0.5, 100.0)
    peaks = [
        int(np.sum((rect[:, d, None] < cuts) & (rect[:, d + 2, None] > cuts), axis=0).max())
        for d in (0, 1)
    ]
    return dict(
        hpwl_mm=round(float((rect[:, 2:] - rect[:, :2]).sum()), 4),
        idc_extension_mm=round(extension, 4),
        nearest_octile_mm=round(lead, 4),
        peak_x=peaks[0],
        peak_y=peaks[1],
    )


def plan(card, ends, devices, slots, links, top=True, compare=False, gain=None):
    bid = card["id"]
    indices, assignment = choose(ends, devices, slots, links, top)
    original = assignment
    if gain is not None and len(indices) < (4 if top else len(slots)):
        group, second = choose(ends, devices, slots, links, top, spare=True)
        before = metrics(devices, assignment, slots)
        trial = metrics(devices, second, slots)
        if trial["hpwl_mm"] < before["hpwl_mm"] * (1.0 - gain) and {
            i for i, _ in second.values()
        } == set(group):
            indices, assignment = group, second
    # Keep neighbours stable when trialling a single card's connector count.
    links.update({n: slots[k][1][p] for n, (k, p) in original.items()})
    picked = {v: k for k, v in assignment.items()}
    units = []
    pins = []
    for slot in indices:
        pose, xy = slots[slot]
        ref = f"JX{bid[1:]}{slot + 1:02}"
        units.append(dict(board=bid, ref=ref, **pose))
        for p in idc.PINS:
            net = "GND" if p in idc.GND else "VCC" if p in idc.VCC else picked.get((slot, p), "")
            kind = "power" if p not in idc.SIGNALS else "signal" if net else "spare"
            x, y = xy[p]
            pins.append(dict(board=bid, ref=ref, pin=p, net=net, kind=kind, mate_pin=p, x=x, y=y))
    info = dict(board=bid, **metrics(devices, assignment, slots))
    if gain is not None:
        info.update(
            spare_added=assignment != original,
            minimum_socket_hpwl_mm=metrics(devices, original, slots)["hpwl_mm"],
        )
    if compare:
        _, baseline = idc.plan(bid, ends, slots)
        old = {
            p["net"]: (int(p["ref"][-2:]) - 1, p["pin"]) for p in baseline if p["kind"] == "signal"
        }
        info.update({"centre_" + k: v for k, v in metrics(devices, old, slots).items()})
    return indices, units, pins, info


def build(
    root=ROOT,
    models_path=MODELS,
    source=SOURCE,
    *,
    depth=15,
    top=True,
    compare=False,
    gain=None,
    only=(),
):
    out = root / "interconnect"
    idc.require(
        root.resolve() != (RESULTS / "idc").resolve(), "refuse to modify original IDC layout"
    )
    idc.require(not out.exists(), f"destination already exists: {out}")
    cards, points, signature = idc.source(root)
    layout = native.read(root / "layout.json")
    raw = source.read_bytes()
    idc.require(
        hashlib.sha256(raw).hexdigest() == layout["source_sha256"], "changed schematic source"
    )
    board = json.loads(raw)
    parts = {p["ref"]: p for group in ("chips", "connectors", "passives") for p in board[group]}
    models = native.read(models_path)
    slots = idc.sites(models[idc.PART])
    attached = defaultdict(dict)
    for name, targets in points.items():
        for bid, pts in targets.items():
            attached[bid][name] = pts
    idc.require(
        not only or (gain is not None and set(only) <= {c["id"] for c in cards}),
        "bad extra header selection",
    )
    idc.require(gain is None or 0 <= gain < 1, "gain must be in [0,1)")
    choices, links = {}, {}
    stats, units, pins, counts = [], [], [], []
    for c in cards:
        bid = c["id"]
        devices = local_pads(c, parts, models)
        selections, u, p, info = plan(
            c,
            attached[bid],
            devices,
            slots,
            links,
            top,
            compare,
            gain if not only or bid in only else None,
        )
        if gain is not None:
            info.setdefault("spare_added", False)
            info.setdefault("minimum_socket_hpwl_mm", info["hpwl_mm"])
        choices[bid] = selections
        stats.append(info)
        units += u
        pins += p
        n = len(attached[bid])
        counts.append(
            dict(
                board=bid,
                signals=n,
                populated_pairs=len(u),
                top=sum(a["side"] == "top" for a in u),
                bottom=sum(a["side"] == "bottom" for a in u),
                ground=len(u) * 10,
                vcc=len(u) * 4,
                contacts=50 * len(u),
                nc=len(u) * 36 - n,
                spare_with_8=idc.CAPACITY - n,
            )
        )
    # Write into a staging tree so readers cannot see partial connectors or stale wire tables.
    with tempfile.TemporaryDirectory(prefix=".idc-", dir=root) as temp:
        stage = Path(temp)
        (stage / "interboard.csv").write_bytes((root / "interboard.csv").read_bytes())
        idc.publish(
            stage,
            cards,
            points,
            signature,
            layout,
            slots,
            units,
            pins,
            counts,
            False,
            selected=choices,
            towers=towers(layout, depth),
            extra_tables={"pin_costs": stats},
        )
        folder = stage / "interconnect"
        report = native.read(folder / "review.json")
        report.update(
            max_signals_per_board=288 if any(c["bottom"] for c in counts) else 144,
            model_snapshot_sha256=hashlib.sha256(models_path.read_bytes()).hexdigest(),
            max_cards_per_tower=depth,
            allocation="Minimum-cost physical IDC contact assignment; HPWL and cut demand are estimates, not routed lengths.",
        )
        if gain is not None:
            report["added_sockets"] = sum(row.get("spare_added", False) for row in stats)
        (folder / "review.json").write_text(json.dumps(report, indent=2) + "\n")
        idc.require(not out.exists(), f"destination appeared: {out}")
        folder.rename(out)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--models", type=Path, default=MODELS)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--depth", type=int, default=15)
    parser.add_argument("--both-faces", action="store_true")
    parser.add_argument("--compare", action="store_true")
    parser.add_argument(
        "--gain", type=float, help="Allow one extra header when it cuts card HPWL by this fraction"
    )
    parser.add_argument(
        "--only", nargs="+", default=[], help="Limit extra-header candidates to these cards"
    )
    args = parser.parse_args()
    result = build(
        args.root,
        args.models,
        args.source,
        depth=args.depth,
        top=not args.both_faces,
        compare=args.compare,
        gain=args.gain,
        only=args.only,
    )
    print(
        result["boards"],
        "boards,",
        result["fitted_pairs"],
        "connectors,",
        result["networks"],
        "signal nets,",
        result["signal_terminals"],
        "taps",
    )
