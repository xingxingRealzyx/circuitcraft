"""Produce four-layer TTL32 cards. Publish only complete, re-opened native projects."""

import argparse
import json
import shutil
import subprocess
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor, as_completed
from pathlib import Path

if __package__:
    from . import check_escape, multilayer, pcbcraft, plane_run, pour, route
else:
    import check_escape, multilayer, pcbcraft, plane_run, pour, route

ROOT = Path(__file__).resolve().parents[1] / "results/idc4"
DEFAULTS = [
    (32, 110, 42000),
    (73, 145, 123000),
    (106, 160, 16500),
    (151, 185, 68000),
    (50, 230, 106000),
]


def check_source(source):
    plan, digest = pcbcraft.frozen_plan(source.parent, require_four_layers=True)
    doc = json.loads(source.read_bytes())
    b = doc["data"]
    pour.require(
        [l["name"] for l in b["layers"]] == ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"],
        "not a four-layer input",
    )
    rules = b["rules"]
    pour.require(
        rules == plan["routing_rules"]
        and rules["clearance"] == 150000
        and rules["preferred_track_width"] == 175000
        and b["board_thickness_nm"] == 1600000,
        "unexpected rules",
    )
    (outline,) = [o for o in b["objects"] if o["type"] == "outline"]
    pour.require(
        set(map(tuple, outline["points"]))
        == {(x, y) for x in (0, 100_000_000) for y in (0, 100_000_000)},
        "expected a 100 mm square",
    )
    return doc, digest


def copper(root, bid, router, options):
    folder = root / "connected" / bid
    source = folder / (bid + ".PcbDoc")
    work = root / "routed"
    work.mkdir(exist_ok=True)
    dest = work / bid
    doc, plan = check_source(source)
    companions = (bid + ".SchDoc", "project.json", "requirements.json", "plan.json")
    if dest.exists():
        log = json.loads((dest / "routes.json").read_bytes())
        pour.require(
            log["plan_sha256"] == plan
            and all(pour.sha(folder / f) == pour.sha(dest / f) for f in companions)
            and log["source_sha256"] == pour.sha(source)
            and log["routed_sha256"] == pour.sha(dest / source.name),
            "changed routing inputs or output",
        )
        return dest / source.name
    raw = route.prepare(doc["data"])
    failed = []
    with tempfile.TemporaryDirectory(prefix=bid + "-", dir=work) as tmp:
        stage = Path(tmp) / bid
        stage.mkdir()
        pcb = stage / source.name
        for seed, rounds, origin in options:
            attempt = [seed, rounds, origin]
            r = subprocess.run(
                [str(router), *map(str, attempt)], text=True, input=raw, capture_output=True
            )
            result = dict(settings=attempt, status=r.returncode, report=r.stderr.splitlines()[-2:])
            if r.returncode:
                failed.append(result)
                print(
                    bid,
                    "retry",
                    attempt,
                    (result["report"] or [f"exit {r.returncode}"])[-1][:180],
                    flush=True,
                )
                continue
            tracks, misses = multilayer.parse(r.stdout, bid, doc["data"])
            pour.require(
                not misses and all(o.get("via_type", "through") == "through" for o in tracks),
                "invalid output",
            )
            output = {
                **doc,
                "revision": doc["revision"] + 1,
                "data": {**doc["data"], "objects": doc["data"]["objects"] + tracks},
            }
            multilayer.save(pcb, output, compact=True)
            geo = check_escape.inspect(pcb)
            if geo["issues"]:
                failed.append(dict(result, issues=geo["issues"], examples=geo["examples"][:2]))
                print(bid, "geometry retry", geo["issues"], flush=True)
                continue
            (drc,) = pour.native(pcb, [("board.drc", {})])
            issues = [
                d
                for d in drc["diagnostics"]
                if d["code"] != "UNROUTED" or d.get("net") not in ("VCC", "GND")
            ]
            if issues:
                failed.append(dict(result, issues=issues[:6]))
                print(bid, "native retry", Counter(d["code"] for d in issues), flush=True)
                continue
            for name in companions:
                shutil.copy2(folder / name, stage / name)
            pour.save(
                stage / "routes.json",
                dict(
                    board=bid,
                    layer_count=4,
                    plan_sha256=plan,
                    source_sha256=pour.sha(source),
                    routed_sha256=geo["pcb_sha256"],
                    objects=Counter(o["type"] for o in output["data"]["objects"]),
                    via_types={"through": geo["counts"]["via"]},
                    failed_searches=[],
                    rejected_attempts=failed,
                    selected=result,
                    router_sha256=pour.sha(router),
                ),
            )
            stage.rename(dest)
            print(bid, "signal pass", attempt, geo["counts"]["via"], flush=True)
            return dest / source.name
    raise ValueError(f"{bid} no solution in these attempts: {failed[-1]}")


