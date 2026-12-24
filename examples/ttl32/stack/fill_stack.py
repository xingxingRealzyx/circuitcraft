"""Fill and inspect the copper planes for a routed stack, preserving checked board files."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import argparse
import json
import time
from pour import sha, save, summarize, pour, require


def process(folder, name):
    src = folder / "routed" / name / (name + ".PcbDoc")
    out = folder / "poured" / name
    start = time.perf_counter()
    if (out / "summary.json").exists():
        info = json.loads((out / "summary.json").read_bytes())
        require(info["source_sha256"] == sha(src), f"{name} stale routes")
        require(info["pcb_sha256"] == sha(out / src.name), f"{name} PCB changed")
    else:
        info = pour(src, out)
    print(
        name,
        round(time.perf_counter() - start, 2),
        "s",
        info["codes"],
        "power",
        info["power_nets_joined"],
        flush=True,
    )


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--root", type=Path, default=Path("results/idc"))
    a.add_argument("--jobs", type=int, default=3)
    a.add_argument("ids", nargs="*")
    args = a.parse_args()
    names = [f"B{int(name[1:]):02d}" for name in args.ids] or [
        o["id"] for o in json.loads((args.root / "layout.json").read_bytes())["boards"]
    ]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        list(pool.map(lambda x: process(args.root, x), names))
    save(args.root / "poured/summary.json", summarize(args.root / "poured"))
