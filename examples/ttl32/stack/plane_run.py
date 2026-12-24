#!/usr/bin/env python3
"""Fill two dedicated inner planes and optional full-face outer ground pours.

Use nonoverlapping, edge-sharing native regions to bound triangulation cost.
PCBCraft alone fills the copper. Reopen the saved file for native connectivity
and DRC. Independently verify the saved areas, seam contacts and via spans.
"""

import argparse
import json
import math
import shutil
import tempfile
import time
import uuid
from bisect import bisect_left, bisect_right
from collections import Counter
from pathlib import Path

if __package__:
    from .pour import companions, native, require, save, sha, zone_hits
else:
    from pour import companions, native, require, save, sha, zone_hits

NM = 1_000_000


def span(via, layers):
    """Match PCBCraft stackup::span for plated vias in physical layer order."""

    def index(name):
        return layers.index({"Top Layer": "F.Cu", "Bottom Layer": "B.Cu"}.get(name, name))

    if via.get("end_layer"):
        names = (via.get("layer", "F.Cu"), via["end_layer"])
    else:
        names = via.get("layers")
    if not names or any(n in ("*.Cu", "F&B.Cu") for n in names):
        return 0, len(layers) - 1
    ids = list(map(index, names))
    require(min(ids) < max(ids), f"zero span on {via['id']}")
    return min(ids), max(ids)


def planes(data, ground=None, power=None, *, outer=False):
    layers = [v["name"] for v in data["layers"]]
    require(
        len(set(layers)) == len(layers) >= 4 and layers[0] == "F.Cu" and layers[-1] == "B.Cu",
        "invalid layer stack",
    )
    pairs = []
    for role, net, override in (("ground", "GND", ground), ("power", "VCC", power)):
        names = [v["name"] for v in data["layers"] if v.get("role") == role]
        name = override or (names[0] if len(names) == 1 else None)
        require(name in layers[1:-1], f"specify one inner --{role} layer")
        require(
            not any(
                o["type"] == "track" and o["layer"] == name and o["net"] != net
                for o in data["objects"]
            ),
            f"signal tracks on {name}",
        )
        pairs.append((name, net))
    require(pairs[0][0] != pairs[1][0], "planes must use different layers")
    if outer:
        pairs.extend([(layers[0], "GND"), (layers[-1], "GND")])
    return layers, pairs


def boundaries(left, right, vias, net, count):
    """Each strip must have an anchor. Favour cuts away from annular rings."""
    anchors = sorted(v["x"] for v in vias if v["net"] == net)
    require(anchors, f"no direct {net} vias")
    foreign = sorted(v["x"] for v in vias if v["net"] != net)
    count = count or max(1, min(20, math.ceil(len(foreign) / 115)))
    require(1 <= count <= 64, "invalid strip count")
    width = (right - left) / count
    cuts = [left]
    for k in range(1, count):
        target = round(left + k * width)
        candidates = []
        for x in range(target - round(width * 0.36), target + round(width * 0.36), 50_000):
            i = bisect_right(anchors, x)
            if i == 0 or i == len(anchors) or anchors[i - 1] <= cuts[-1]:
                continue
            nearest = min(anchors[i] - x, x - anchors[i - 1])
            crossed = bisect_right(foreign, x + 500_000) - bisect_left(foreign, x - 500_000)
            score = (
                max(0, 350_000 - nearest),
                crossed + 3 * abs(x - target) / width,
                abs(x - target),
            )
            candidates.append((score, x))
        if candidates:
            cuts.append(min(candidates)[1])
    cuts.append(right)
    return cuts


def contact_intervals(edges):
    merged = []
    for a, b in sorted(edges):
        if not merged or a > merged[-1][1]:
            merged.append([a, b])
        else:
            merged[-1][1] = max(merged[-1][1], b)
    return merged


def verify_seam(x, edges1, edges2):
    a, b = contact_intervals(edges1), contact_intervals(edges2)
    widths = [min(v, y) - max(u, w) for u, v in a for w, y in b if min(v, y) > max(u, w)]
    return {
        "x_mm": x / NM,
        "shared_mm": sum(widths) / NM,
        "longest_mm": max(widths, default=0) / NM,
    }


