"""Cross-check and time CircuitCraft CLI processes. Python 3.9+, no downloads."""

import argparse
import hashlib
import json
import math
import os
import platform
import re
import shutil
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

import compare_ngspice

ROOT = Path(__file__).resolve().parents[1]
V_TOL = 1e-8
A_TOL = 1e-9


def require(ok, message):
    if not ok:
        raise ValueError(message)


def divider(size, sweep=False):
    """One ground, size-2 node voltages and one voltage source current."""
    m = size - 2
    lines = ["Uniform divider", "V1 x1 0 1.2"]
    lines += [f"R{i} x{i} x{i+1} 1k" for i in range(1, m)]
    # The sweep varies only the RHS. Its nine solutions must still change.
    lines += [f"R{m} x{m} 0 1k", ".dc V1 -1 1 0.25" if sweep else ".op", ".end"]

    def oracle(run):
        v, a = run["voltages_v"], run["currents_a"]
        require(len(v) == m and len(a) == m + 1, "incomplete divider traces")
        drive = [i / 4 for i in range(-4, 5)] if sweep else [1.2]
        require(run.get("values", [1.2]) == drive, "incorrect divider axis")
        ev = ea = 0.0
        for k, volts in enumerate(drive):
            current = volts / (m * 1000)
            ea = max(ea, abs(a["V1"][k] + current))
            for i in range(1, m + 1):
                ev = max(ev, abs(v[f"x{i}"][k] - volts * (m + 1 - i) / m))
                ea = max(ea, abs(a[f"R{i}"][k] - current))
        return ev, ea

    return "\n".join(lines) + "\n", oracle, f"x{m//2}"


def grid(n):
    """Two supply pads on opposite corners. Unequal copper and distributed loads."""
    m = n * n
    lines = ["Power mesh", "V1 x0 0 1.2", f"V2 x{m-1} 0 1.2"]
    edges = []
    for k in range(m):
        lines.append(f"I{k} x{k} 0 {1 + k % 3}m")
        for j in (k + 1, k + n):
            if j >= m or (j == k + 1 and j % n == 0):
                continue
            milliohm = 10 + (k * 17 + j * 3) % 51
            lines.append(f"R{len(edges)} x{k} x{j} {milliohm}m")
            edges.append((k, j, milliohm * 1e-3))
    lines += [".op", ".end"]

    def oracle(run):
        v = [run["voltages_v"][f"x{k}"][0] for k in range(m)]
        a = run["currents_a"]
        require(
            len(a) == len(edges) + m + 2 and 0 < min(v) <= max(v) <= 1.2 + V_TOL,
            "grid traces outside physical bounds",
        )
        kcl = [(k % 3 + 1) * 0.001 for k in range(m)]
        ea = max(abs(load - a[f"I{k}"][0]) for k, load in enumerate(kcl))
        kcl[0] += a["V1"][0]
        kcl[-1] += a["V2"][0]
        for i, (u, w, ohm) in enumerate(edges):
            current = (v[u] - v[w]) / ohm
            kcl[u] += current
            kcl[w] -= current
            ea = max(ea, abs(current - a[f"R{i}"][0]))
        return max(abs(v[0] - 1.2), abs(v[-1] - 1.2)), max(ea, max(map(abs, kcl)))

    return "\n".join(lines) + "\n", oracle, f"x{m//2+n//2}"


def ladder(n):
    """Open-ended uniform RC line with shunt capacitance after each resistor."""
    lines = ["Distributed RC", "V1 x0 0 DC 1 AC 1"]
    for i in range(1, n + 1):
        lines += [f"R{i} x{i-1} x{i} 10", f"C{i} x{i} 0 100p"]
    lines += [".ac dec 2 100 100k", ".end"]

    def oracle(run):
        v, a = run["voltages_v"], run["currents_a"]
        require(
            len(v) == n + 1 and len(a) == 2 * n + 1 and len(run["frequency_hz"]) == 7,
            "incomplete AC traces",
        )
        ev = ea = 0.0
        for k, hz in enumerate(run["frequency_hz"]):
            require(math.isclose(hz, 100 * 10 ** (k / 2)), "incorrect AC axis")
            # Start with 1 V at the open end, propagate to the source, then
            # normalize to the specified drive. No matrix factorization.
            y = 2j * math.pi * hz * 100e-12
            ref = [1.0] * (n + 1)
            current = 0j
            for i in range(n, 0, -1):
                current += y * ref[i]
                ref[i - 1] = ref[i] + 10 * current
            ref = [x / ref[0] for x in ref]
            ea = max(ea, abs(complex(*a["V1"][k]) + (1 - ref[1]) / 10))
            for i, value in enumerate(ref):
                ev = max(ev, abs(complex(*v[f"x{i}"][k]) - value))
                if i:
                    ea = max(
                        ea,
                        abs(complex(*a[f"C{i}"][k]) - y * value),
                        abs(complex(*a[f"R{i}"][k]) - (ref[i - 1] - value) / 10),
                    )
        return ev, ea

    return "\n".join(lines) + "\n", oracle, f"x{n}"


