"""Compare fixed CircuitCraft examples to a local ngspice. Python 3.9+, no downloads."""

import argparse
import hashlib
import json
import math
import re
import shutil
import subprocess
import tempfile
from bisect import bisect_left
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Node and maximum absolute error in volts. AC compares the complex voltage.
CASES = {
    "orion-reset": ("reset", {"tran": 2e-3, "ac": 1e-8}),
    "diode": ("out", {"op": 1e-6, "dc": 1e-6}),
    "diode-recovery": ("out", {"op": 1e-6, "ac": 1e-6, "tran": 1e-5}),
    "mos-stage": ("out", {"op": 1e-6, "dc": 1e-6, "ac": 1e-6, "tran": 1e-4}),
    "mos-overlap": ("out", {"op": 1e-6, "ac": 1e-6, "tran": 1e-4}),
    "mos-junction": ("out", {"op": 1e-6, "ac": 1e-6, "tran": 1e-5}),
    "mos-body-n": ("out", {"op": 1e-6, "dc": 1e-6, "ac": 1e-6, "tran": 1e-5}),
    "mos-body-p": ("out", {"op": 1e-6, "dc": 1e-6, "ac": 1e-6, "tran": 1e-5}),
    "bjt-stage": ("out", {"op": 1e-5, "dc": 1e-5, "ac": 1e-5}),
    "bjt-switch": ("out", {"op": 1e-5, "ac": 1e-4, "tran": 1e-5}),
    "pnp-stage": ("out", {"op": 1e-5, "dc": 1e-5, "ac": 1e-5, "tran": 2e-4}),
    "cmos": ("out", {"op": 1e-5, "dc": 1e-5}),
    "feedback": ("out", {"op": 1e-8, "ac": 1e-8, "tran": 1e-4}),
    "rlc": ("out", {"ac": 1e-8}),
}
# Limit the reference integrator near fast junction transitions. The native
# solver reads the original deck and is sampled on its original output grid.
REFERENCE_MAX_STEP_S = {
    case: 5e-12 for case in ("diode-recovery", "mos-junction", "bjt-switch", "mos-body-n", "mos-body-p")
}
# Compare current into pin 1 against an independent series 0 V probe.
# Error budgets correspond to the drop across the fixtures' 100 ohm resistors.
CURRENTS = {
    case: ("M1", "VSENSE", {"op": 1e-8, "dc": 1e-8, "ac": 1e-8, "tran": 1e-7})
    for case in ("mos-body-n", "mos-body-p")
}


def execute(args, cwd):
    proc = subprocess.run(args, cwd=cwd, text=True, capture_output=True, timeout=60)
    if proc.returncode:
        raise RuntimeError(f"{args[0]} failed\n{proc.stdout}\n{proc.stderr}")
    return proc.stdout


def reference(executable, path, node, kinds, work, sense=None):
    # Only the checked-in examples are inputs. Never run user-supplied control code.
    deck = path.read_text(encoding="utf-8").strip().splitlines()
    if deck.pop().strip().lower() != ".end":
        raise ValueError(f"expected .end in {path}")
    if path.stem in REFERENCE_MAX_STEP_S:
        i, = [i for i, line in enumerate(deck) if line.lower().startswith(".tran ")]
        deck[i] += f" 0 {REFERENCE_MAX_STEP_S[path.stem]}"
    deck += [".options reltol=1e-8 abstol=1e-14 vntol=1e-11", ".control", "set numdgt=17", "run"]
    for kind in kinds:
        deck += [f"setplot {kind}1", f"wrdata {kind}.txt v({node})"]
        if sense:
            deck.append(f"wrdata {kind}-current.txt i({sense})")
    deck += ["quit", ".endc", ".end"]
    (work / "reference.cir").write_text("\n".join(deck) + "\n", encoding="utf-8")
    log = execute([executable, "-n", "-b", "reference.cir"], work)
    suffixes = ("", "-current") if sense else ("",)
    if not all((work / f"{kind}{suffix}.txt").is_file() for kind in kinds for suffix in suffixes):
        raise RuntimeError(f"{path.name}: missing reference data\n{log}")


def interpolate(xs, ys, x):
    """ngspice uses an adaptive time grid. Interpolate onto CircuitCraft times."""
    i = bisect_left(xs, x)
    if i == 0 or i == len(xs):
        return ys[0] if i == 0 else ys[-1]
    return ys[i - 1] + (ys[i] - ys[i - 1]) * (x - xs[i - 1]) / (xs[i] - xs[i - 1])