def verify_plane(zones, cuts, vias, net, layer, area, nets, clearance, thickness):
    require(len(zones) == len(cuts) - 1, "zone count")
    seams = []
    prev = None
    area2 = 0
    removed = 0
    triangles = []
    for zone, lo, hi in zip(zones, cuts, cuts[1:]):
        require(
            zone["filled"]
            and zone["remove_islands"]
            and zone["thermal"]["vias"] == "solid"
            and zone["thermal"]["pads"] == "solid",
            "plane policy changed",
        )
        require(
            zone["net"] == net
            and zone["layer"] == layer
            and zone["clearance"] == clearance
            and zone["min_thickness"] == thickness,
            "zone rule mismatch",
        )
        require(sorted({x for x, _ in zone["points"]}) == [lo, hi], "wrong boundary")
        removed += zone["removed_islands"]
        left, right = [], []
        twice = 0
        for tri in zone["filled_polygons"]:
            (ax, ay), (bx, by), (cx, cy) = tri
            xmin, xmax = min(ax, bx, cx), max(ax, bx, cx)
            require(lo <= xmin <= xmax <= hi, "filled triangle outside strip")
            twice += abs((bx - ax) * (cy - ay) - (by - ay) * (cx - ax))
            if xmin == lo or xmax == hi:
                for (x, y), (u, v) in zip(tri, (tri[1], tri[2], tri[0])):
                    if x == u and x in (lo, hi) and y != v:
                        (left if x == lo else right).append((min(y, v), max(y, v)))
        require(
            math.isclose(twice / 2e12, zone["area_mm2"], rel_tol=1e-8, abs_tol=1e-6),
            "native area mismatch",
        )
        area2 += twice
        if prev is not None:
            seams.append(verify_seam(lo, prev, left))
        prev = right
        triangles.extend(zone["filled_polygons"])
    samples = []
    same, other = set(), set()
    for via in vias:
        rid = via["id"]
        (same if via["net"] == net else other).add(rid)
        r = (via["diameter"] + via["drill"]) // 4
        for dx, dy in ((-r, 0), (r, 0), (0, r), (0, -r)):
            samples.append((via["x"] + dx, via["y"] + dy, rid))
    hits = zone_hits(triangles, samples)
    missing = sorted(v for v in same if hits[v] == 0)
    partial = sorted(v for v in same if 0 < hits[v] < 4)
    wrong = sorted(other.intersection(hits))
    return {
        "layer": layer,
        "net": net,
        "regions": len(zones),
        "seams": seams,
        "seam_ok": all(s["longest_mm"] >= thickness / NM for s in seams),
        "area_mm2": round(area2 / 2e12, 6),
        "coverage": round(area2 / (2e12 * area), 8),
        "triangles": len(triangles),
        "removed_islands": removed,
        "same_net_vias": len(same),
        "contacted_vias": len(same) - len(missing),
        "missing_contact": missing,
        "partial_contact": partial,
        "foreign_overlap": wrong,
        "all_vias_contacted": not (missing or wrong or partial),
        "component_count": nets[net]["component_count"],
        "unconnected_count": nets[net]["unconnected_count"],
    }


def outer_checks(reports, layers, vias):
    """Require each outer fill to share an actual plated GND contact with the inner plane."""
    outer = [p for p in reports if p["layer"] in (layers[0], layers[-1])]
    if not outer:
        return {}
    require({p["layer"] for p in outer} == {layers[0], layers[-1]}, "missing outer ground fill")
    (inner,) = [p for p in reports if p["layer"] in layers[1:-1] and p["net"] == "GND"]
    ground = {v["id"] for v in vias if v["net"] == "GND"}

    def contacts(p):
        return ground.difference(
            p["span_excludes_plane"], p["missing_contact"], p["partial_contact"]
        )

    anchors = contacts(inner)
    for face in outer:
        require(face["net"] == "GND" and face["regions"] == 1, "expected one ground zone per face")
        face["stitching_vias"] = len(anchors & contacts(face))
    return {
        "outer_coverage_ok": all(p["coverage_ok"] for p in outer),
        "ground_stitching_ok": all(
            p["stitching_vias"] > 0 and not p["foreign_overlap"] for p in outer
        ),
    }


