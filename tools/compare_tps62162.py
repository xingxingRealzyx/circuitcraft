"""Audit TPS62162 startup, an optional ngspice reference and a Gear refinement.

Inputs are trusted local reports. No solver is run. All waveforms are measured
again, using the same windows and limits as check_tps62162_startup.py.
Summary-only inputs retain their producer's measurements. Results contain
neither the vendor bytes nor the schematic.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess
import tempfile

import check_tps62162_native as native
import check_tps62162_startup as ref
from check_tps62162_startup import check


WINDOWS = ("nominal", "lighter", "restored")
LIMITS = dict(mean_v=0.01, t90_relative=0.05, transient_v=0.02)
FINE_STEP = 5e-9


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def digest_json(raw):
    def unique(pairs):
        obj = dict(pairs)
        check(len(obj) == len(pairs), "duplicate report field")
        return obj

    def finite(text):
        x = float(text)
        check(math.isfinite(x), "non-finite report value")
        return x

    return json.loads(raw, object_pairs_hook=unique, parse_constant=finite, parse_float=finite)


def validate_summary(m):
    check(m["status"] in ("PASS", "FAIL") and m["samples"] >= 80000
          and set(m["windows"]) == set(WINDOWS)
          and set(m["load_transients"]) == {"release", "reapply"}, "incomplete summary")
    if m["status"] == "PASS":
        check(m["criteria"] == dict(started=True, output_peak=True, load_step_min=True,
                                    load_changed=True, windows=True)
              and .0001 < m["t90_s"] < .00045 and m["peak_v"] <= 3.3 * 1.05,
              "inconsistent startup status")
        for name, times in zip(WINDOWS, [[.00045, .0005], [.00057, .00062], [.00075, .0008]]):
            row = m["windows"][name]
            check(row["window_s"] == times and row["criteria"] == dict(
                regulated=True, switching=True, power_good=True, balance=True)
                and 3.3 * .97 <= row["min_v"] <= row["mean_v"] + 1e-10
                and row["mean_v"] - 1e-10 <= row["max_v"] <= 3.3 * 1.03
                and row["min_pg_v"] > 3. and abs(row["residual_a"]) < .002
                and row["rising_edges"] >= 5
                and (row["mean_load_a"] < .17 if name == "lighter"
                     else row["mean_load_a"] > .28), "inconsistent steady-state status")
        for jump in m["load_transients"].values():
            check(3.3 * .95 <= jump["min_v"] <= jump["max_v"] <= m["peak_v"],
                  "inconsistent load step")
    return m


def compare(measured, reference):
    """Compare matched windows, not pointwise phases of separate PWM traces."""
    means = {k: abs(measured["windows"][k]["mean_v"] - reference["windows"][k]["mean_v"])
             for k in WINDOWS}
    jumps = {k: {x: abs(measured["load_transients"][k][x] - reference["load_transients"][k][x])
                 for x in ("min_v", "max_v")} for k in ("release", "reapply")}
    t, t_ref = measured["t90_s"], reference["t90_s"]
    dt = abs(t - t_ref) / t_ref if t and t_ref else None
    criteria = dict(individual=measured["status"] == reference["status"] == "PASS",
                    means=max(means.values()) <= LIMITS["mean_v"],
                    t90=dt is not None and dt <= LIMITS["t90_relative"],
                    transients=all(max(row.values()) <= LIMITS["transient_v"] for row in jumps.values()))
    return dict(status="PASS" if all(criteria.values()) else "FAIL", criteria=criteria,
                mean_abs_v=means, t90_relative=dt, load_transients_abs_v=jumps,
                peak_abs_v=abs(measured["peak_v"] - reference["peak_v"]),
                peak_inductor_abs_a=abs(measured["peak_inductor_a"] - reference["peak_inductor_a"]))


def external(report, identity):
    check(report["format"] == "circuitcraft.external-startup/1"
          and report["scope"] == "external_reference_only"
          and report["native_circuitcraft"] == "NOT_TESTED" and report["solver"] == "ngspice-47"
          and report["input_sha256"]["vendor"] == ref.VENDOR_SHA
          and report["application_id"] == identity["application"]
          and report["application_revision"] == identity["revision"]
          and report["library_revision"] == identity["library_revision"]
          and report["library_sha256"] == identity["library_sha256"]
          and report["deck_sha256"] == identity["reference_deck_sha256"]
          and report["supply_v"] == 5 and report["ramp_s"] == .0001
          and report["nominal_load_ohm"] == 11 and report["release_a"] == .15
          and report["release_ramp_s"] == [.0005, .000502]
          and report["reapply_ramp_s"] == [.00062, .000622], "external reference mismatch")
    return validate_summary(report["external_reference"])


def component_binding(report, template, models):
    engineering = report["model_policy"] == "engineering"
    parts = {p["reference"]: p for p in report["components"]}
    check(len(parts) == len(report["components"]) == report["total"] == 5
          and set(parts) == {"U1", *ref.PASSIVES} and not report["partial"]
          and report["fallback_count"] == (3 if engineering else 0), "unexpected schematic scope")
    for definition in template["parts"]:
        name = definition["ref"]
        p = parts[name]
        check(p["part_id"] == definition["part_id"], "component identity mismatch")
        if name == "U1" or (name == "L1" and engineering):
            info = models[name]
            data = info["model"]["data"]
            m = p["spice"]
            check(m["file_sha256"] == data["file_sha256"]
                  and m["index_revision"] == info["pin"]["models_revision"]
                  and m["index_sha256"] == info["pin"]["models_sha256"]
                  and m["sha256"] == info["entry"]["sha256"]
                  and m["ports"] == data["ports"] and m["entry_point"] == data["entry_point"]
                  and m["basis"] == info["model"]["basis"]
                  and p["model_level"] == ("L2" if name == "U1" else "L1"),
                  "wrong SPICE binding")
            pins = [port["symbol_pin"] for port in data["ports"]]
        else:
            check(p["model_level"] == "L0" and p["element"] == name[0]
                  and math.isclose(p["value_si"], ref.PASSIVES[name][2], rel_tol=1e-12),
                  "unexpected passive")
            pins = ["1", "2"]
        check(p["pins"] == [definition["pins"][k] for k in pins], "wrong component connections")


def schematic_request(report, vendor, rl, cap=None):
    """Accept only the reviewed PCBCraft five-component fixture and load."""
    engineering = report["model_policy"] == "engineering"
    names = ["VOUT", "VIN", "SW", "PG"]
    check(report["format"] == "pcbcraft.circuit/1" and report["basis"] == "spice"
          and report["model_policy"] in ("nominal", "engineering")
          and report["ground"] == "GND" and report["drive"] == "VIN"
          and report["analysis"] == dict(kind="tran", voltage_v=5., rise_s=.0001,
                                         step_s=1e-8, stop_s=ref.STOP)
          and report["trace"]["integration"] == "gear"
          and report["trace"].get("max_internal_step_s") == cap
          and report["trace"]["extra_voltages"] == names[1:]
          and report["probes"] == dict(current="L1", voltage="VOUT")
          and report["trace"]["load"] == dict(net="VOUT", resistance_ohm=11,
              injection=[[0., 0.], [.0005, 0.], [.000502, .15], [.00062, .15], [.000622, 0.]]),
          "unexpected PCBCraft stimulus")
    # The fixed stimulus is checked independently from the UI summary above.
    # No text from the exported schematic is executed or used as a command.
    coil = "L4 N2 N4 2.2e-6"
    if engineering:
        body, name = rl
        coil = body.decode("ascii") + "\nVSENSE4 N2 S4 0\nX4 S4 N4 " + name
    expected = ("PCBCraft schematic\nVDRIVE N3 0 DC 0 PWL(0 0 1e-4 5e0)\n"
                "* external model TPS62162_TRANS\nX1 N3 N3 0 0 0 N1 0 N4 N2 TPS62162_TRANS\n"
                "C2 N3 0 9.999999999999999e-6\nC3 N4 0 2.2e-5\n" + coil +
                "\nR5 N4 N1 1e5\nRLOAD N4 0 1.1e1\n"
                "IRELEASE 0 N4 PWL(0e0 0e0 5e-4 0e0 5.02e-4 1.5e-1 6.2e-4 1.5e-1 6.22e-4 0e0)\n"
                ".tran 1e-8 8e-4\n.end\n")
    branch = "VSENSE4" if engineering else "L4"
    check(report["nodes"] == dict(GND="0", PG="N1", SW="N2", VIN="N3", VOUT="N4")
          and report["deck"] == expected
          and [p["branch"] for p in report["components"] if p["reference"] == "L1"] == [branch],
          "unexpected PCBCraft netlist or current probe")
    deck = expected.replace("* external model TPS62162_TRANS", vendor.decode("ascii").replace("\r\n", "\n"))
    req = dict(netlist=deck, integration="gear", voltages=[report["nodes"][k] for k in names],
               currents=[branch])
    if cap is not None:
        check(cap == FINE_STEP, "expected 5 ns internal step")
        req["max_internal_step_s"] = cap
    payload = json.dumps(req, sort_keys=True, separators=(",", ":")).encode()
    # serde_json omits the zero in the exponent. Never rewrite model text.
    payload = payload.replace(b'"max_internal_step_s":5e-09,', b'"max_internal_step_s":5e-9,', 1)
    native.verify_check(report["trace_check"], payload, 80001, 663 if engineering else 660)
    check(report["deck_sha256"] == sha(deck.encode()) and report["matrix"] == report["trace_check"]["matrix"],
          "inconsistent deck identity")
    return req


def pcb_result(report):
    c, s = report["trace_check"], report["result"]
    out, *extra = c["voltages"]
    check(report["preview"] is False and s["kind"] == "tran" and s["version"] == c["version"]
          and set(s["extra_voltages_v"]) == set(extra), "not a completed five-probe trace")
    return dict(format="circuitcraft.trace/1", check=c, diagnostics=s.get("diagnostics"),
                time_s=s["axis"], voltages_v={out: s["voltage"], **s["extra_voltages_v"]},
                currents_a={c["currents"][0]: s["current"]})


def measure(trace, preflight, pcb=True):
    keys = ["out", "in", "sw", "pg"] if pcb else ["in", "out", "sw", "pg"]
    volts, currents = trace["voltages_v"], trace["currents_a"]
    check(trace["format"] == "circuitcraft.trace/1" and trace["check"] == preflight
          and set(volts) == set(preflight["voltages"]) and set(currents) == set(preflight["currents"]),
          "wrong trace identity")
    result = dict(trace, voltages_v={k: volts[n] for k, n in zip(keys, preflight["voltages"])},
                  currents_a={"L1": currents[preflight["currents"][0]]})
    data = native.analyze(result, preflight, True)
    data["diagnostics"] = native.diagnostics(preflight, trace.get("diagnostics"), 1e-8)
    data["preflight"] = preflight
    return data


def finer(result, request, payload, check0):
    """Repeat exactly the same trace, changing only the internal step bound."""
    check(digest_json(payload) == dict(request, max_internal_step_s=FINE_STEP),
          "fine input must differ only in the internal step cap")
    expected = dict(check0, input_sha256=sha(payload), max_internal_step_s=FINE_STEP)
    native.verify_check(expected, payload, 80001)
    return measure(result, expected)


def audit(args):
    root = args.library.resolve(strict=True)
    sdk = args.sdk.resolve(strict=True)
    vendor = ref.vendor_bytes(args.ti_model)
    manifest, template = ref.application(root)
    with tempfile.TemporaryDirectory() as work:
        deck = ref.make_deck(root, sdk, Path(work).resolve())
    identity = dict(application=template["id"], revision=template["revision"],
                    library_sha256=manifest["sha256"], library_revision=manifest["revision"],
                    vendor_sha256=ref.VENDOR_SHA, reference_deck_sha256=sha(deck))
    inputs = {}

    def read(key):
        raw = getattr(args, key).read_bytes()
        inputs[key] = sha(raw)
        return digest_json(raw)

    def model(name):
        pid, = [p["part_id"] for p in template["parts"] if p["ref"] == name]
        info = digest_json(subprocess.check_output([sdk, "model", root, pid, "spice"], timeout=60))
        check(info["pin"]["library_sha256"] == manifest["sha256"]
              and info["entry"]["review"]["status"] == "reviewed", "model pin mismatch")
        return info

    def pcb(report, trace=None, cap=None):
        rl_mode = report["model_policy"] == "engineering"
        models = {"U1": model("U1")}
        ti = models["U1"]["model"]["data"]
        check(ti["file_sha256"] == ref.VENDOR_SHA and ti["entry_point"] == "TPS62162_TRANS"
              and ti["ports"] == [dict(name=n, symbol_pin=p)
                                  for n, p in zip(ref.PORTS, "234198567")], "TI mapping mismatch")
        rl = None
        if rl_mode:
            models["L1"] = model("L1")
            data = models["L1"]["model"]["data"]
            body = (root / "spice" / (data["file_sha256"] + ".cir")).read_bytes()
            rl = body, data["entry_point"]
            check(sha(body) == data["file_sha256"] and data["ports"] == [
                dict(name="P", symbol_pin="1"), dict(name="N", symbol_pin="2")],
                "incorrect series RL model")
        check(report["library"]["sha256"] == manifest["sha256"], "wrong schematic library")
        component_binding(report, template, models)
        request = schematic_request(report, vendor, rl, cap)
        data = measure(pcb_result(report) if trace is None else trace, report["trace_check"])
        data.update(schematic_sha256=report["schematic_sha256"], fingerprint=report["fingerprint"],
                    model_policy=report["model_policy"], model_pin=models["U1"]["pin"],
                    fallback_count=report["fallback_count"])
        return data, request

    def summary(report, cap):
        check(report["format"] == "circuitcraft.native-vendor/1"
              and all(report[k] == v for k, v in identity.items())
              and report["samples"] == 80001, "wrong native summary identity")
        native.verify_check(report["preflight"], native.request(deck, vendor, True,
                            max_internal_step_s=cap), 80001)
        native.diagnostics(report["preflight"], report["diagnostics"], 1e-8)
        return validate_summary(report)

    results = {}
    comparisons = {}
    if args.native:
        results["native"] = summary(read("native"), None)
        if args.fine:
            check(not args.fine_request, "fine native summary already carries the input identity")
            results["fine"] = summary(read("fine"), FINE_STEP)
            check(results["native"]["preflight"]["version"] == results["fine"]["preflight"]["version"],
                  "solver version mismatch")
    else:
        if args.solved:
            data, request = pcb(read("solved"))
        else:
            data, request = pcb(read("preflight"), read("trace"))
        if data["model_policy"] == "engineering":
            check(not any((args.external, args.engineering, args.fine)),
                  "RL is a separate load case; do not compare against nominal")
            results["engineering"] = data
        else:
            results["native"] = data
            if args.fine:
                fine = read("fine")
                if fine["format"] == "pcbcraft.circuit/1":
                    check(not args.fine_request, "fine solved.json already identifies the request")
                    refined, q = pcb(fine, cap=FINE_STEP)
                    check(q == dict(request, max_internal_step_s=FINE_STEP)
                          and data["preflight"]["version"] == refined["preflight"]["version"]
                          and data["model_pin"] == refined["model_pin"], "different refinement inputs")
                    results["fine"] = refined
                else:
                    check(args.fine_request, "supply the local --fine-request")
                    raw = args.fine_request.read_bytes()
                    inputs["fine_request"] = sha(raw)
                    results["fine"] = finer(fine, request, raw, data["preflight"])
    if args.engineering:
        engineering, _ = pcb(read("engineering"))
        check(engineering["model_policy"] == "engineering", "expected engineering model")
        results["engineering"] = engineering
    if args.external:
        report = read("external")
        for key, name in [("catalog", "catalog.json"), ("manifest", "manifest.json"),
                          ("applications", "applications.json")]:
            check(report["input_sha256"][key] == ref.digest(root / "release" / name),
                  "external library snapshot mismatch")
        results["external"] = external(report, identity)
        for name in ("native", "fine"):
            if name in results:
                comparisons[name + "_vs_external"] = compare(results[name], results["external"])
    if "fine" in results:
        comparisons["fine_vs_native"] = compare(results["fine"], results["native"])
    check(ref.application(root) == (manifest, template), "library changed")
    for key, fingerprint in inputs.items():
        check(ref.digest(getattr(args, key)) == fingerprint, "input changed during comparison")
    passed = all(row["status"] == "PASS" for row in [*results.values(), *comparisons.values()])
    return dict(format="circuitcraft.vendor-comparison/1", status="PASS" if passed else "FAIL",
                identity=identity, inputs_sha256=inputs, limits=LIMITS, comparisons=comparisons,
                comparison_scope="nominal_only" if comparisons else "individual_limits_only",
                external_and_step_checks_complete=all(x in results for x in ("external", "fine", "native")),
                **results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("library", "sdk", "ti-model"):
        parser.add_argument("--" + option, type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--solved", type=Path, help="PCBCraft solved.json")
    mode.add_argument("--preflight", type=Path, help="PCBCraft preflight.json paired with --trace")
    mode.add_argument("--native", type=Path, help="check_tps62162_native.py --full summary")
    parser.add_argument("--trace", type=Path, help="raw CircuitCraft result for --preflight")
    parser.add_argument("--external", type=Path, help="ngspice reference report for nominal passives")
    parser.add_argument("--fine", type=Path, help="5 ns Gear summary, solved.json, or raw result plus --fine-request")
    parser.add_argument("--fine-request", type=Path, help="exact local request for a raw --fine trace")
    parser.add_argument("--engineering", type=Path, help="separate PCBCraft RL solved.json")
    args = parser.parse_args()
    if bool(args.trace) != bool(args.preflight) or (args.fine_request and not args.fine):
        parser.error("pair --trace with --preflight, and --fine-request with --fine")
    try:
        result = audit(args)
    except (ValueError, OSError, TypeError, KeyError, subprocess.SubprocessError) as e:
        parser.error(str(e))
    print(json.dumps(result, indent=2, allow_nan=False))
    if result["status"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
