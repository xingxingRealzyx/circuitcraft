"""Route actual native pad geometry. Keep the input design intact for comparison."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import uuid

BASE = Path(__file__).resolve().parents[1] / "results/idc"


def layers(p):
    if p.get("mount") in ("thru_hole", "np_thru_hole", "through_hole") or p.get("drill", 0):
        return 2
    return int(p["layer"] in ("Bottom Layer", "B.Cu"))


def prepare(board):
    names = {n["name"]: i + 1 for i, n in enumerate(board["nets"])}
    lines = []
    for p in board["objects"]:
        net = p.get("net") or "-"
        typ = p["type"]
        if typ == "pad":
            w, h = p["w"], p["h"]
            if p.get("rotation", 0) % 180:
                w, h = h, w
            if p.get("mount") == "np_thru_hole":
                # Enclose all sectors of the mechanical keepout.
                w = h = 7060000
            row = [
                "pad",
                (names.get(net, -1) if net != "-" else -1),
                net,
                p["name"],
                p["x"],
                p["y"],
                layers(p),
                w,
                h,
            ]
        elif typ == "track":
            assert p["width"] == 175000
            row = ["line", names[net], net, "-", p["x"], p["y"], layers(p), p["x2"], p["y2"]]
        elif typ == "via":
            raise ValueError("use original board")
        else:
            continue
        assert all(" " not in str(a) for a in row)
        lines.append(" ".join(map(str, row)))
    return "\n".join(lines) + "\n"


def process(args, bid):
    origin = args.src / bid
    dest = args.dest / bid
    src = origin / (bid + ".PcbDoc")
    if not src.is_file():
        raise ValueError(f"Missing source board {src}")
    if dest.resolve() == origin.resolve() or (dest / src.name).exists():
        raise FileExistsError(f"Choose an empty destination for {src.name}")
    dest.mkdir(parents=True, exist_ok=True)
    raw = src.read_bytes()
    project = json.loads(raw)
    board = project["data"]
    log = subprocess.check_output([args.router], input=prepare(board), text=True)
    fail = []
    routed = []

    def identify(i):
        return str(uuid.uuid5(uuid.NAMESPACE_OID, "ttl32-copper:" + bid + ":" + str(i)))

    for line in log.splitlines():
        cmd, net, *tokens = line.split()
        if cmd == "F":
            fail.append([net, *tokens])
            continue
        obj = dict(net=net, id=identify(len(routed)))
        if cmd == "T":
            z, x, y, u, v, width = map(int, tokens)
            obj.update(
                type="track",
                layer=["Top Layer", "Bottom Layer"][z],
                x=x,
                y=y,
                x2=u,
                y2=v,
                width=width,
            )
        else:
            assert cmd == "V"
            x, y = map(int, tokens)
            obj.update(
                type="via",
                x=x,
                y=y,
                diameter=450000,
                drill=200000,
                layer="Top Layer",
                layers=["F.Cu", "B.Cu"],
            )
        routed.append(obj)
    board["objects"].extend(routed)
    project["revision"] += 1
    for name in (bid + ".SchDoc", "project.json", "requirements.json", "plan.json"):
        if (origin / name).exists():
            shutil.copy2(origin / name, dest / name)
    target = dest / src.name
    target.write_text(json.dumps(project, ensure_ascii=False, separators=(",", ":")) + "\n")
    counts = Counter(o["type"] for o in board["objects"])
    report = dict(
        board=bid,
        source_sha256=hashlib.sha256(raw).hexdigest(),
        routed_sha256=hashlib.sha256(target.read_bytes()).hexdigest(),
        objects=counts,
        failed_searches=fail,
    )
    (dest / "routes.json").write_text(json.dumps(report, indent=2) + "\n")
    print(bid, dict(counts), len(fail), "unresolved pairs", flush=True)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", type=Path, default=BASE / "connected")
    parser.add_argument("--dest", type=Path, default=BASE / "routed")
    parser.add_argument("--router", type=Path, default=BASE / "copper")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("ids", nargs="*")
    args = parser.parse_args()
    ids = args.ids or [
        c["id"] for c in json.loads((args.src.parent / "layout.json").read_bytes())["boards"]
    ]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        results = list(pool.map(lambda bid: process(args, bid), ids))
    print(
        "Total",
        sum(x["objects"]["track"] for x in results),
        "tracks,",
        sum(x["objects"]["via"] for x in results),
        "vias",
    )