def branches(n):
    """Independent RC loads with 1–510 ms time constants across a shared drive."""
    lines = ["RC bus", "V1 bus 0 DC 0 PWL(0 0 10u 3.3)"]
    for i in range(n):
        lines += [f"R{i} bus x{i} {i+1}k", f"C{i} x{i} 0 1u"]
    lines += [".tran 5u 50u", ".end"]

    def oracle(run):
        v, a = run["voltages_v"], run["currents_a"]
        require(
            len(v) == n + 1 and len(a) == 2 * n + 1 and len(run["time_s"]) == 11, "incomplete transient"
        )
        ev = ea = 0.0
        for k, t in enumerate(run["time_s"]):
            u = min(1e-5, t)
            require(math.isclose(v["bus"][k], u * 3.3e5, abs_tol=V_TOL), "incorrect PWL drive")
            total = 0.0
            for i in range(n):
                tau = (i + 1) * 1e-3
                # Integrate a finite ramp and the subsequent hold analytically.
                val = 3.3e5 * (u + tau * math.exp((u - t) / tau) * math.expm1(-u / tau))
                current = (u * 3.3e5 - val) / ((i + 1) * 1000)
                ev = max(ev, abs(v[f"x{i}"][k] - val))
                ea = max(ea, abs(a[f"C{i}"][k] - current), abs(a[f"R{i}"][k] - current))
                total += current
            ea = max(ea, abs(a["V1"][k] + total))
        return ev, ea

    return "\n".join(lines) + "\n", oracle, None


def equivalent(left, right):
    """Match every named trace, including complex currents and internal node voltages."""
    require(len(left) == len(right), "analysis count differs")
    errors = [0.0, 0.0]
    fields = ("voltages_v", "currents_a")
    for a, b in zip(left, right):
        require(
            {k: v for k, v in a.items() if k not in fields}
            == {k: v for k, v in b.items() if k not in fields},
            "axes differ",
        )
        number = (lambda x: complex(*x)) if a["kind"] == "ac" else float
        for i, key in enumerate(fields):
            require(a[key].keys() == b[key].keys(), f"{key} names differ")
            for name, x in a[key].items():
                y = b[key][name]
                require(len(x) == len(y) > 0, f"{name} trace length differs")
                errors[i] = max(errors[i], max(abs(number(m) - number(n)) for m, n in zip(x, y)))
    return errors


def measured(exe, path, mode, repeat):
    """Time fresh processes and collect their own peak RSS, never Python's."""
    darwin = platform.system() == "Darwin"
    timer = ["/usr/bin/time"] + (["-l"] if darwin else ["-f", "%M"])
    args = ["--matrix", mode, path.name]
    work = path.parent
    preview = json.loads(compare_ngspice.execute([exe, "check", *args], work))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    require(preview["input_sha256"] == digest, "preflight input mismatch")
    timings = []
    peaks = []
    first = None
    for _ in range(repeat):
        # File-backed output keeps JSON parsing and stdout pipe draining out
        # of the timed interval. Include CLI startup, input, solve and output.
        with (work / "result.json").open("w+b") as out:
            start = time.perf_counter_ns()
            p = subprocess.run(
                [*timer, exe, "solve", *args],
                cwd=work,
                stdout=out,
                stderr=subprocess.PIPE,
                text=True,
                timeout=90,
                env=dict(os.environ, LC_ALL="C"),
            )
            timings.append(time.perf_counter_ns() - start)
            require(p.returncode == 0, f"{path.name} {mode}: {p.stderr[:500]}")
            if darwin:
                peaks.append(int(re.search(r"(\d+)\s+maximum resident set size", p.stderr)[1]))
            else:
                peaks.append(int(p.stderr.strip().splitlines()[-1]) * 1024)
            out.seek(0)
            raw = out.read()
        if first is None:
            first = raw
        require(first == raw, f"{path.name} {mode}: inconsistent repeated output")
    result = json.loads(first)
    require(
        result["input_sha256"] == digest and result["matrix"] == preview["matrix"],
        "preflight and solve disagree",
    )
    samples = 0
    for run in result["analyses"]:
        lengths = {len(x) for field in ("voltages_v", "currents_a") for x in run[field].values()}
        require(len(lengths) == 1 and 0 not in lengths, "incomplete solver output")
        samples += lengths.pop()
    require(samples == preview["samples"], "preflight and solve sample counts differ")
    row = dict(
        matrix=preview["matrix"],
        median_ms=round(statistics.median(timings) / 1e6, 3),
        max_peak_rss_mib=round(max(peaks) / 2**20, 3),
    )
    return row, result["analyses"]


