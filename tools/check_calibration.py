"""Recover three components from fixed independent ngspice reference simulations."""
import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import subprocess
import tempfile

from check_preview import record, require
from compare_ngspice import interpolate, reference

ROOT = Path(__file__).resolve().parents[1]
# Run only the fixed circuits below in the external engine. The solver under
# test sees the nominal values in the checked-in JSON requests.
CASES = {
    "dc-divider": ("dc", 12e3, "V1 in 0 0\nR1 in out 10k\nR2 out 0 12k\n.dc V1 0 5.02 .01"),
    "ac-inductor": ("ac", 2e-3, "Vin in 0 AC 1\nL1 in out 2m\nR1 out 0 10\n.ac lin 4001 100 4100"),
    "rc-step": ("tran", 1.2e-6, "Vin in 0 PWL(0 0 100u 3.3)\nR1 in out 1k\nC1 out 0 1.2u\n.tran 1u 6m 0 1u"),
}


def check(binary, spice, name):
    mode, expected, body = CASES[name]
    data = record((ROOT/"examples/calibration"/(name+".json")).read_bytes())
    metadata = dict(target=expected)
    for role in ("fit", "validation"):
        # Recalculate the second trace on a denser independent grid.
        netlist = body if role == "fit" else body.replace("5.02 .01", "5.02 .005").replace(
            "lin 4001", "lin 8001").replace("1u 6m 0 1u", "500n 6m 0 500n")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            deck = work/"cal.cir"
            deck.write_text("fixed reference\n"+netlist+"\n.end\n", encoding="utf-8")
            reference(str(spice), deck, "out", (mode,), work)
            metadata[role+"_deck_sha256"] = sha256((work/"reference.cir").read_bytes()).hexdigest()
            raw = (work/(mode+".txt")).read_bytes()
        vectors = [list(map(float, line.split())) for line in raw.splitlines()]
        xs = [r[0] for r in vectors]
        ys = [math.hypot(r[1], r[2]) if mode == "ac" else r[1] for r in vectors]
        require(all(x < y for x, y in zip(xs, xs[1:])), "invalid reference grid")
        metadata[role+"_samples"] = len(xs)
        data[role]["source"] = dict(id="ngspice-"+role, kind="synthetic", artifact_sha256=sha256(raw).hexdigest())
        for p in data[role]["points"]:
            x = p["at"]
            require(xs[0] <= x <= xs[-1], f"{name} {role} {x} outside {xs[0]}..{xs[-1]}")
            p["value"] = interpolate(xs, ys, x)
    request = json.dumps(data, allow_nan=False).encode()
    metadata["input_sha256"] = sha256(request).hexdigest()
    for mode in ("dense", "sparse"):
        proc = subprocess.run([binary, "calibrate", "--matrix", mode, "-"], input=request,
                              capture_output=True, timeout=90)
        require(proc.returncode == 0 and not proc.stderr, "calibration failed "+name+" "+mode)
        report = record(proc.stdout)
        val = report["validation"]
        estimate = report["parameter"]["fitted"]
        require(report["format"] == "circuitcraft.calibration/1" and report["status"] == "pass"
                and report["input_sha256"] == metadata["input_sha256"] and report["matrix"]["backend"] == mode
                and report["hardware_verified"] is False and report["source_kind"] == "synthetic"
                and report["identifiable"] is True and report["validation_degraded"] is False
                and all(report[r]["source"] == data[r]["source"] for r in ("fit", "validation"))
                and val["calibrated"]["passed"] == len(data["validation"]["points"])
                and val["calibrated"]["rmse"] < val["baseline"]["rmse"] and math.isclose(
                    estimate, expected, rel_tol=1e-5), "incorrect reference fit "+name+" "+mode)
        metadata[mode] = dict(estimate=estimate, relative_error=abs(estimate/expected-1),
                              validation_rmse=val["calibrated"]["rmse"])
    return metadata


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", type=Path, required=True)
    parser.add_argument("--ngspice", type=Path, required=True)
    args = parser.parse_args()
    solver, spice = args.bin.resolve(), args.ngspice.resolve()
    cases = {name: check(solver, spice, name) for name in CASES}
    print(json.dumps(dict(status="pass", cases=cases, binary_sha256=sha256(solver.read_bytes()).hexdigest(),
                          ngspice_sha256=sha256(spice.read_bytes()).hexdigest(),
                          hardware_verified=False), allow_nan=False, indent=2))
