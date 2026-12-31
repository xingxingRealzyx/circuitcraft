"""End-to-end checks of the native CLI, using only repository examples."""
import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def execute(binary, command, path, matrix):
    data = (ROOT / "examples" / (path + ".json")).read_bytes()
    result = subprocess.run([binary, command, "--matrix", matrix, "-"], input=data,
                            capture_output=True, timeout=240)
    require(result.returncode == 0, f"{path}: {result.stderr[:1024]!r}")
    report = json.loads(result.stdout)
    require(report["input_sha256"] == sha256(data).hexdigest(), f"{path}: wrong input")
    return report


def verify(binary, matrix):
    rows = {}

    def run(command, path):
        result = execute(binary, command, path, matrix)
        rows[path] = dict(input_sha256=result["input_sha256"])
        return result

    original, improved = [json.loads((ROOT / f"examples/power/{name}.json").read_bytes())
                          for name in ("buck", "buck-ramp")]
    original["netlist"] = original["netlist"].replace("VIN bus 0 5", "VIN bus 0 PWL(0 0 80u 5)")
    require(original == improved, "buck comparison must change only input ramp")
    for name, status, expected in (("buck", "out_of_spec", ["peak_voltage", "peak_current"]),
                                   ("buck-ramp", "within_limits", [])):
        path = "power/" + name
        result = run("periodic", path)
        steady = result["steady_state"]
        require(result["violations"] == expected and result["status"] == status
                and result["cycles_in_tolerance"] >= 3 and steady
                and not result["drift_detected"], f"{path}: startup or settling")
        require(abs(steady["mean_v"] - 2.40236) < .0001
                and abs(steady["ripple_v_pp"] - .013926) < .0001
                and abs(steady["mean_a"] - steady["mean_v"] / 2.5 - .24) < 1e-4,
                f"{path}: ripple or current balance")
        rows[path].update(status=status, violations=expected, peak_v=result["peak_v"],
                          peak_a=result["peak_current_a"], steady=steady)

    path = "power/buck-energy"
    result = run("periodic", path)
    power = result["power"]
    require(result["status"] == "within_limits" and not result["violations"]
            and result["sampling"] == "accepted_gear_steps" and result["diagnostics"]["window_steps"][0] > 0
            and power["status"] == "balanced" and abs(power["efficiency"] - .95985) < .0005
            and abs(power["balance_residual_w"]) < .001 and power["integration_delta_w"] < .001
            and set(power["losses_w"]) == {"Rcu", "Rser", "S1", "S2"}
            and abs(power["total_loss_w"] - .1206) < .001, f"{path}: energy or sampling")
    rows[path].update(status=result["status"], power=power)

    for path, count, passed in (("power/noise", 4, 2), ("power/temperature", 6, 6),
                                ("power/active-study", 8, 6),
                                ("power/active-study-30m", 8, 8)):
        result = run("study", path)["study_result"]
        require(len(result["rows"]) == count and result["summary"]["passed"] == passed, path)
        rows[path].update(runs=count, in_spec=passed, unit=result["unit"], value=result["nominal"])

    for name, expected in (("tones", 5.), ("rectifier", 75.9014)):
        path = "spectrum/" + name
        h = run("spectrum", path)["harmonics"]
        require(h["coherent"] and abs(h["thd_percent"] - expected) < .001, path)
        rows[path]["thd_percent"] = h["thd_percent"]

    for name, gain, status in (("three-pole", 4, "margins_available"), ("low-margin", 16, "review")):
        path = "stability/" + name
        result = run("stability", path)
        pm = 180 - 3 * math.degrees(math.atan(math.sqrt(gain ** (2 / 3) - 1)))
        gm = 20 * math.log10(8 / gain)
        require(result["status"] == status and abs(result["minimum_phase_margin_deg"] - pm) < .01
                and abs(result["minimum_gain_margin_db"] - gm) < .01, path)
        rows[path].update(phase_margin_deg=result["minimum_phase_margin_deg"],
                          gain_margin_db=result["minimum_gain_margin_db"], status=status)

    for path, signal, start, end, n, expected in (
            ("mixed/sigma-delta", "bit", 64, 320, 192, [48, 144]),
            ("mixed/thermostat", "heat", 10, 50, 30, [15, 18])):
        result = run("mixed", path)
        bits = result["digital"][signal]
        counts = [sum(bits[k:k+n]) for k in (start, end)]
        require(counts == expected and len(result["tick_indices"]) == len(bits), path)
        rows[path].update(high_counts=counts, window_ticks=n)
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin", type=Path, default=ROOT / "target/release/circuitcraft")
    parser.add_argument("--matrix", choices=["auto", "dense", "sparse"], default="auto")
    args = parser.parse_args()
    checks = verify(args.bin.resolve(strict=True), args.matrix)
    print(json.dumps(dict(status="pass", matrix=args.matrix, checks=checks), indent=2))
