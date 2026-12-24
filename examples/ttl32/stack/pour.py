#!/usr/bin/env python3
"""Fill and independently inspect the two dedicated TTL32 inner planes.

This is a layout check only. It never exports fabrication data, changes a source
board or invokes a simulator. Native DRC failures are retained in the report.
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import uuid
from bisect import bisect_left, bisect_right
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PCB = (
    os.environ.get("PCB")
    or shutil.which("pcb")
    or str(ROOT.parents[2] / "pcbcraft/target/release/pcb")
)
LAYERS = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
PLANES = {"In1.Cu": "GND", "In2.Cu": "VCC"}


def require(ok, error):
    if not ok:
        raise ValueError(error)


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def companions(src, source_hash):
    """Keep each project self-contained, with its pre-fill route report unchanged."""
    names = [src.stem + ".SchDoc", "project.json", "requirements.json", "plan.json", "routes.json"]
    files = {name: src.parent / name for name in names if (src.parent / name).is_file()}
    if "project.json" in files:
        project = json.loads(files["project.json"].read_bytes())
        docs = {d["file"] for d in project["documents"]}
        require(src.name in docs and docs <= set(files) | {src.name}, "broken project links")
    if "routes.json" in files:
        routes = json.loads(files["routes.json"].read_bytes())
        require(routes.get("routed_sha256") == source_hash, "routes.json belongs to another board")
    return files


def native(src, requests):
    # Save-as returns a workspace snapshot. Stream it past the parser rather
    # than building a second copy of all filled triangles in memory.
    payload = "".join(json.dumps(dict(method=m, params=params)) + "\n" for m, params in requests)
    with tempfile.TemporaryFile() as log:
        proc = subprocess.run(
            [PCB, "design", "--open", str(src), "--batch", "--fail-fast"],
            input=payload.encode(),
            stdout=log,
            stderr=subprocess.PIPE,
        )
        log.seek(0)
        reports = []
        for method, _ in requests:
            if method == "document.save_as" and proc.returncode == 0:
                break
            line = log.readline()
            if not line:
                raise RuntimeError(f"{method}: {proc.stderr.decode()[-1200:]}")
            result = json.loads(line)
            if "error" in result:
                raise RuntimeError(f"{method}: {str(result['error'])[:900]}")
            reports.append(result["result"])
        if proc.returncode:
            raise RuntimeError(proc.stderr.decode()[-1200:])
    return reports


def zone_hits(triangles, probes):
    """Point tests on the saved integer-nanometre copper triangles."""
    ordered = sorted(probes)
    xs = [p[0] for p in ordered]
    hits = Counter()
    for (ax, ay), (bx, by), (cx, cy) in triangles:
        lo = bisect_left(xs, min(ax, bx, cx))
        hi = bisect_right(xs, max(ax, bx, cx))
        if lo == hi:
            continue
        bottom, top = min(ay, by, cy), max(ay, by, cy)
        for i in range(lo, hi):
            x, y, _ = ordered[i]
            if not bottom <= y <= top or hits[i]:
                continue
            ab = (bx - ax) * (y - ay) - (by - ay) * (x - ax)
            bc = (cx - bx) * (y - by) - (cy - by) * (x - bx)
            ca = (ax - cx) * (y - cy) - (ay - cy) * (x - cx)
            if (ab >= 0 and bc >= 0 and ca >= 0) or (ab <= 0 and bc <= 0 and ca <= 0):
                hits[i] = 1
    return Counter(ordered[i][2] for i in hits)


def plane_check(zone, vias, nets, area):
    layer, net = zone["layer"], zone["net"]
    require(net == PLANES[layer], f"wrong plane on {layer}")
    require(zone["remove_islands"] and zone["thermal"]["vias"] == "solid", "plane policy")
    probes, skipped = [], []
    same, other = set(), set()
    for via in vias:
        ref = via["id"]
        span = via.get("layers") or [LAYERS[0], LAYERS[-1]]
        low, high = sorted(map(LAYERS.index, (span[0], span[-1])))
        if not low <= LAYERS.index(layer) <= high:
            if via["net"] == net:
                skipped.append(ref)
            continue
        # Test the actual annular ring, not the empty centre of the drill.
        r = (via["diameter"] + via["drill"]) // 4
        for dx, dy in ((-r, 0), (r, 0), (0, -r), (0, r)):
            probes.append((via["x"] + dx, via["y"] + dy, ref))
        (same if via["net"] == net else other).add(ref)
    polygons = zone["filled_polygons"]
    hits = zone_hits(polygons, probes)
    missing = sorted(i for i in same if not hits[i])
    partial = sorted(i for i in same if 0 < hits[i] < 4)
    wrong = sorted(other.intersection(hits))
    native_net = nets.get(net, {})
    return dict(
        layer=layer,
        net=net,
        area_mm2=round(zone["area_mm2"], 5),
        coverage=round(zone["area_mm2"] / area, 7),
        triangles=len(polygons),
        removed_islands=zone["removed_islands"],
        same_net_vias=len(same),
        contacted_vias=len(same) - len(missing),
        missing_contact=missing,
        partial_contact=partial,
        span_excludes_plane=sorted(skipped),
        foreign_overlap=wrong,
        component_count=native_net.get("component_count"),
        unconnected_count=native_net.get("unconnected_count"),
        all_vias_contacted=bool(same and polygons and not (missing or wrong or skipped)),
    )


def audit(src, board, out):
    raw = json.loads(src.read_bytes())["data"]
    doc = json.loads(board.read_bytes())
    data = doc["data"]
    unchanged = [o for o in data["objects"] if o["type"] != "zone"]
    require(unchanged == raw["objects"], "native save changed non-plane objects")
    for field in (set(raw) | set(data)) - {"objects"}:
        require(raw.get(field) == data.get(field), f"changed {field}")
    (outline,) = [o for o in unchanged if o["type"] == "outline"]
    points = outline["points"]
    area = abs(sum(x * v - y * u for (x, y), (u, v) in zip(points, points[1:] + points[:1]))) / 2e12
    require(area > 0, "empty outline")
    vias = [o for o in unchanged if o["type"] == "via"]
    zones = [o for o in data["objects"] if o["type"] == "zone"]
    require(len(zones) == 2 and {z["layer"] for z in zones} == set(PLANES), "missing planes")
    # Re-open the saved board in an independent native session.
    conn, drc = native(board, [("board.connectivity", {}), ("board.drc", {})])
    save(out / "connectivity.json", conn)
    save(out / "drc.json", drc)
    require(conn["revision"] == drc["revision"] == doc["revision"], "inspection revision mismatch")
    nets = {n["name"]: n for n in conn["nets"]}
    planes = [plane_check(zone, vias, nets, area) for zone in zones]
    labels = {o["id"]: o.get("name", o["id"]) for o in unchanged}
    power_gaps = [
        dict(
            net=w["net"],
            endpoints=[labels.get(i, i) for i in w["object_ids"]],
            locations_nm=w["locations_nm"],
        )
        for w in conn["airwires"]
        if w["net"] in PLANES.values()
    ]
    counts = Counter(d["severity"] for d in drc["diagnostics"])
    codes = Counter(d["code"] for d in drc["diagnostics"])
    return dict(
        board=src.stem,
        source_sha256=sha(src),
        pcb_sha256=sha(board),
        revision=doc["revision"],
        vias=len(vias),
        tracks=sum(o["type"] == "track" for o in unchanged),
        board_area_mm2=area,
        planes=planes,
        power_vias_ok=all(p["all_vias_contacted"] for p in planes),
        power_nets_joined=all(p["component_count"] == 1 for p in planes),
        power_gaps=power_gaps,
        unconnected_count=conn["unconnected_count"],
        fully_connected=conn["fully_connected"],
        connectivity_complete=conn["complete"],
        drc_valid=drc["valid"],
        errors=counts["error"],
        warnings=counts["warning"],
        codes=dict(sorted(codes.items())),
        scope="Inner planes and native board checks only. No simulation or fabrication release.",
    )


def pour(src, out):
    src, out = Path(src).resolve(), Path(out).resolve()
    require(src.suffix == ".PcbDoc" and src.is_file(), "expected a .PcbDoc")
    require(src.parent != out, "choose an independent output directory")
    out.mkdir(exist_ok=True, parents=True)
    board = out / src.name
    source_hash = sha(src)
    files = companions(src, source_hash)
    for name in [src.name, *files, "pour.json", "drc.json", "connectivity.json", "summary.json"]:
        require(not (out / name).exists(), f"output already exists: {out / name}")
    document = json.loads(src.read_bytes())
    data = document["data"]
    require(tuple(layer["name"] for layer in data["layers"]) == LAYERS, "wrong stack")
    require(not any(o["type"] == "zone" for o in data["objects"]), "input already has copper zones")
    rules = data["rules"]
    (points,) = [o["points"] for o in data["objects"] if o["type"] == "outline"]
    xs, ys = zip(*points)
    # board.pour recomputes all zones. Author the two empty boundaries together
    # on a temporary copy so the first plane is not triangulated twice.
    for layer, net in PLANES.items():
        data["objects"].append(
            dict(
                type="zone",
                id=str(uuid.uuid5(uuid.NAMESPACE_OID, f"{source_hash}:{layer}:{net}")),
                layer=layer,
                net=net,
                points=points,
                x=(min(xs) + max(xs)) // 2,
                y=(min(ys) + max(ys)) // 2,
                clearance=max(150000, rules["clearance"]),
                min_thickness=max(250000, rules["min_track_width"]),
            )
        )
    document["revision"] += 1
    with tempfile.TemporaryDirectory(prefix="ttl32-planes-") as tmp:
        seed = Path(tmp) / src.name
        seed.write_text(json.dumps(document, ensure_ascii=False, separators=(",", ":")))
        del document, data
        opts = dict(remove_islands=True, thermal=dict(pads="solid", vias="solid"))
        (report,) = native(
            seed, [("board.pour", opts), ("document.save_as", dict(path=str(board)))]
        )
    require(report["committed"] and report["refilled"], "native refill failed")
    reports = [
        dict(
            z,
            revision=report["revision"],
            document_id=report["document_id"],
            committed=True,
            refilled=True,
        )
        for z in report["zones"]
    ]
    save(out / "pour.json", reports)
    summary = audit(src, board, out)
    require(source_hash == summary["source_sha256"], "source file changed during pour")
    for name, path in files.items():
        shutil.copy2(path, out / name)
    summary["companions"] = {name: sha(out / name) for name in files}
    save(out / "summary.json", summary)
    return summary


def summarize(folder):
    """Collect native checks for the stack. Missing and changed boards stay visible."""
    results, pending = {}, []
    codes = Counter()
    layout = folder.parent / "layout.json"
    if not layout.is_file():
        raise ValueError("Expected layout.json next to output directory")
    for number in range(1, 1 + len(json.loads(layout.read_bytes())["boards"])):
        board = f"B{number:02d}"
        root = folder / board
        path = root / "summary.json"
        if not path.is_file():
            pending.append(board)
            continue
        result = json.loads(path.read_bytes())
        require(result["board"] == board, f"misplaced summary: {board}")
        require(result["pcb_sha256"] == sha(root / f"{board}.PcbDoc"), f"changed board: {board}")
        for name, digest in result["companions"].items():
            require(digest == sha(root / name), f"changed companion: {board}/{name}")
        codes.update(result["codes"])
        results[board] = result
    planes = [p for r in results.values() for p in r["planes"]]
    totals = {
        key: sum(r[key] for r in results.values())
        for key in ("tracks", "vias", "unconnected_count", "errors", "warnings")
    }
    return dict(
        scope="Saved layouts and native checks only. No simulation or fabrication release.",
        inspected=len(results),
        pending=pending,
        totals=totals,
        codes=dict(sorted(codes.items())),
        same_net_vias=sum(p["same_net_vias"] for p in planes),
        contacted_vias=sum(p["contacted_vias"] for p in planes),
        partial_contacts=sum(len(p["partial_contact"]) for p in planes),
        foreign_overlaps=sum(len(p["foreign_overlap"]) for p in planes),
        power_gaps=sum(len(r["power_gaps"]) for r in results.values()),
        power_nets_joined=[b for b, r in results.items() if r["power_nets_joined"]],
        fully_connected=[b for b, r in results.items() if r["fully_connected"]],
        drc_valid=[b for b, r in results.items() if r["drc_valid"]],
        boards=results,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path, help="destination directory for this board only")
    parser.add_argument(
        "--summarize", action="store_true", help="read a directory of board results"
    )
    args = parser.parse_args()
    if args.summarize:
        if args.out or not args.source.is_dir():
            parser.error("--summarize takes the root of the output folders and prints JSON")
        report = summarize(args.source)
    else:
        folder = args.out or args.source.resolve().parents[2] / "poured" / args.source.stem
        report = pour(args.source, folder)
    print(json.dumps(report, ensure_ascii=False, indent=2))
