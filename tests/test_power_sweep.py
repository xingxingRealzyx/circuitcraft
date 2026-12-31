"""Synthetic numeric regressions. No vendor deck is required."""
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
from check_power_corners import margin_comparison, score_pair, summary, trial_key
from power_response import choose, crossings, loop, performance, recovery, window
from power_sweep import CAPACITORS, corners, external, FREQUENCIES, inspect_caps, NOMINAL, stimulus


class TestSweep(unittest.TestCase):
    def test_stresses_preserve_connections_and_form_distinct_requests(self):
        cases = list(corners())
        self.assertEqual(len(set(cases)), 16)
        self.assertEqual(len({trial_key(47, c, 20, 0) for c in cases}), 16)
        stub = b"* test model"
        for c in cases:
            req = stimulus("in out", stub, 47, *c)
            net = req["netlist"]
            self.assertIn(f".temp {c[2]}\n", net)
            self.assertIn("C5 out fb 44.65p" if c[3] > 0 else "C5 out fb 49.35p", net)
            self.assertIn("R1 out divh 895.87k" if c[3] > 0 else "R1 out divh 878.13k", net)
            self.assertIn("R3 fb divl 148.5k" if c[3] > 0 else "R3 fb divl 151.5k", net)
            self.assertIn("L1 sw1 sw2 1.76u" if c[3] > 0 else "L1 sw1 sw2 2.64u", net)
            self.assertEqual(req["currents"], ["L1", "V1"])
            ext = external(req, stub, 10)
            self.assertIn(b".include vendor.lib", ext)
            self.assertIn(b"i(V1)", ext)
            self.assertNotIn(stub, ext)
        self.assertNotIn("C5 ", stimulus("a b", stub, 0)["netlist"])
        injection = stimulus("a b", stub, 33, *NOMINAL, 10, -.5)
        self.assertEqual(injection["max_internal_step_s"], 1e-8)
        self.assertIn("R1 sense divh", injection["netlist"])
        self.assertIn("C5 sense fb", injection["netlist"])
        self.assertNotIn("Irelease", injection["netlist"])
        self.assertEqual(injection["netlist"].count("SIN(0 -0.0005"), len(FREQUENCIES))

    def test_capacitor_wrong_value_and_pin(self):
        def lookup(pid):
            pf, = [pf for pf, ident in CAPACITORS.items() if ident == pid]
            return dict(part=dict(part_id=pid, revision="r1", mpn="part", pin_pads={"1": ["1"], "2": ["2"]}),
                        nominal=dict(part_id=pid, basis="nominal", element="C", value_si=pf*1e-12, symbol_pins=["1", "2"]))
        self.assertEqual(inspect_caps(lookup)[47]["part_id"], "C1671")
        for changes in [dict(value_si=47e-12), dict(symbol_pins=["2", "1"]), dict(element="L")]:
            def wrong(pid):
                row = lookup(pid)
                row["nominal"].update(changes)
                return row
            with self.assertRaises(ValueError):
                inspect_caps(wrong)

    def test_clipped_weights_and_dwell(self):
        t = [0, .12, .23, .75, 1]
        weights = window(t, .2, .9)
        self.assertAlmostEqual(sum(w for _, w in weights), 1)
        self.assertAlmostEqual(sum(w*t[k] for k, w in weights), .55)
        with self.assertRaises(ValueError):
            window(t, -.1, .9)
        t = [i*1e-6 for i in range(151)]
        out = [3.3]*len(t)
        self.assertEqual(recovery(t, out, 0, 150e-6, 3.3), 0)
        out[5] = out[42] = 3.15
        self.assertAlmostEqual(recovery(t, out, 0, 150e-6, 3.3), 43.)
        out[-3] = 3.2
        self.assertIsNone(recovery(t, out, 0, 150e-6, 3.3))

    def test_efficiency_sign_and_voltage_failures(self):
        n = 50001
        t = [i*20e-9 for i in range(n)]
        out = [min(x/.0003, 1)*3.3 for x in t]
        a = dict(time=t, out=out, V1=[-.1]*n, L1=[.1]*n, **{"in": [4.]*n})
        r = performance(a, 100)
        self.assertEqual(r["status"], "PASS")
        self.assertAlmostEqual(r["windows"]["nominal"]["apparent_ratio"], .825)
        self.assertAlmostEqual(r["windows"]["lighter"]["load_w"], .165)
        a["V1"] = [.1]*n
        out[35001] = 3.48
        r = performance(a, 100)
        self.assertIsNone(r["windows"]["nominal"]["apparent_ratio"])
        self.assertFalse(r["criteria"]["peak"] or r["criteria"]["ripple"])
        a["out"][1] = float("inf")
        with self.assertRaises(ValueError):
            performance(a, 100)

    def test_no_automatic_promotion(self):
        good = dict(status="PASS", score=.5)
        bad = dict(status="FAIL", score=.01)
        self.assertEqual(choose({0: good, 16: bad}), 0)
        self.assertEqual(choose({0: bad, 16: good, 47: good}), 16)
        self.assertIsNone(choose({0: bad, 16: bad}))
        self.assertTrue(score_pair(good, good, dict(rms=.001, max_abs=.01)))
        self.assertFalse(score_pair(good, bad, dict(rms=.001, max_abs=.01)))
        self.assertFalse(score_pair(good, good, dict(rms=.001, max_abs=.034)))
        self.assertFalse(score_pair(good, good, dict(rms=.004, max_abs=.02)))
        with self.assertRaises(ValueError):
            summary([], [])
        self.assertFalse(margin_comparison(dict(screening_pass=False), {}))

    def test_crossings_reject_ambiguous_phase(self):
        single = [dict(hz=10, db=6, deg=-100), dict(hz=100, db=-6, deg=-120)]
        self.assertAlmostEqual(crossings(single)["hz"], math.sqrt(1000))
        self.assertAlmostEqual(crossings(single)["phase_margin_deg"], 70)
        self.assertIsNone(crossings(single[:1]))
        self.assertIsNone(crossings(single+[dict(hz=200, db=10, deg=-150)]))
        self.assertEqual(crossings([single[0], dict(hz=35, db=0, deg=-110), single[1]])["hz"], 35)

    def test_lock_in_recovers_known_gain_and_rejects_unpaired_drive(self):
        t = [i*25e-9 for i in range(80001)]
        # One-pole loop with unity gain near 100 kHz. Inject the same
        # harmonics analytically into the two arms and add common ripple.
        waves = [dict(time=t, sense=[], out=[]) for _ in range(2)]
        gains = [10/(1+1j*f/10000) for f in FREQUENCIES]
        for x in t:
            s = 0.
            v = 0.
            for f, g in zip(FREQUENCIES, gains):
                a = 2*math.pi*f*x
                signal = complex(math.sin(a), -math.cos(a))*.001
                s += (signal/(1+g)).real
                v += (-g*signal/(1+g)).real
            common = 3.3+.005*math.sin(2*math.pi*1800000*x)
            for sign, wave in zip((1, -1), waves):
                wave["sense"].append(common+sign*s)
                wave["out"].append(common+sign*v)
        measurement = loop(*waves, 1)
        self.assertTrue(measurement["screening_pass"])
        self.assertAlmostEqual(measurement["unity"]["hz"], 99500, delta=200)
        self.assertIsNone(measurement["gain_margin_db"])
        self.assertFalse(loop(*waves, .5)["screening_pass"])
        waves[0]["time"] = t[:-1]
        with self.assertRaises(ValueError):
            loop(*waves, 1)