def compare(analysis, label, data, quantity="voltages_v"):
    kind = analysis["kind"]
    values = next(v for k, v in analysis[quantity].items() if k.lower() == label.lower())
    rows = [list(map(float, row.split())) for row in data.read_text().splitlines()]
    if not rows or not values or any(len(row) != (3 if kind == "ac" else 2) for row in rows):
        raise ValueError(f"{kind}: missing or invalid reference samples")
    ref_axis = [row[0] for row in rows]
    expected = [complex(*row[1:]) for row in rows]
    actual = [complex(*v) if kind == "ac" else complex(v) for v in values]
    if kind == "op":
        if len(actual) != 1 or len(expected) != 1:
            raise ValueError("expected a single operating point")
    else:
        axis = analysis[{"tran": "time_s", "ac": "frequency_hz", "dc": "values"}[kind]]
        for grid in (axis, ref_axis):
            if len(grid) < 2 or not all(map(math.isfinite, grid)) or any(
                a >= b for a, b in zip(grid, grid[1:])
            ):
                raise ValueError(f"{kind}: expected an increasing grid")
        if kind == "tran":
            expected = [interpolate(ref_axis, expected, x) for x in axis]
            checked = [(axis[0], ref_axis[0]), (axis[-1], ref_axis[-1])]
        else:
            checked = zip(axis, ref_axis)
        # Accumulated floating-point DC increments can miss 0 V by a few
        # ulps of the sweep endpoints even with identical sample counts.
        atol = max(1e-15, 8 * math.ulp(max(map(abs, axis)))) if kind == "dc" else 1e-15
        if len(axis) != len(actual) or any(
            not math.isclose(a, b, rel_tol=1e-10, abs_tol=atol) for a, b in checked
        ):
            raise ValueError(f"{kind}: incompatible sample grids")
    errors = [abs(a - b) for a, b in zip(actual, expected)]
    if len(actual) != len(expected) or not all(map(math.isfinite, errors)):
        raise ValueError(f"{kind}: sample counts differ or non-finite sample")
    return len(errors), max(errors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ngspice", default="ngspice")
    parser.add_argument("--matrix", choices=("auto", "dense", "sparse"), default="auto")
    parser.add_argument("--circuitcraft", default=str(ROOT / "target/release/circuitcraft"))
    args = parser.parse_args()
    ng = shutil.which(args.ngspice)
    if not ng:
        parser.error("ngspice not found; supply --ngspice /path/to/ngspice")
    ng = Path(ng).resolve()
    solver = Path(args.circuitcraft).resolve()
    if not solver.is_file():
        parser.error("build CircuitCraft with cargo build --release --locked or use --circuitcraft")
    version = re.search(r"ngspice-[0-9.]+", execute([ng, "--version"], ROOT))
    if not version:
        parser.error("could not identify ngspice version")
    inputs = {}
    matrices = {}
    checks = []
    for name, (node, limits) in CASES.items():
        path = ROOT / "examples" / f"{name}.cir"
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            result = json.loads(execute([solver, "solve", "--matrix", args.matrix, path], work))
            matrix = result["matrix"]
            automatic = "dense" if matrix["unknowns"] <= 256 else "sparse"
            if matrix["backend"] != (automatic if args.matrix == "auto" else args.matrix):
                raise ValueError(f"{path.name}: unexpected solver backend")
            matrices[path.name] = matrix
            inputs[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
            if result["format"] != "circuitcraft.result/1" or result["input_sha256"] != inputs[path.name]:
                raise ValueError("solver report and fixture differ")
            current = CURRENTS.get(name)
            reference(ng, path, node, limits, work, current[1] if current else None)
            for kind, limit in limits.items():
                analysis, = [a for a in result["analyses"] if a["kind"] == kind]
                details = {}
                if kind == "tran" and name in REFERENCE_MAX_STEP_S:
                    details["reference_max_step_s"] = REFERENCE_MAX_STEP_S[name]
                count, error = compare(analysis, node, work / f"{kind}.txt")
                checks.append(dict(example=path.name, kind=kind, node=node, samples=count,
                                   max_abs_error_v=error, limit_v=limit, passed=error <= limit,
                                   **details))
                if current:
                    element, sense, budgets = current
                    count, error = compare(analysis, element, work / f"{kind}-current.txt", "currents_a")
                    checks.append(dict(example=path.name, kind=kind, current=element, probe=sense,
                                       samples=count, max_abs_error_a=error, limit_a=budgets[kind],
                                       passed=error <= budgets[kind], **details))
    report = {
        "solver": execute([solver, "--version"], ROOT).strip(),
        "reference": version.group(0),
        "matrices": matrices,
        "inputs_sha256": inputs,
        "checks": checks,
    }
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0 if all(c["passed"] for c in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
