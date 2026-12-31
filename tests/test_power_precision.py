"""Offline precision tests. Models are generated from synthetic values."""
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
from check_power_devices import verdict
from power_devices import CASES, decks
from power_extended import measure, add_feedforward
from power_precision import envelope, reference_check
from power_response import margins


class Precision(unittest.TestCase):
    def test_phase_crossing_and_gain_limit(self):
        points = [dict(hz=hz, db=db, deg=phase, injection_error=0., repeat_error=0.)
                  for hz, db, phase in [(10, 6, -90), (100, -6, -150), (1000, -18, -210)]]
        data = margins(points)
        self.assertTrue(data["both_margins_pass"])
        self.assertAlmostEqual(data["gain_margin_db"], 12.)
        self.assertAlmostEqual(data["phase_crossings"][0]["hz"], math.sqrt(1e5))
        for k in (0, -1):
            edge = list(points)
            edge[k] = dict(edge[k], db=0.)
            self.assertIsNone(margins(edge)["unity"])
            self.assertFalse(margins(edge)["both_margins_pass"])
        points[-1]["db"] = -2.
        self.assertFalse(margins(points)["screening_pass"])
        points[-1]["repeat_error"] = .16
        data = margins(points)
        self.assertIsNone(data["unity"])
        self.assertIsNone(data["gain_margin_db"])
        self.assertEqual(data["gain_margin_status"], "not_repeatable")

    def test_exact_multiple_and_ambiguous_phase_crossings(self):
        points = [dict(hz=i+1, db=-3.*i, deg=deg, injection_error=0., repeat_error=0.)
                  for i, deg in enumerate((-90, -180, -190, -170))]
        row = margins(points)
        self.assertEqual(len(row["phase_crossings"]), 2)
        self.assertEqual(row["gain_margin_db"], 3.)
        points[2]["deg"] = -170
        self.assertEqual(margins(points)["gain_margin_status"], "ambiguous")
        self.assertEqual(margins(points[:2])["gain_margin_status"], "ambiguous")
        points[-1]["hz"] = 0.
        with self.assertRaises(ValueError):
            margins(points)

    def test_c7_is_scoped_and_preserves_the_original_request(self):
        req, deck = decks("dual_switch", b"* example", 12)
        modified, ext = add_feedforward(req, deck)
        self.assertIn("C7 out fb 47p", modified["netlist"])
        self.assertIn(b"C7 out fb 47p", ext)
        self.assertNotIn("C7 out fb", req["netlist"])
        with self.assertRaises(ValueError):
            add_feedforward(*decks("ldo33", b"* example", 12))

    def test_reference_grid_includes_both_directions(self):
        a = dict(time=[0., 1.], out=[0., 1.])
        b = dict(time=[0., .5, 1.], out=[0., .6, 1.])
        data = reference_check(a, b, 3.3)
        self.assertFalse(data["repeatable"])
        self.assertEqual(data["errors_v"][0]["rms"], 0.)
        self.assertGreater(data["errors_v"][1]["max_abs"], .09)
        self.assertIsNone(envelope(dict(native={})))

    def test_vendor_limit_is_relative_to_actual_rail(self):
        records = {s: dict(metrics=dict(status="PASS", criteria=dict(startup=True)))
                   for s in ("native", "reference", "fine")}
        deltas = {s: dict(out=dict(rms=.002, max_abs=.01)) for s in ("reference", "fine")}
        self.assertEqual(verdict("ldo18", records, deltas), "FUNCTION_ONLY")
        self.assertEqual(verdict("ldo33", records, deltas), "VENDOR_PASS")

    def test_voltage_selection_across_all_six_fixtures_and_startup_gating(self):
        for key in ("ldo33", "ldo18", "quiet25", "select33", "dual_switch", "compact"):
            c = CASES[key]
            request, external = decks(key, b"* synthetic", 10)
            self.assertIn("XU1 "+c["ports"], request["netlist"])
            self.assertIn(("XU1 "+c["ports"]).encode(), external)
            self.assertEqual(c["basis"], "vendor")
            with self.assertRaises(ValueError):
                measure(key, {"time": [0.], "out": [0.]})
        c = CASES["ldo18"]
        n = 50001
        trace = {k: [0.]*n for k in (*c["voltages"], *c["currents"])}
        trace["time"] = [k*50e-9 for k in range(n)]
        trace["in"] = [c["vin"]*min(1., t/100e-6) for t in trace["time"]]
        trace["out"][3000:] = [c["rail"]]*(n-3000)
        trace["en"] = [3.3*min(1.,max(0., (t-120e-6)/20e-6)) for t in trace["time"]]
        self.assertEqual(measure("ldo18", trace)["status"], "FAIL")
        trace["V1"] = [-.025 if .7 < i/(n-1) <= .85 else -.05 for i in range(n)]
        self.assertEqual(measure("ldo18", trace)["status"], "PASS")
        self.assertFalse(measure("ldo18", dict(trace, en=[0.]*n))["criteria"]["enable"])
        trace["out"][20] = c["rail"]
        self.assertFalse(measure("ldo18", trace)["criteria"]["enable"])
        trace["out"][20] = 0.
        trace["out"][12001] = 1.91
        self.assertEqual(measure("ldo18", trace)["status"], "FAIL")

    def test_transient_only_switching_does_not_count_as_regulation(self):
        c = CASES["dual_switch"]
        n = 50001
        data = {k: [0.]*n for k in (*c["voltages"], *c["currents"])}
        data["time"] = [k*20e-9 for k in range(n)]
        data["in"] = [c["vin"]*min(1., t/100e-6) for t in data["time"]]
        data["out"][10000:] = [c["rail"]]*(n-10000)
        data["V1"] = [-.045 if .7 < i/(n-1) <= .85 else -.09 for i in range(n)]
        data["pg"] = data["out"].copy()
        data["sw1"] = [3.7*(i//10 % 2) for i in range(n)]
        self.assertEqual(measure("dual_switch", data)["status"], "PASS")
        data["pg"][-100] = 0.
        self.assertFalse(measure("dual_switch", data)["criteria"]["power_good"])
        data["sw1"][10000:] = [0.]*(n-10000)
        self.assertFalse(measure("dual_switch", data)["criteria"]["switching"])
