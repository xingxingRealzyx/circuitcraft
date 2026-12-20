"""Compare noise spectra, integrated noise and per-source RMS with local ngspice 47."""

import argparse
import hashlib
import json
import math
import re
import shutil
import tempfile
from pathlib import Path

from compare_ngspice import ROOT, execute

# The paired names are independent of CircuitCraft's contribution order. The
# suffix is ngspice's physical noise generator, not a whole-device total.
SOURCES = {
    "R": {"thermal": "thermal"},
    "D": {"shot": "id", "flicker": "1overf"},
    "Q": {"collector_shot": "ic", "base_shot": "ib", "flicker": "1overf"},
    "M": {"channel_thermal": "id", "flicker": "1overf"},
}
CASES = {
    "rc-divider": ("out", "0", "VIN", "R1 R2"),
    "bridge": ("a", "b", "VIN", "RS R1 R2 R3 R4"),
    "transimpedance": ("out", "0", "IIN", "RF"),
    "diode": ("out", "0", "VIN", "R1 D1"),
    "bjt": ("out", "0", "VIN", "RB RC RE Q1"),
    "mos": ("out", "0", "VIN", "RL M1"),
    "mos-nlev0": ("out", "0", "VIN", "RL M1"),
    "pmos-nlev1": ("out", "0", "VIN", "RL M1"),
}
REL_LIMIT = 1e-5


def require(ok, message):
    if not ok:
        raise ValueError(message)


def rows(path, columns):
    data = [list(map(float, line.split())) for line in path.read_text().splitlines()]
    require(data and all(len(row) == columns and all(map(math.isfinite, row)) for row in data),
            f"invalid ngspice output in {path.name}")
    return data


def relative(value, expected):
    require(expected > 0 and math.isfinite(expected), "invalid positive reference")
    require(type(value) in (float, int) and math.isfinite(value) and value >= 0, "invalid sample")
    return abs(value / expected - 1)


def series_error(actual, expected):
    require(len(actual) == len(expected) > 0, "different or empty grids")
    return max(relative(a, e) for a, e in zip(actual, expected))


def input_rms(freq, gains, by_source):
    # Integrate per-source input PSD using composite Simpson quadrature in log f.
    # Both ends use their own AC gain. This is an independent numerical check
    # of the solver's analytic power-law integral, including the 1/f limit.
    panels = 128
    weights = [1] + [4 if k % 2 else 2 for k in range(1, panels)] + [1]
    areas = []
    for source in by_source:
        for i in range(1, len(freq)):
            a = (source[i - 1] / gains[i - 1]) ** 2 * freq[i - 1]
            b = (source[i] / gains[i]) ** 2 * freq[i]
            step = math.log(freq[i] / freq[i - 1]) / panels
            slope = math.log(b / a) / panels
            samples = (weight * math.exp(k * slope) for k, weight in enumerate(weights))
            areas.append(a * step * math.fsum(samples) / 3)
    return math.sqrt(math.fsum(areas))


def reference(ng, path, work, port, generators):
    # Only the fixed examples above are run. Add a device summary at every
    # noise point and a separate AC analysis for direct forward gain.
    deck = path.read_text(encoding="utf-8").strip().splitlines()
    require(deck.pop().lower() == ".end", f"missing .end in {path}")
    noise = deck.pop().split()
    require(noise[0] == ".noise" and len(noise) == 7, f"invalid .noise in {path}")
    vectors = [f"{e.lower()}_{suffix}" for e, suffix in generators]
    deck += [
        " ".join(noise + ["1"]), ".ac " + " ".join(noise[3:]),
        ".options reltol=1e-8 abstol=1e-14 vntol=1e-11", ".control", "set numdgt=17",
        "set wr_singlescale", "run", "setplot noise1",
        "wrdata spectrum.txt onoise_spectrum inoise_spectrum " + " ".join("onoise_" + v for v in vectors),
        "setplot noise2",
        "wrdata rms.txt onoise_total inoise_total " + " ".join("onoise_total_" + v for v in vectors),
        "setplot ac1", f"wrdata ac.txt {port}", "quit", ".endc", ".end",
    ]
    (work / "ref.cir").write_text("\n".join(deck) + "\n", encoding="utf-8")
    log = execute([ng, "-n", "-b", "ref.cir"], work)
    require(all((work / name).is_file() for name in ("spectrum.txt", "rms.txt", "ac.txt")),
            f"{path.name}: incomplete reference data\n{log}")
    freq, output, referred, *components = zip(*rows(work / "spectrum.txt", 3 + len(vectors)))
    ((_, out_rms, in_rms, *parts),) = rows(work / "rms.txt", 3 + len(vectors))
    ac = rows(work / "ac.txt", 3)
    gain = [math.hypot(real, imag) for _, real, imag in ac]
    require(len(freq) >= 2 and all(x < y for x, y in zip(freq, freq[1:])), "invalid frequency axis")
    require(series_error([f for f, _, _ in ac], freq) < 1e-10, "AC and noise grids differ")
    require(series_error([math.hypot(*v) for v in zip(*components)], output) < 1e-10,
            "missing ngspice noise source")
    require(series_error([o / g for o, g in zip(output, gain)], referred) < 1e-8,
            "AC gain disagrees with ngspice input spectrum")
    require(relative(math.hypot(*parts), out_rms) < 1e-10, "inconsistent reference RMS")
    integrated = input_rms(freq, gain, components)
    return freq, output, referred, gain, parts, out_rms, in_rms, integrated


