"""P3 scale tests and process-level RSS comparison with a P2 solver.

Generate deterministic test decks, never feed user-supplied netlists to
ngspice. Repeated runs on a single machine are useful for detecting resource
regressions. Timings and RSS values are measurements, not pass criteria.
"""
import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
import time

import benchmark_sparse as bench
from benchmark_sparse import require


def mesh(side):
    """Use the same copper as the P2 mesh with 1..3 µA loads on the larger board."""
    source, _, probe = bench.grid(side)
    lines = [line.replace("m", "u") if line.startswith("I") else line
             for line in source.splitlines()]

    def check(run):
        n = side**2
        v = [run["voltages_v"][f"x{k}"][0] for k in range(n)]
        a = run["currents_a"]
        require(len(v) == len(run["voltages_v"]) and len(a) == n+2+2*side*(side-1),
                "mesh trace count")
        require(all(0 < z <= 1.2+bench.V_TOL for z in v), "mesh voltages")
        kcl = [(k % 3 + 1)*1e-6 for k in range(n)]
        error = max(abs(a[f"I{k}"][0]-x) for k, x in enumerate(kcl))
        kcl[0] += a["V1"][0]
        kcl[-1] += a["V2"][0]
        for line in lines:
            if line.startswith("R"):
                name, p, q, resistance = line.split()
                i, j = int(p[1:]), int(q[1:])
                amps = (v[i]-v[j])/(float(resistance[:-1])*1e-3)
                kcl[i] += amps
                kcl[j] -= amps
                error = max(error, abs(amps-a[name][0]))
        return max(abs(1.2-v[0]), abs(1.2-v[-1])), max(error, max(map(abs, kcl)))

    return "\n".join(lines)+"\n", check, probe