def inspect(src, target, layers, regions, clearance, thickness, area, conn, drc):
    original = json.loads(src.read_bytes())["data"]
    doc = json.loads(target.read_bytes())
    data = doc["data"]
    copper = [o for o in data["objects"] if o["type"] == "zone"]
    data["objects"] = [o for o in data["objects"] if o["type"] != "zone"]
    require(data == original, "native save changed non-plane data")
    require(drc.get("engine") == "pcbcraft", "expected native PCBCraft DRC")
    require(
        doc["revision"] == conn["revision"] == drc["revision"]
        and conn["document_id"] == drc["document_id"],
        "inspection revision mismatch",
    )
    require(len(copper) == sum(len(cuts) - 1 for _, _, cuts in regions), "missing region")
    vias = [o for o in data["objects"] if o["type"] == "via"]
    spans = {v["id"]: span(v, layers) for v in vias}
    require(len(spans) == len(vias), "duplicate via id")
    nets = {n["name"]: n for n in conn["nets"]}
    reports = []
    req = src.parent / "requirements.json"
    policy = json.loads(req.read_bytes()).get("policy", {}) if req.exists() else {}
    goals = policy.get("copper_pour", {}).get("layers", {})
    for layer, net, cuts in regions:
        zones = sorted((o for o in copper if o["layer"] == layer), key=lambda z: z["x"])
        index = layers.index(layer)
        crossing = [v for v in vias if spans[v["id"]][0] <= index <= spans[v["id"]][1]]
        p = verify_plane(zones, cuts, crossing, net, layer, area, nets, clearance, thickness)
        goal = goals.get(layer, {})
        require(goal.get("net", net) == net, f"plane net differs from frozen plan for {layer}")
        p["min_coverage"] = goal.get("min_coverage")
        if layer in (layers[0], layers[-1]):
            p["min_coverage"] = max(0.10, p["min_coverage"] or 0)
        p["coverage_ok"] = p["min_coverage"] is None or p["coverage"] >= p["min_coverage"]
        p["span_excludes_plane"] = [
            v["id"]
            for v in vias
            if v["net"] == net and not spans[v["id"]][0] <= index <= spans[v["id"]][1]
        ]
        reports.append(p)
    counts = Counter(d["severity"] for d in drc["diagnostics"])
    codes = Counter(d["code"] for d in drc["diagnostics"])
    require(
        conn["unconnected_count"] == drc["unconnected_count"], "inconsistent native connectivity"
    )
    inner = [p for p in reports if p["layer"] in layers[1:-1]]
    return {
        **outer_checks(reports, layers, vias),
        "board": src.stem,
        "source_sha256": sha(src),
        "pcb_sha256": sha(target),
        "revision": doc["revision"],
        "layers": layers,
        "plane_seams_ok": all(p["seam_ok"] for p in reports),
        "inner_coverage_ok": all(p["coverage_ok"] for p in inner),
        "tracks": sum(o["type"] == "track" for o in data["objects"]),
        "vias": len(vias),
        "via_spans": dict(Counter(layers[a] + ".." + layers[b] for a, b in spans.values())),
        "planes": reports,
        "board_area_mm2": area,
        "power_vias_ok": all(p["all_vias_contacted"] for p in inner),
        "power_nets_joined": all(p["component_count"] == 1 for p in reports),
        "power_gaps": [wire for wire in conn["airwires"] if wire["net"] in ("GND", "VCC")],
        "unconnected_count": conn["unconnected_count"],
        "fully_connected": conn["fully_connected"],
        "connectivity_complete": conn["complete"],
        "drc_valid": drc["valid"],
        "errors": counts["error"],
        "warnings": counts["warning"],
        "codes": dict(sorted(codes.items())),
        "scope": "Native DRC, connectivity and direct plane contact checks. No simulation or fabrication release.",
    }