def compare(report, ref, keys, terminals, exact_input):
    source = terminals[2]
    a, = report["analyses"]
    require(a["kind"] == "noise" and (a["output"], a["reference"], a["source"]) == terminals
            and a["input_unit"] == ("A" if source.startswith("I") else "V"), "incorrect port or units")
    freq, out, referred, gain, parts, out_rms, in_rms, integrated = ref
    require(series_error(a["frequency_hz"], freq) < 1e-10, "noise grids differ")
    rms = {(c["element"], c["mechanism"]): c["output_rms_v"] for c in a["contributions"]}
    require(len(rms) == len(a["contributions"]) and set(rms) == set(keys), "incorrect contributions")
    per_source = {f"{e}.{kind}": relative(rms[e, kind], expected)
                  for (e, kind), expected in zip(keys, parts)}
    errors = {
        "output_spectrum": series_error(a["output_v_per_sqrt_hz"], out),
        "input_spectrum": series_error(a["input_per_sqrt_hz"], referred),
        "gain": series_error(a["gain"], gain),
        "output_rms": relative(a["output_rms_v"], out_rms),
        "input_rms_quadrature": relative(a["input_rms"], integrated),
    }
    # ngspice 47's input integral normalizes both endpoints of each interval
    # with its upper-end gain. Compare that value only for flat-gain circuits.
    if max(gain) / min(gain) - 1 < 1e-8:
        errors["input_rms_direct"] = relative(a["input_rms"], in_rms)
    if exact_input is not None:
        errors["input_rms_analytic"] = relative(a["input_rms"], exact_input)
        require(errors["input_rms_analytic"] < 1e-11, "inconsistent white input noise")
    worst = max(*errors.values(), *per_source.values())
    return dict(output_rms_v=a["output_rms_v"], input_rms=a["input_rms"], errors=errors,
                source_rms_errors=per_source, worst=worst, passed=worst <= REL_LIMIT)


def run(ng, solver, name, work):
    path = ROOT / "examples" / "noise" / f"{name}.cir"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    out, ref, source, elements = CASES[name]
    keys = {(e, kind): (e, suffix) for e in elements.split()
            for kind, suffix in SOURCES[e[0]].items()}
    # Validate the restricted input syntax before giving a deck to ngspice.
    preview = json.loads(execute([solver, "check", path], work))
    require(preview["input_sha256"] == digest, f"{name}: input changed during preflight")
    port = f"v({out},{ref})" if ref != "0" else f"v({out})"
    result = reference(ng, path, work, port, keys.values())
    require(len(result[0]) == preview["samples"], f"{name}: preflight grid differs")
    data = dict(input_sha256=digest, points=len(result[0]), input_unit="A" if source.startswith("I") else "V",
                ngspice_output_rms_v=result[5], ngspice_input_rms=result[6],
                input_rms_quadrature=result[7])
    # Flat input PSD in these two circuits admits a closed-form check at 27 °C.
    bandwidth = result[0][-1] - result[0][0]
    thermal = 4 * 1.380649e-23 * 300.15 * bandwidth
    if name == "rc-divider":
        data["input_rms_analytic"] = math.sqrt(thermal * 2000 * (1 + 2000 / 1000))
    elif name == "transimpedance":
        data["input_rms_analytic"] = math.sqrt(thermal / 100_000)
    for backend in ("dense", "sparse"):
        report = json.loads(execute([solver, "solve", "--matrix", backend, path], work))
        require(report["format"] == "circuitcraft.result/1" and report["input_sha256"] == digest
                and report["matrix"]["backend"] == backend, f"{name}: unexpected solver report")
        data[backend] = compare(report, result, keys, (out, ref, source), data.get("input_rms_analytic"))
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ngspice", default="ngspice")
    parser.add_argument("--circuitcraft", type=Path, default=ROOT / "target/release/circuitcraft")
    args = parser.parse_args()
    path = shutil.which(args.ngspice)
    if not path:
        parser.error("supply --ngspice /path/to/ngspice")
    solver = args.circuitcraft.resolve(strict=True)
    ng = Path(path).resolve()
    version = re.search(r"ngspice-[0-9.]+", execute([ng, "--version"], ROOT))
    require(version is not None, "cannot identify ngspice")
    fingerprint = hashlib.sha256(solver.read_bytes()).hexdigest()
    report = dict(solver=execute([solver, "--version"], ROOT).strip(), reference=version.group(),
                  relative_limit=REL_LIMIT, cases={})
    for name in CASES:
        with tempfile.TemporaryDirectory() as tmp:
            report["cases"][name] = run(ng, solver, name, Path(tmp))
    require(fingerprint == hashlib.sha256(solver.read_bytes()).hexdigest(), "binary changed during run")
    cases = report["cases"].values()
    report["points_per_backend"] = sum(row["points"] for row in cases)
    report["sources_per_backend"] = sum(len(row["dense"]["source_rms_errors"]) for row in cases)
    report["passed"] = all(row[b]["passed"] for row in cases for b in ("dense", "sparse"))
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