def ramp(n):
    """Gear transient with stamped resistor, capacitor and RHS updates."""
    source, _, _ = bench.branches(n)
    deck = source.replace(".tran 5u 50u", ".tran 1u 2u")
    request = dict(netlist=deck, integration="gear", voltages=["bus", "x0", f"x{n-1}"],
                   currents=["V1"], max_internal_step_s=1e-7)

    def check(report):
        require(report["diagnostics"]["symbolic_reuses"] > 0 and
                report["time_s"] == [0., 1e-6, 2e-6], "Gear reuse and sample grid")
        ev, ea = 0., 0.
        for index, t in enumerate(report["time_s"]):
            volts = 3.3e5*t
            ev = max(ev, abs(report["voltages_v"]["bus"][index]-volts))
            amps = []
            for i in range(n):
                tau = (i+1)*1e-3
                u = 3.3e5*(t+tau*math.expm1(-t/tau))
                if i in (0, n-1):
                    ev = max(ev, abs(u-report["voltages_v"][f"x{i}"][index]))
                amps.append((volts-u)/((i+1)*1000))
            ea = max(ea, abs(math.fsum(amps)+report["currents_a"]["V1"][index]))
        return ev, ea

    return json.dumps(request), check, None


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def compare(work, programs, name, command, size, case, repeat):
    """Alternate the two processes after a warm-up. Check all bytes, including axes."""
    deck, oracle, _ = case
    path = work/("input.json" if command == "trace" else "input.cir")
    path.write_text(deck, encoding="utf-8")
    clock = ["/usr/bin/time"] + (["-l"] if platform.system() == "Darwin" else ["-f", "%M"])
    report = dict(name=name, input_sha256=digest(path), unknowns=size)
    output = work/"result.json"
    samples = [[], []]
    for i in range(repeat + 1):
        for j in (i % 2, 1 - i % 2):
            with output.open("wb") as stream:
                start = time.perf_counter_ns()
                measured = subprocess.run([*clock, programs[j], command, path.name], cwd=work,
                                          stdout=stream, stderr=subprocess.PIPE, text=True,
                                          timeout=90, env=dict(os.environ, LC_ALL="C"))
                elapsed = (time.perf_counter_ns()-start)*1e-6
            require(measured.returncode == 0, measured.stderr[:500])
            if platform.system() == "Darwin":
                peak = int(re.search(r"(\d+)\s+maximum resident set size", measured.stderr)[1])
            else:
                peak = int(measured.stderr.strip().splitlines()[-1])*1024
            if "output_sha256" not in report:
                data = json.loads(output.read_bytes())
                header = data["check"] if command == "trace" else data
                require(header["input_sha256"] == report["input_sha256"] and
                        header["matrix"] == dict(unknowns=size, backend="sparse"), "wrong matrix")
                report["output_sha256"] = digest(output)
                report["independent"] = bench.delta(oracle(data if command == "trace" else
                                                            data["analyses"][0]))
            require(report["output_sha256"] == digest(output), "different report "+name)
            if i:
                samples[j].append((round(elapsed, 3), round(peak/2**20, 3)))
    for key, rows in zip(("before", "after"), samples):
        elapsed, peaks = zip(*rows)
        report[key] = dict(median_ms=median(elapsed), max_peak_rss_mib=max(peaks),
                           median_peak_rss_mib=median(peaks), samples_ms_mib=rows)
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--baseline", type=Path, help="local P2 binary for interleaved comparisons")
    p.add_argument("--circuitcraft", type=Path, default=bench.ROOT/"target/release/circuitcraft")
    p.add_argument("--ngspice", help="run an independent AC and DC probe on each large deck")
    p.add_argument("--repeat", type=int, choices=range(1, 32), default=3)
    args = p.parse_args()
    if platform.system() not in ("Darwin", "Linux") or not Path("/usr/bin/time").exists():
        p.error("requires /usr/bin/time (macOS or GNU time on Linux)")
    exe = args.circuitcraft.resolve(strict=True)
    ng = shutil.which(args.ngspice) if args.ngspice else None
    if args.ngspice and not ng:
        p.error("ngspice not found")
    report = dict(binary_sha256=digest(exe), repeat=args.repeat, platform=platform.system(),
                  machine=platform.machine(), thresholds=dict(volts=bench.V_TOL, amps=bench.A_TOL))
    if ng:
        ng = Path(ng).resolve()
        report["reference"] = re.search(r"ngspice-[0-9.]+",
                                        bench.compare_ngspice.execute([ng, "--version"], bench.ROOT))[0]
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        if args.baseline:
            programs = (args.baseline.resolve(strict=True), exe)
            report["baseline_sha256"] = digest(programs[0])
            report["comparison"] = [
                compare(work, programs, name, command, n, case, args.repeat)
                for name, command, n, case in [
                    ("divider-8192", "solve", 8192, bench.divider(8192)),
                    ("mesh-90", "solve", 8103, bench.grid(90)),
                    ("ladder-4000", "solve", 8003, bench.ladder(4000)),
                    ("gear-4094", "trace", 8191, ramp(4094))]]
            require(digest(programs[0]) == report["baseline_sha256"], "baseline changed")
        report["large"] = []
        for label, size, make, n in [("divider", 32768, bench.divider, 32768),
                                     ("mesh", 31332, mesh, 177),
                                     ("ladder", 32767, bench.ladder, 16382)]:
            deck, oracle, probe = make(n)
            row = bench.benchmark(exe, f"{label}-{n}", deck, size, oracle, probe, args.repeat, ng)
            report["large"].append(row)
        source, oracle, _ = ramp(16382)
        (work/"gear.json").write_text(source, encoding="utf-8")
        gear = json.loads(bench.compare_ngspice.execute([exe, "trace", "gear.json"], work))
        require(gear["check"]["matrix"] == dict(unknowns=32767, backend="sparse")
                and gear["check"]["input_sha256"] == digest(work/"gear.json"), "wrong Gear input")
        report["gear"] = dict(unknowns=32767, input_sha256=gear["check"]["input_sha256"],
                              diagnostics=gear["diagnostics"], independent=bench.delta(oracle(gear)))
        (work/"over.cir").write_text(bench.divider(32769)[0], encoding="utf-8")
        for cmd in ("check", "solve"):
            proc = subprocess.run([exe, cmd, "over.cir"], cwd=work, capture_output=True, timeout=90)
            require(proc.returncode != 0 and not proc.stdout and
                    "32769 unknowns including ground; maximum is 32768" in json.loads(proc.stderr)["error"],
                    "over-limit response")
        report["rejected_unknowns"] = 32769
    require(digest(exe) == report["binary_sha256"], "solver changed")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