def run(src, out, *, bands=0, ground=None, power=None, outer=False):
    t = time.monotonic()
    src, out = Path(src).resolve(), Path(out).resolve()
    require(src.is_file() and src.suffix == ".PcbDoc", "expected .PcbDoc")
    require(
        src.parent != out and (not out.exists() or not any(out.iterdir())),
        "use an empty independent output directory",
    )
    digest = sha(src)
    files = companions(src, digest)
    doc = json.loads(src.read_bytes())
    data = doc["data"]
    layers, pairs = planes(data, ground, power, outer=outer)
    require(not any(o["type"] == "zone" for o in data["objects"]), "source already poured")
    (outline,) = [o for o in data["objects"] if o["type"] == "outline"]
    xs, ys = zip(*outline["points"])
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    require(
        set(map(tuple, outline["points"])) == {(x, y) for x in (x0, x1) for y in (y0, y1)},
        "expected rectangular outline",
    )
    area = (x1 - x0) * (y1 - y0) / 1e12
    clearance = max(data["rules"]["clearance"], 150000)
    thickness = max(data["rules"]["min_track_width"], 250000)
    vias = [(v, span(v, layers)) for v in data["objects"] if v["type"] == "via"]
    regions = []
    for layer, net in pairs:
        idx = layers.index(layer)
        crossing = [v for v, (lo, hi) in vias if lo <= idx <= hi]
        # Each mixed signal face needs one zone so island pruning can see every anchor.
        cuts = [x0, x1] if idx in (0, len(layers) - 1) else boundaries(x0, x1, crossing, net, bands)
        regions.append((layer, net, cuts))
        for a, b in zip(cuts, cuts[1:]):
            key = f"{digest}/{layer}/{net}/{a}/{b}"
            data["objects"].append(
                {
                    "type": "zone",
                    "id": str(uuid.uuid5(uuid.NAMESPACE_OID, key)),
                    "layer": layer,
                    "net": net,
                    "points": [[b, y1], [a, y1], [a, y0], [b, y0]],
                    "x": (a + b) // 2,
                    "y": (y0 + y1) // 2,
                    "clearance": clearance,
                    "min_thickness": thickness,
                }
            )
    doc["revision"] += 1
    out.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(prefix="planes-", dir=out.parent) as tmp:
        tmp = Path(tmp)
        seed = tmp / "input.PcbDoc"
        folder = tmp / src.stem
        folder.mkdir()
        target = folder / src.name
        seed.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")))
        del doc, data
        opts = {"remove_islands": True, "thermal": {"pads": "solid", "vias": "solid"}}
        (fill,) = native(seed, [("board.pour", opts), ("document.save_as", {"path": str(target)})])
        require(fill["committed"] and fill["refilled"], "refill failed")
        t1 = time.monotonic()
        conn, drc = native(target, [("board.connectivity", {}), ("board.drc", {})])
        t2 = time.monotonic()
        save(folder / "pour.json", fill)
        save(folder / "connectivity.json", conn)
        save(folder / "drc.json", drc)
        report = inspect(src, target, layers, regions, clearance, thickness, area, conn, drc)
        require(report["source_sha256"] == digest, "source changed")
        extra = ("outer_coverage_ok", "ground_stitching_ok") if outer else ()
        report["layout_checks_ok"] = all(
            report[key]
            for key in (
                "plane_seams_ok",
                "inner_coverage_ok",
                "power_vias_ok",
                "power_nets_joined",
                "connectivity_complete",
                "fully_connected",
                "drc_valid",
                *extra,
            )
        )
        for name, path in files.items():
            shutil.copy2(path, folder / name)
        report["companions"] = {name: sha(folder / name) for name in files}
        report["seconds"] = {
            "pour": round(t1 - t, 3),
            "native_checks": round(t2 - t1, 3),
            "audit": round(time.monotonic() - t2, 3),
        }
        save(folder / "summary.json", report)
        if out.exists():
            out.rmdir()
        folder.rename(out)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--ground")
    parser.add_argument("--power")
    parser.add_argument("--outer", action="store_true", help="pour and check GND on both signal faces")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="keep reports but exit nonzero for open nets, errors or deficient inner planes",
    )
    parser.add_argument(
        "--bands", type=int, default=0, help="target strips per plane, 0 for automatic"
    )
    args = parser.parse_args()
    target = args.out or args.source.resolve().parents[2] / "final" / args.source.stem
    report = run(
        args.source, target, ground=args.ground, power=args.power, bands=args.bands, outer=args.outer
    )
    print(
        report["board"],
        report["seconds"],
        report["power_vias_ok"],
        report["power_nets_joined"],
        report["plane_seams_ok"],
        report["codes"],
    )
    if args.strict and not report["layout_checks_ok"]:
        raise SystemExit(1)