def delta(errors):
    v, a = errors
    require(v <= V_TOL and a <= A_TOL, f"limits exceeded: {v} V, {a} A")
    return dict(max_abs_v=v, max_abs_a=a)


def benchmark(exe, name, net, size, oracle, probe, repeat, ng):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        path = work / (name + ".cir")
        path.write_text(net, encoding="utf-8")
        data = dict(name=name, input_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        auto, traces = measured(exe, path, "auto", repeat)
        data["auto"] = auto
        actual = auto["matrix"]["unknowns"]
        require(size is None or actual == size, f"{name} has {actual} unknowns, expected {size}")
        require(
            auto["matrix"]["backend"] == ("dense" if actual <= 256 else "sparse"),
            f"{name} automatic selection failed",
        )
        if actual <= 256:
            sparse, other = measured(exe, path, "sparse", repeat)
            require(
                sparse["matrix"]["backend"] == "sparse" and sparse["matrix"]["unknowns"] == actual,
                "explicit sparse selection failed",
            )
            data["forced_sparse"] = sparse
            data["dense_vs_sparse"] = delta(equivalent(traces, other))
        if oracle:
            (run,) = traces
            data["independent"] = delta(oracle(run))
            if ng and probe:
                compare_ngspice.reference(ng, path, probe, [run["kind"]], work)
                count, error = compare_ngspice.compare(run, probe, work / (run["kind"] + ".txt"))
                require(error <= V_TOL, f"{name} ngspice error {error} V")
                data["ngspice"] = dict(node=probe, samples=count, max_abs_v=error)
        return data


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--circuitcraft", type=Path, default=ROOT / "target/release/circuitcraft")
    p.add_argument("--ngspice", help="optional independent checks on generated large decks")
    p.add_argument("--repeat", type=int, default=3, help="measured CLI processes per configuration")
    args = p.parse_args()
    if (
        args.repeat < 1
        or platform.system() not in ("Darwin", "Linux")
        or not Path("/usr/bin/time").is_file()
    ):
        p.error("requires positive --repeat and /usr/bin/time (macOS or GNU time on Linux)")
    exe = args.circuitcraft.resolve(strict=True)
    ng = shutil.which(args.ngspice) if args.ngspice else None
    if args.ngspice and not ng:
        p.error("ngspice not found")
    fingerprint = hashlib.sha256(exe.read_bytes()).hexdigest()
    report = dict(
        solver=compare_ngspice.execute([exe, "--version"], ROOT).strip(),
        platform=platform.system(),
        machine=platform.machine(),
        repeats=args.repeat,
        limits=dict(volts=V_TOL, amps=A_TOL),
        cases=[],
    )
    if ng:
        ng = Path(ng).resolve()
        report["reference"] = re.search(
            r"ngspice-[0-9.]+", compare_ngspice.execute([ng, "--version"], ROOT)
        )[0]
    for name in ("mos-stage", "bjt-switch", "cmos-charge"):
        deck = (ROOT / "examples" / (name + ".cir")).read_text(encoding="utf-8")
        report["cases"].append(benchmark(exe, name, deck, None, None, None, args.repeat, None))
    for n in (256, 1024, 4096, 8192):
        deck, oracle, probe = divider(n)
        report["cases"].append(
            benchmark(
                exe, f"divider-{n}", deck, n, oracle, probe, args.repeat, ng if n == 8192 else None
            )
        )
    deck, oracle, probe = divider(1024, sweep=True)
    report["cases"].append(benchmark(exe, "sweep-1024", deck, 1024, oracle, probe, args.repeat, ng))
    for n in (126, 510):
        deck, oracle, probe = ladder(n)
        report["cases"].append(
            benchmark(
                exe, f"rc-{n}", deck, 2 * n + 3, oracle, probe, args.repeat, ng if n == 510 else None
            )
        )
    deck, oracle, probe = branches(510)
    report["cases"].append(benchmark(exe, "transient-510", deck, 1023, oracle, probe, args.repeat, None))
    for n in (32, 90):
        deck, oracle, probe = grid(n)
        report["cases"].append(
            benchmark(exe, f"grid-{n}", deck, n * n + 3, oracle, probe, args.repeat, ng)
        )
    require(fingerprint == hashlib.sha256(exe.read_bytes()).hexdigest(), "binary changed during run")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
