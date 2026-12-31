"""Interleave sparse CLI builds and require byte-identical output on each run."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
import time

import benchmark_sparse as bench


def current_star():
    leaves = [f"Ra{i} in out{i} 1k\nRb{i} out{i} 0 2k\n" for i in range(8189)]
    return "Fan\nI1 in 0 1m\n" + "".join(leaves) + ".op\n.end\n"


def measure(programs, deck, repeat):
    times = [[], []]
    digest = None
    with TemporaryDirectory() as temp:
        folder = Path(temp)
        path = folder / "case.cir"
        path.write_text(deck, encoding="ascii")
        output = folder / "result.json"
        for index in range(1 + repeat):
            for j in [index % 2, 1 - index % 2]:
                with output.open("wb") as stream:
                    t = time.perf_counter_ns()
                    subprocess.run(
                        [programs[j], "solve", "--matrix", "sparse", path],
                        check=True, cwd=folder, stdout=stream, timeout=90,
                    )
                    elapsed_ms = (time.perf_counter_ns() - t) * 1e-6
                if index:
                    times[j].append(round(elapsed_ms, 3))
                value = sha256(output.read_bytes()).hexdigest()
                if digest is None:
                    digest = value
                    data = json.loads(output.read_bytes())
                    bench.require(data["input_sha256"] == sha256(path.read_bytes()).hexdigest()
                                  and data["matrix"]["backend"] == "sparse", "unexpected solve report")
                bench.require(value == digest, "sparse outputs differ across builds or runs")
        medians = [median(row) for row in times]
        return dict(input_sha256=data["input_sha256"], output_sha256=digest,
                    median_ms=medians, timing_ms=times, speedup=medians[0] / medians[1])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--circuitcraft", type=Path, default=bench.ROOT / "target/release/circuitcraft")
    parser.add_argument("--repeat", type=int, default=9)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("repeat must be positive")
    programs = [p.resolve(strict=True) for p in (args.baseline, args.circuitcraft)]
    fingerprints = [sha256(p.read_bytes()).hexdigest() for p in programs]
    rows = {}
    for name, source in (
        ("mesh-90", bench.grid(90)[0]),
        ("mesh-32", bench.grid(32)[0]),
        ("divider-8192", bench.divider(8192)[0]),
        ("rc-510", bench.ladder(510)[0]),
        ("star-current", current_star()),
    ):
        rows[name] = measure(programs, source, args.repeat)
    bench.require(fingerprints == [sha256(p.read_bytes()).hexdigest() for p in programs],
                  "binary changed during measurement")
    print(json.dumps(dict(binary_sha256=fingerprints, cases=rows), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
