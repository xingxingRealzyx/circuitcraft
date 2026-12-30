"""Run with python3 -B -m unittest discover -s tests -p test_vendor_startup.py."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import check_tps62162_startup as startup
import check_closed_loop as bench
import check_tps62162_native as native
import compare_tps62162 as comparison


def fixture():
    # Minimal synthetic SDK replies. No library snapshots or vendor data.
    names = {str(i): s for i, s in enumerate(startup.PINS, 1)}
    chip = dict(ref="U1", part_id="C40256", mpn="TPS62162DSGR",
                pins={k: {"EN": "VIN", "VOS": "VOUT"}.get(pin,
                            pin if pin in startup.NODES else "GND") for k, pin in names.items()})
    parts = [chip]
    catalog = {"C40256": {"part": dict(chip, pin_names=names, pin_pads={k: [k] for k in names})}}
    by_token = {node: net for net, node in startup.NODES.items()}
    for n, (ref, (a, b, val, _)) in enumerate(startup.PASSIVES.items(), 10):
        pid = f"C{n}"
        part = dict(ref=ref, part_id=pid, mpn="synthetic", pins={"1": by_token[a], "2": by_token[b]})
        nominal = dict(basis="nominal", part_id=pid, value_si=val, element=ref[0], symbol_pins=["1", "2"])
        catalog[pid] = dict(part=dict(part, pin_names={"1": "1", "2": "2"},
                                      pin_pads={"1": ["1"], "2": ["2"]}), nominal=nominal)
        parts.append(part)
    return {"parts": copy.deepcopy(parts)}, catalog


def trace(light=.15, droop=0., good=True):
    # Analytic plateaus with full/half loads. A single droop on reapplication
    # leaves the three steady measurement windows undisturbed.
    for j in range(80_001):
        t = j * 1e-8
        v = 3.3 * min(1., max(0., (t - .00015) / .0001))
        if j == 62_400:
            v -= droop
        load = light if 50_200 <= j < 62_000 else .3
        yield t, 5. * min(1., t / .0001), v, 5. if j % 40 < 20 else 0., v if good else 0., load


class ReferenceTests(unittest.TestCase):
    def test_deck_is_allowlisted(self):
        app, catalog = fixture()
        expected = startup.deck(app, catalog.get)
        self.assertIn(b"XU1 in in 0 0 0 pg 0 out sw TPS62162_TRANS", expected)
        app["parts"][1]["mpn"] = catalog["C10"]["part"]["mpn"] = "name\n.control\nquit"
        self.assertEqual(startup.deck(app, catalog.get), expected)
        app["parts"][1]["pins"]["1"] = "VOUT"
        with self.assertRaisesRegex(ValueError, "connections"):
            startup.deck(app, catalog.get)
        app, catalog = fixture()
        catalog["C10"]["nominal"]["value_si"] = 100e-6
        with self.assertRaisesRegex(ValueError, "nominal"):
            startup.deck(app, catalog.get)
        app, catalog = fixture()
        catalog["C40256"]["part"]["pin_pads"]["7"] = ["8"]
        with self.assertRaisesRegex(ValueError, "part mismatch"):
            startup.deck(app, catalog.get)
        app, catalog = fixture()
        app["parts"][0]["pins"]["5"] = "VIN"
        with self.assertRaisesRegex(ValueError, "regulator connections"):
            startup.deck(app, catalog.get)

    def test_generic_controller_requires_verified_passive_network(self):
        app, catalog = fixture()
        reference = startup.deck(app, catalog.get)
        deck = bench.EXAMPLE.read_bytes()
        bench.verify_network(deck, reference)
        for line in [b"C2 out 0 22u", b"Vsense tap out 0", b"Rload out 0 11"]:
            with self.assertRaises(ValueError):
                bench.verify_network(deck.replace(line, b"* removed"), reference)
        result = startup.analyze(trace(), pg_modeled=False)
        self.assertEqual(result["status"], "PASS")
        self.assertNotIn("power_good", result["windows"]["nominal"]["criteria"])
        self.assertEqual(len(result["preview"][0]), len(result["columns"]))

    def test_native_probe_scope_and_integrity(self):
        app, catalog = fixture()
        deck = startup.deck(app, catalog.get)
        for full in (True,False):
            request = json.loads(native.request(deck, b"* synthetic", full))
            self.assertEqual(request["integration"], "gear")
            self.assertNotIn("max_internal_step_s", request)
            self.assertNotIn(".include",request["netlist"])
            self.assertNotIn(".options",request["netlist"])
            self.assertIn(".tran 10n 800u" if full else ".tran 100n 1u",request["netlist"])
        ramp = json.loads(native.request(deck, b"* synthetic", False, ramp=True))
        self.assertIn(".tran 10n 60u", ramp["netlist"])
        preflight = {"samples":11}
        r = dict(check=preflight, format="circuitcraft.trace/1",
                 time_s=[k*1e-7 for k in range(11)],
                 voltages_v={key:[k*.005 for k in range(11)] for key in request["voltages"]},
                 currents_a={"L1":[0.]*11})
        self.assertEqual(native.analyze(r,preflight,False)["status"],"RAMP_ONLY")
        r["voltages_v"]["in"][3] = 2.
        with self.assertRaises(ValueError):
            native.analyze(r,preflight,False)

    def test_extended_ramp_stays_separate_from_startup(self):
        grid = [k * 1e-8 for k in range(6001)]
        check = {"samples": len(grid)}
        data = dict(check=check, format="circuitcraft.trace/1", time_s=grid,
                    voltages_v={k: [0.] * len(grid) for k in ("out", "sw", "pg")},
                    currents_a={"L1": [0.] * len(grid)})
        data["voltages_v"]["in"] = [t * 5e4 for t in grid]
        result = native.analyze(data, check, False, ramp=True)
        self.assertEqual(result["status"], "RAMP_ONLY")
        self.assertAlmostEqual(result["voltages_v"]["in"][-1], 3.)
        data["currents_a"]["L1"][-1] = float("nan")
        with self.assertRaises(ValueError):
            native.analyze(data, check, False, ramp=True)

    def test_unknown_vendor_file(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "vendor.lib"
            file.write_bytes(b"*" * 29946)
            with self.assertRaisesRegex(ValueError, "unrecognized"):
                startup.vendor_bytes(file)

    def test_time_weights_use_clipped_boundaries(self):
        window = startup.Window(.1, .9, 0.)
        times = [0., .15, .16, .2, .91]
        points = [(t, 5., 3.2 + .2*t, 0., 3.2, .25 + .1*t) for t in times]
        for a, b in zip(points, points[1:]):
            window.add(a, b)
        result = window.result()
        self.assertAlmostEqual(result["ripple_pp_v"], .16)
        self.assertAlmostEqual(result["mean_v"], 3.3)
        self.assertAlmostEqual(result["mean_inductor_a"], .3)
        self.assertAlmostEqual(result["residual_a"], -1e-6 - 22e-6 * .2)

    def test_nominal_and_adverse_load_cases(self):
        ok = startup.analyze(trace())
        self.assertEqual(ok["status"], "PASS")
        self.assertEqual(ok["samples"], 80_001)
        self.assertAlmostEqual(ok["t90_s"], .00024)
        self.assertAlmostEqual(ok["windows"]["lighter"]["mean_load_a"], .15)
        self.assertEqual(startup.analyze(trace(droop=.4))["status"], "FAIL")
        self.assertFalse(startup.analyze(trace(light=.3))["windows"]["lighter"]["criteria"]["balance"])
        self.assertFalse(startup.analyze(trace(good=False))["windows"]["restored"]["criteria"]["power_good"])

    def test_reject_corrupt_records(self):
        with self.assertRaisesRegex(ValueError, "incomplete"):
            startup.analyze([(0., 0., 0., 0., 0., 0.), (5e-6, .25, 0., 0., 0., 0.)])
        with self.assertRaisesRegex(ValueError, "non-finite"):
            startup.analyze([(0., 0., float("nan"), 0., 0., 0.)])
        with self.assertRaisesRegex(ValueError, "stop time"):
            startup.analyze([(0., 0., 0., 0., 0., 0.)])
        header = (b"Plotname: Transient Analysis\nFlags: real\nNo. Variables: 6\n"
                  b"No. Points: 80000\nVariables:\n0 time time\n1 v(in) voltage\n"
                  b"2 v(out) voltage\n3 v(sw) voltage\n4 v(pg) voltage\n5 i(l1) current\nBinary:\n")
        for bytes_, reason in [(header, "plot length"), (header.replace(b"v(pg)", b"v(px)"), "probes")]:
            with tempfile.TemporaryFile() as f:
                f.write(bytes_)
                f.seek(0)
                with self.assertRaisesRegex(ValueError, reason):
                    next(startup.records(f))


def trace_check(payload):
    q = json.loads(payload)
    return dict(format="circuitcraft.trace-check/1", version="test", temperature_c=27,
                input_sha256=comparison.sha(payload), netlist_sha256=comparison.sha(q["netlist"].encode()),
                integration="gear", voltages=q["voltages"], currents=q["currents"], samples=80001,
                matrix=dict(backend="sparse", unknowns=660))


def gear_stats(fine=False):
    n = 160000 if fine else 80000
    return dict(trials=n + 10, accepted=n, newton_retries=1, error_rejections=4,
                event_splits=5, first_order_steps=7, symbolic_reuses=n * 2, smallest_step_s=1e-12,
                largest_step_s=5e-9 if fine else 1e-8, max_scaled_error=.997)


class ComparisonTests(unittest.TestCase):
    def test_request_and_diagnostic_identity(self):
        app, catalog = fixture()
        deck = startup.deck(app, catalog.get)
        for cap in (0., -1., float("nan"), float("inf")):
            with self.assertRaisesRegex(ValueError, "cap"):
                native.request(deck, b"* synthetic", True, max_internal_step_s=cap)
        payload = native.request(deck, b"* synthetic", True, max_internal_step_s=5e-9)
        check = dict(trace_check(payload), max_internal_step_s=5e-9)
        native.verify_check(check, payload, 80001)
        for field, wrong in (("input_sha256", "wrong"), ("integration", "tr_bdf2"),
                             ("max_internal_step_s", 1e-8), ("samples", 11),
                             ("voltages", ["in", "sw", "out", "pg"])):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "preflight"):
                native.verify_check(dict(check, **{field: wrong}), payload, 80001)
        native.diagnostics(check, gear_stats(True), 1e-8)
        for field, wrong in (("trials", 1), ("max_scaled_error", 1.3),
                             ("newton_retries", -1), ("largest_step_s", 1e-8)):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "diagnostics"):
                native.diagnostics(check, dict(gear_stats(True), **{field: wrong}), 1e-8)

    def test_solved_file_order_grid_and_same_deck_refinement(self):
        t, vin, vout, sw, pg, i = map(list, zip(*trace()))
        req = dict(netlist="synthetic", integration="gear", voltages=["d","c","b","a"],
                   currents=["l"])
        check = trace_check(json.dumps(req).encode())
        report = dict(preview=False, trace_check=check, result=dict(kind="tran", version="test",
                      axis=t, current=i, voltage=vout, extra_voltages_v=dict(c=vin, b=sw, a=pg),
                      diagnostics=gear_stats()))
        raw = comparison.pcb_result(report)
        base = comparison.measure(raw, check)
        self.assertEqual(base["status"], "PASS")
        self.assertAlmostEqual(base["t90_s"], .00024)
        payload = json.dumps(dict(req, max_internal_step_s=5e-9)).encode()
        raw.update(check=dict(trace_check(payload), max_internal_step_s=5e-9),
                   diagnostics=gear_stats(True))
        fine = comparison.finer(raw, req, payload, check)
        self.assertEqual(comparison.compare(fine, base)["status"], "PASS")
        with self.assertRaisesRegex(ValueError, "differ only"):
            comparison.finer(raw, dict(req, netlist="another"), payload, check)
        with self.assertRaisesRegex(ValueError, "identity"):
            comparison.finer(raw, req, payload, dict(check, version="different"))
        with self.assertRaisesRegex(ValueError, "completed"):
            comparison.pcb_result(dict(report, preview=True))
        t[60125] += 1e-12
        with self.assertRaisesRegex(ValueError, "grid"):
            comparison.finer(raw, req, payload, check)
        t.pop()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            comparison.finer(raw, req, payload, check)

    def test_reference_binding_and_passing_status_are_checked(self):
        result = startup.analyze(trace())
        identity = dict(application="test", revision=1, library_revision=3,
                        library_sha256="catalog", reference_deck_sha256="deck")
        report = dict(format="circuitcraft.external-startup/1", scope="external_reference_only",
                      solver="ngspice-47", native_circuitcraft="NOT_TESTED",
                      application_id="test", application_revision=1, library_revision=3,
                      library_sha256="catalog", input_sha256={"vendor":startup.VENDOR_SHA},
                      deck_sha256="deck", supply_v=5., ramp_s=.0001, nominal_load_ohm=11,
                      release_a=.15, release_ramp_s=[.0005, .000502], reapply_ramp_s=[.00062, .000622],
                      external_reference=result)
        self.assertEqual(comparison.external(report, identity)["status"], "PASS")
        for key, value in (("library_sha256", "other"), ("application_revision", 2),
                           ("input_sha256", {"vendor":"other"}), ("nominal_load_ohm", 12),
                           ("release_a", .3), ("deck_sha256", "different")):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "reference mismatch"):
                comparison.external(dict(report, **{key:value}), identity)
        result["windows"]["restored"]["residual_a"] = .01
        with self.assertRaisesRegex(ValueError, "steady-state"):
            comparison.external(report, identity)
        for raw in ['{"a":1,"a":2}', '{"v":[NaN]}', '{"v":1e999}']:
            with self.assertRaises(ValueError):
                comparison.digest_json(raw)

    def test_independent_deviation_limits(self):
        result = startup.analyze(trace())
        for path, value, bad in [(("t90_s",), .000255, "t90"),
                                 (("windows", "lighter", "mean_v"), 3.311, "means"),
                                 (("load_transients", "reapply", "min_v"), 3.279, "transients"),
                                 (("status",), "FAIL", "individual")]:
            changed = copy.deepcopy(result)
            d = changed
            for name in path[:-1]:
                d = d[name]
            d[path[-1]] = value
            diff = comparison.compare(changed, result)
            self.assertEqual(diff["status"], "FAIL")
            self.assertEqual([k for k, v in diff["criteria"].items() if not v], [bad])
        self.assertEqual(comparison.compare(dict(result, t90_s=None, status="FAIL"),
                                            result)["status"], "FAIL")


if __name__ == "__main__":
    unittest.main()