def fill(root, path):
    bid = path.stem
    target = root / "final" / bid
    target.parent.mkdir(exist_ok=True)
    if target.exists():
        summary = json.loads((target / "summary.json").read_bytes())
        pour.require(
            summary["source_sha256"] == pour.sha(path)
            and summary["pcb_sha256"] == pour.sha(target / path.name)
            and all(
                pour.sha(target / name) == digest == pour.sha(path.parent / name)
                for name, digest in summary["companions"].items()
            ),
            "modified project",
        )
        pour.require(
            {p["layer"] for p in summary["planes"]} == set(summary["layers"]),
            "incomplete plane set",
        )
        pour.require(summary["layout_checks_ok"] and not summary["codes"], "failed previous audit")
        return
    with tempfile.TemporaryDirectory(prefix="fill-" + bid, dir=target.parent) as tmp:
        work = Path(tmp) / bid
        report = plane_run.run(path, work, outer=True)
        pour.require(
            report["layout_checks_ok"] and not report["codes"],
            f"{bid} native checks failed: {report['codes']}",
        )
        geo = check_escape.inspect(work / path.name, True)
        pour.require(
            not geo["issues"] and geo["pcb_sha256"] == report["pcb_sha256"],
            f"{bid} copper checks failed: {geo['examples'][:2]}",
        )
        pour.save(work / "geometry.json", geo)
        work.rename(target)
        print(bid, "FINAL", report["tracks"], report["vias"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--router", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--pours", type=int, default=2)
    parser.add_argument("--options", type=json.loads, default=DEFAULTS)
    parser.add_argument("--wait", type=int, default=0)
    parser.add_argument("ids", nargs="*")
    args = parser.parse_args()
    if min(args.jobs, args.pours) < 1 or not args.options:
        parser.error("Specify one or more workers and at least one route attempt")
    root = args.root.resolve()
    all_ids = [b["id"] for b in json.loads((root / "layout.json").read_bytes())["boards"]]
    ids = args.ids or all_ids
    pour.require(len(ids) == len(set(ids)) and set(ids) <= set(all_ids), "invalid board names")
    start = time.monotonic()
    fails = []
    with ThreadPoolExecutor(args.jobs) as a, ProcessPoolExecutor(args.pours) as b:
        work = {}
        for bid in ids:
            src = root / "connected" / bid / "project.json"
            while not src.exists() and time.monotonic() - start < args.wait:
                time.sleep(1)
            work[a.submit(copper, root, bid, args.router.resolve(), args.options)] = bid
        checks = {}
        for f in as_completed(work):
            try:
                checks[b.submit(fill, root, f.result())] = work[f]
            except Exception as e:
                fails.append(work[f])
                print("ERROR", work[f], str(e)[:710], flush=True)
        for f in as_completed(checks):
            try:
                f.result()
            except Exception as e:
                fails.append(checks[f])
                print("ERROR", checks[f], str(e)[:710], flush=True)
    print("Done", len(ids) - len(fails), "of", len(ids), "failed", fails, flush=True)
    return int(bool(fails))


if __name__ == "__main__":
    raise SystemExit(main())
