"""Route TTL32 IDC boards with internal signal layers without changing the inputs.

Example: python3 stack/multilayer.py --router /tmp/ml --layers 24 --jobs 1 B11
The router receives the physical layer count in argv[1] and route.prepare on stdin.
Input pad sides are still 0=top, 1=bottom, 2=through. Output uses physical indices.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if __package__:
    from .route import BASE, prepare
else:
    from route import BASE, prepare

PCB = (
    os.environ.get("PCB")
    or shutil.which("pcb")
    or str(Path(__file__).resolve().parents[4] / "pcbcraft/target/release/pcb")
)


def save(path, data, *, compact=False):
    path.write_text(
        json.dumps(
            data,
            ensure_ascii=False,
            indent=None if compact else 2,
            separators=(",", ":") if compact else None,
        )
        + "\n",
        encoding="utf-8",
    )


def stack(count, thickness):
    if count % 2 or not 6 <= count <= 34:
        raise ValueError("Use an even layer count between 6 and 34")
    names = ["F.Cu", *(f"In{i}.Cu" for i in range(1, count - 1)), "B.Cu"]
    roles = {count // 2 - 1: "ground", count // 2: "power"}
    # Nominal stack for routing only, pending a board house stackup.
    return [
        {
            "name": name,
            "role": roles.get(i, "signal"),
            "copper_nm": 18000 if count > 14 and 0 < i < count - 1 and i not in roles else 35000,
            "er": 4.25,
            "z_nm": round(i * thickness / (count - 1)),
        }
        for i, name in enumerate(names)
    ]


def plan(origin, dest, layers):
    """Preserve the original net requirements, route rules and copper targets."""
    req = json.loads((origin / "requirements.json").read_bytes())
    policy = req["policy"]
    manufacturing = policy["brief"]["items"]["manufacturing"]
    if manufacturing["state"] == "required" and manufacturing.get(
        "layer_count", len(layers)
    ) != len(layers):
        raise ValueError("Layer count conflicts with the required manufacturing profile")
    req["layer_count"] = manufacturing["layer_count"] = len(layers)
    copper = policy["copper_pour"]
    goals = copper["layers"]
    middle = len(layers) // 2
    copper["layers"] = {
        "F.Cu": goals["F.Cu"],
        layers[middle - 1]["name"]: goals["In1.Cu"],
        layers[middle]["name"]: goals["In2.Cu"],
        "B.Cu": goals["B.Cu"],
    }
    req["exempt_layers"] = {
        row["name"]: "Dedicated signal routing. The centre pair carries GND and VCC."
        for row in layers[1:-1]
        if row["role"] == "signal"
    }
    path = dest / "requirements.json"
    save(path, req)
    result = dest / "plan.json"
    subprocess.run(
        [PCB, "project", "plan", "--params", "@" + str(path), "--result", str(result)],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    return json.loads(result.read_bytes())


def expand(board, layers):
    """Replicate only the common standoff keepout geometry on new signal layers."""
    if [r["name"] for r in board["layers"]] != ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]:
        raise ValueError("Expected an original four-layer IDC board")
    objects = board["objects"]
    if any(obj["type"] in ("via", "zone") for obj in objects):
        raise ValueError("Input must precede routing and copper pours")
    old = [obj for obj in objects if obj["type"] == "keepout"]

    def regions(name):
        return sorted(
            json.dumps({k: v for k, v in obj.items() if k not in ("id", "layer")}, sort_keys=True)
            for obj in old
            if obj["layer"] == name
        )

    shared = regions("F.Cu")
    if not shared or any(regions(row["name"]) != shared for row in board["layers"][1:]):
        raise ValueError("Mounting hole keepouts must match on all source layers")
    for layer in layers[3:-1]:
        name = layer["name"]
        for source in old:
            if source["layer"] == "F.Cu":
                key = str(uuid.uuid5(uuid.NAMESPACE_OID, source["id"] + ":" + name))
                objects.append({**source, "id": key, "layer": name})
    board["layers"] = layers


def parse(log, bid, board):
    layers = [r["name"] for r in board["layers"]]
    outer = {0: "Top Layer", len(layers) - 1: "Bottom Layer"}
    nets = {o["net"] for o in board["objects"] if o.get("net")}
    objects, failed = [], []
    for number, line in enumerate(log.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if len(fields) < 2 or fields[1] not in nets:
            raise ValueError(f"{bid} unknown net on line {number}: {line[:160]}")
        kind, net, *coords = fields
        if kind == "F" and len(coords) == 2:
            failed.append([net, *coords])
            continue
        key = str(uuid.uuid5(uuid.NAMESPACE_OID, f"ttl32-breakout:{bid}:{len(layers)}:{number}"))
        obj = {"net": net, "id": key}
        if kind == "T" and len(coords) == 6:
            z, x, y, x2, y2, width = map(int, coords)
            if (
                not 0 <= z < len(layers)
                or board["layers"][z]["role"] != "signal"
                or width != (250000 if net in ("GND", "VCC") else 175000)
                or (x, y) == (x2, y2)
                or (x != x2 and y != y2 and abs(x - x2) != abs(y - y2))
            ):
                raise ValueError(f"{bid} invalid track on line {number}: {line}")
            obj.update(
                type="track", layer=outer.get(z, layers[z]), x=x, y=y, x2=x2, y2=y2, width=width
            )
        elif kind == "V" and len(coords) == 4:
            x, y, a, b = map(int, coords)
            if a == b or min(a, b) < 0 or max(a, b) >= len(layers):
                raise ValueError(f"{bid} invalid via on line {number}: {line}")
            ends = int(a in outer) + int(b in outer)
            obj.update(
                type="via",
                layer=layers[a],
                layers=[layers[a], layers[b]],
                via_type=("buried", "blind", "through")[ends],
                x=x,
                y=y,
                diameter=450000,
                drill=200000,
            )
        else:
            raise ValueError(f"{bid} unexpected router output on line {number}: {line[:160]}")
        objects.append(obj)
    if not (objects or failed):
        raise ValueError(f"{bid} empty router output")
    return objects, failed


def inspect(path, layers, check):
    methods = ["board.stackup"]
    if check:
        methods += ["board.drc", "board.connectivity"]
    payload = "".join(json.dumps({"method": m, "params": {}}) + "\n" for m in methods)
    run = subprocess.run(
        [PCB, "design", "--open", str(path), "--batch", "--fail-fast"],
        text=True,
        input=payload,
        capture_output=True,
        check=False,
    )
    if run.returncode:
        raise ValueError(f"{path.name} native load failed: {run.stderr[-500:]} {run.stdout[-500:]}")
    report = {}
    lines = run.stdout.splitlines()
    if len(lines) != len(methods):
        raise ValueError(f"Missing inspection responses for {path.name}")
    for method, line in zip(methods, lines):
        result = json.loads(line)["result"]
        save(path.parent / (method + ".json"), result)
        if method == "board.stackup":
            if [(r["name"], r["role"]) for r in result["layers"]] != [
                (r["name"], r["role"]) for r in layers
            ]:
                raise ValueError("Native stackup did not round-trip")
        elif method == "board.drc":
            report["drc_codes"] = Counter(i["code"] for i in result["diagnostics"])
        elif method == "board.connectivity":
            report["unconnected_count"] = result["unconnected_count"]
            report["connectivity_complete"] = result["complete"]
    return report


def process(args, bid):
    origin = args.src / bid
    dest = args.dest / bid
    source = origin / (bid + ".PcbDoc")
    if dest.exists():
        raise FileExistsError(f"Choose an unused destination for {bid}: {dest}")
    raw = source.read_bytes()
    project = json.loads(raw)
    board = project["data"]
    layers = stack(args.layers, board["board_thickness_nm"])
    args.dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.dest, prefix="." + bid + "-") as folder:
        stage = Path(folder) / bid
        stage.mkdir()
        frozen = plan(origin, stage, layers)
        expand(board, layers)
        # A failing child can emit partial copper. Never parse it or publish the staged project.
        output = subprocess.check_output(
            [args.router, str(args.layers)], input=prepare(board), text=True
        )
        routed, failed = parse(output, bid, board)
        if failed:
            raise ValueError(f"{bid} unresolved route requests: {failed[:3]}")
        board["objects"].extend(routed)
        project["revision"] += 1
        path = stage / source.name
        save(path, project, compact=True)
        for name in (bid + ".SchDoc", "project.json"):
            shutil.copy2(origin / name, stage / name)
        report = {
            "board": bid,
            "layer_count": args.layers,
            "plan_sha256": frozen["plan_sha256"],
            "plan_coverage": frozen["coverage"],
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "routed_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "objects": Counter(o["type"] for o in board["objects"]),
            "failed_searches": failed,
            "via_types": Counter(o["via_type"] for o in routed if o["type"] == "via"),
            "tracks_by_layer": Counter(
                o["layer"] for o in board["objects"] if o["type"] == "track"
            ),
            "scope": "Unpoured routing trial. No simulation or fabrication release.",
            **inspect(path, layers, args.check),
        }
        save(stage / "routes.json", report)
        stage.rename(dest)
    print(bid, dict(report["objects"]), len(failed), "unresolved router pairs", flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", type=Path, default=BASE / "connected")
    parser.add_argument("--dest", type=Path, default=BASE / "breakout")
    parser.add_argument("--router", type=Path, required=True)
    parser.add_argument("--layers", type=int, default=12)
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument(
        "--check", action="store_true", help="Also save native pre-pour DRC and connectivity"
    )
    parser.add_argument("ids", nargs="*")
    args = parser.parse_args()
    args.src = args.src.resolve()
    args.dest = args.dest.resolve()
    args.router = args.router.resolve()
    ids = args.ids or [
        row["id"] for row in json.loads((args.src.parent / "layout.json").read_bytes())["boards"]
    ]
    if (
        args.jobs < 1
        or len(set(ids)) != len(ids)
        or any(not re.fullmatch("B[0-9]+", bid) for bid in ids)
    ):
        parser.error("Use positive --jobs and unique board IDs such as B11")
    if args.layers % 2 or not 6 <= args.layers <= 34:
        parser.error("--layers must be even and in the range 6 to 34")
    if args.dest == args.src or any((args.dest / bid).exists() for bid in ids):
        parser.error("Use a new destination for the requested boards")
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        reports = list(pool.map(lambda b: process(args, b), ids))
    print(
        "Total",
        len(reports),
        "boards,",
        sum(r["objects"]["track"] for r in reports),
        "tracks,",
        sum(r["objects"]["via"] for r in reports),
        "vias",
    )


if __name__ == "__main__":
    main()
