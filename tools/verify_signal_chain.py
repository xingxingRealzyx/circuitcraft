"""Run longer CLI regressions for a sampled front end, corners and trace capture."""
import argparse
import cmath
from hashlib import sha256
import json
import math
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def compare_products(ngspice, imd):
    # This fixed standalone reference is the only netlist run externally.
    reference = """Two-tone cubic reference
V1 lower 0 SIN(0 0.5 900)
V2 in lower SIN(0 0.5 1100)
Eamp out 0 VALUE={V(in)*(1+0.05*V(in)+0.02*V(in)*V(in))}
Rload out 0 10k
.tran 10u 10m 0 100n
.control
set numdgt=15
run
linearize v(out)
wrdata out.dat v(out)
quit
.endc
.end
"""
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work/"ref.cir").write_text(reference, encoding="ascii")
        subprocess.run([ngspice, "-n", "-b", "ref.cir"], cwd=work, check=True,
                       stdout=subprocess.PIPE, timeout=90)
        rows = [tuple(map(float, line.split())) for line in
                (work/"out.dat").read_text(encoding="ascii").splitlines()]
    require(len(rows) == 1001 and all(abs(i*1e-5-t) < 1e-12 for i, (t, _) in enumerate(rows)),
            "reference sampling grid")
    rows.pop()  # drop the repeated end of the period
    checks = []
    for tone in [imd["lower"], imd["upper"]]+[p["tone"] for p in imd["products"]]:
        f = tone["frequency_hz"]
        peak = 2*abs(sum(v*cmath.exp(-2j*math.pi*f*t) for t, v in rows))/len(rows)
        error = abs(peak-tone["peak"])
        require(error < 1e-7, "ngspice magnitude mismatch")
        checks.append(dict(frequency_hz=f, peak_v=tone["peak"], reference_v=peak, error_v=error))
    return checks


def verify(solver, matrix, output=None, ngspice=None):
    summary = dict(matrix=matrix, binary_sha256=sha256(solver.read_bytes()).hexdigest())

    def example(path):
        return json.loads((ROOT/"examples"/(path+".json")).read_text(encoding="utf-8"))

    def solve(name, task, request):
        raw = json.dumps(request, allow_nan=False).encode()
        report = subprocess.run([solver, task, "--matrix", matrix, "-"], input=raw,
                                check=True, stdout=subprocess.PIPE, timeout=300).stdout
        data = json.loads(report)
        header = data["check"] if task == "trace" else data
        require(header["input_sha256"] == sha256(raw).hexdigest(), "input mismatch "+name)
        if output:
            (output/(name+".json")).write_bytes(report)
        return data

    adc = solve("adc", "spectrum", example("analog/adc"))
    q = adc["quality"]
    require(adc["samples"] == 256 and math.isclose(adc["sample_rate_hz"], 64000.)
            and q["coherent"] and q["overrange_samples"] == 0
            and abs(q["fundamental"]["peak"]-1.45) < .001
            and 72 < q["sinad_db"] < 74 and 11.8 < q["enob_bits"] < 12.2
            and 75 < q["in_band"]["sinad_db"] < 77, "12-bit acquisition")
    summary["adc"] = q
    imd = solve("two-tone", "spectrum", example("spectrum/two-tone"))["intermodulation"]
    expected = 20*math.log10((.75*.02*.5**3)/(.5+2.25*.02*.5**3))
    require(imd["coherent"] and len(imd["products"]) == 6
            and abs(imd["worst_close_in_im3_dbc"]-expected) < 1e-7, "third-order products")
    summary["im3_dbc"] = imd["worst_close_in_im3_dbc"]

    if ngspice:
        summary["two_tone_reference"] = compare_products(ngspice.resolve(), imd)

    record = solve("long-trace", "trace", example("analog/long-trace"))
    bound = record["extrema"]["V(out)"]
    require(record["check"]["grid_samples"] == 250001 and len(record["time_s"]) == 151
            and min(record["voltages_v"]["out"]) > 3.25
            and abs(bound["min_time_s"]-.230058) < 1e-12 and 3.178 < bound["min"] < 3.180,
            "missed narrow dip")
    summary["long_trace"] = bound

    for label, rho, expected in [("matched", True, 983), ("independent", False, 522)]:
        req = example("reliability/matched-divider")
        if not rho:
            del req["study"]["correlation"]
        data = solve(label, "study", req)["study_result"]
        count = data["temperature_summary"]["passed_at_all_temperatures"]
        require(len(data["rows"]) == 3072 and count == expected, "changed seeded draw "+label)
        summary[label] = count
    for label, ron, passed in [("hot-switch", 30, 373), ("lower-ron", 27, 375)]:
        req = example("reliability/hot-switch")
        req["netlist"] = req["netlist"].replace("RON=30m", f"RON={ron}m")
        data = solve(label, "study", req)["study_result"]
        minimum = 4.85-ron*.001*1.3*(1+4000e-6*(85-27))*1.1
        require(len(data["rows"]) == 375 and data["summary"]["passed"] == passed
                and abs(data["summary"]["min"]-minimum) < 1e-10, "hot corner "+label)
        summary[label] = dict(min_v=minimum, passed=passed)
    req = example("reliability/enable-delay")
    req["study"].update(kind="monte_carlo", samples=96, seed=77)
    runs = []
    for workers in (1, 4):
        req["study"]["workers"] = workers
        runs.append(solve(f"enable-{workers}", "study", req)["study_result"])
    for workers, result in zip((1, 4), runs):
        require(result.pop("workers") == workers, "wrong worker count")
    require(runs[0] == runs[1] and len(runs[0]["rows"]) == 288, "parallel discrepancy")
    summary["identical_transients"] = len(runs[0]["rows"])
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", type=Path, default=ROOT/"target/release/circuitcraft")
    parser.add_argument("--matrix", choices=("auto", "dense", "sparse"), default="auto")
    parser.add_argument("--ngspice", type=Path, help="optional ngspice 47 binary for independent DFT")
    parser.add_argument("--out", type=Path, help="optional new directory for full CLI reports")
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    print(json.dumps(verify(args.bin.resolve(), args.matrix, args.out, args.ngspice), indent=2, allow_nan=False))
