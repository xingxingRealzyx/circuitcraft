"""Protection checks with no vendor model or private library dependency."""

from array import array
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import power_protection as pp


def usb_signals():
    """Synthetic 2 ohm fault. An extra sample resolves an off-grid OC edge."""
    t = [k * .5 for k in range(80001)]
    t.insert(24001, 12000.1)
    return {
        "time": array("d", (x * 1e-6 for x in t)),
        "in": [5.] * len(t),
        "out": [2. if 4050 <= x < 18000.1 else 0. if x >= 35010 else 4.99 for x in t],
        "fault": [0. if 12000.1 <= x < 26000 else 3.3 for x in t],
        "en": [3.3 if x < 35010 else 0. for x in t],
        "V1": [-1. if 4050 <= x < 18000.1 else 0. if x >= 35010 else -.2 for x in t],
    }


class Protection(unittest.TestCase):
    def test_alert_deglitch_and_rearm(self):
        waves = usb_signals()
        report = pp.measure("usb", waves)
        self.assertEqual(report["status"], "PASS")
        self.assertAlmostEqual(report["oc_edges_us"][0], 12000.05)
        waves["fault"][21000] = 0.  # Extra assertion before steady OC.
        self.assertFalse(pp.measure("usb", waves)["criteria"]["oc_deglitch"])
        waves["fault"][21000] = 3.3
        waves["fault"][55000:] = [0.] * (len(waves["time"])-55000)
        self.assertFalse(pp.measure("usb", waves)["criteria"]["open_drain"])

    def test_current_sign_and_single_sample_dropout(self):
        waves = usb_signals()
        waves["V1"][24000] = 1.
        waves["out"][55900] = 1.
        report = pp.measure("usb", waves)
        self.assertEqual(report["status"], "FAIL")
        self.assertFalse(report["criteria"]["limiting"])
        self.assertFalse(report["criteria"]["recovered"])

    def test_reject_truncated_sparse_or_invalid_records(self):
        waves = usb_signals()
        with self.assertRaisesRegex(ValueError, "probes"):
            pp.measure("usb", {"time": waves["time"]})
        with self.assertRaisesRegex(ValueError, "fixture"):
            pp.measure("unknown", waves)
        for key, bad in [("time", waves["time"][:-1]), ("out", waves["out"][:-1]),
                         ("fault", [float("nan")] + waves["fault"][1:])]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                pp.measure("usb", {**waves, key: bad})
        with self.assertRaises(ValueError):
            pp.measure("usb", {k: v[::2] for k, v in waves.items()})
        waves["time"][1] = 0.
        with self.assertRaises(ValueError):
            pp.measure("usb", waves)

    def test_model_provenance_and_pin_groups(self):
        self.assertEqual(pp.CASES["usb"]["ports"], "0 in in en out out out fault 0")
        self.assertEqual(pp.CASES["usb"]["basis"], "vendor")
        for key in ("mux", "latch"):
            case = pp.CASES[key]
            self.assertEqual(case["basis"], "engineering")
            self.assertNotIn("filename", case)
            ports = [case["nodes"][node] if node != "-" else f"nc{pos}"
                     for pos, node in enumerate(case["pins"].split(), 1)]
            self.assertEqual(ports, case["ports"].split())
        self.assertNotIn("mux_vendor", pp.CASES)
        self.assertEqual(pp.MUX_VENDOR["basis"], "vendor")
        self.assertEqual(pp.MUX_VENDOR["ports"], "0 0 ilim in in2 0 0 0 ss 0 out out")
        self.assertFalse(any("CC_VCOMP" in row for row in pp.MUX_VENDOR["lines"]))
        with self.assertRaisesRegex(ValueError, "unexpected TPS2121"):
            pp.prepare("mux_vendor", b"\n+\n+\n")


BINARY = ROOT / "target/release/circuitcraft"


def solve(key, replace_line=None, *, case=None):
    case = case or pp.CASES[key]
    lines = [key, *case["lines"], *case["passives"], f"XU1 {case['ports']} {case['entry']}",
             f".tran {case['step_ns']}n {case['stop_us']}u", ".end", ""]
    if replace_line:
        old, new = replace_line
        lines[lines.index(old)] = new
    req = dict(netlist="\n".join(lines), integration="gear",
               voltages=case["voltages"], currents=case["currents"])
    data = json.loads(subprocess.check_output(
        [BINARY, "trace", "--matrix", "sparse", "-"], input=json.dumps(req).encode(), timeout=90))
    return {"time": data["time_s"], **data["voltages_v"], **data["currents_a"]}


@unittest.skipUnless(BINARY.is_file(), "build the release binary to run engineering transients")
class NativeProtection(unittest.TestCase):
    def test_clamp_limit_thermal_latch_and_reset(self):
        waves = solve("latch")
        result = pp.measure("latch", waves)
        self.assertEqual(result["status"], "PASS", result)
        self.assertAlmostEqual(result["limit_a"][0], 3334 / 1800, places=4)
        self.assertLess(result["after_partial_toggle_v"][1], .05)
        self.assertGreater(result["reset_v"][0], 4.95)
        waves["out"][44000] = 1.  # A spurious restart after a shallow EN toggle.
        self.assertFalse(pp.measure("latch", waves)["criteria"]["remains_latched"])

    def test_only_full_vin_cycle_clears_fault_with_en_held_high(self):
        waves = solve("power_cycle")
        result = pp.measure("power_cycle", waves)
        self.assertEqual(result["status"], "PASS", result)
        waves["out"][45000] = 5.
        self.assertFalse(pp.measure("power_cycle", waves)["criteria"]["remains_latched"])
        waves["en"][46400] = 0.
        self.assertFalse(pp.measure("power_cycle", waves)["criteria"]["remains_latched"])

    def test_overload_removed_does_not_invent_a_thermal_trip(self):
        waves = solve("latch", ("Gload out 0 VALUE={V(press)*V(out)}", "Rabsent out 0 1T"))
        result = pp.measure("latch", waves)
        self.assertEqual(result["status"], "FAIL")
        self.assertFalse(result["criteria"]["limiting"])
        self.assertIsNone(result["model_trip_us"])
        self.assertGreater(waves["out"][42000], 4.95)

    def test_changeover_currents_and_design_margin(self):
        waves = solve("mux")
        result = pp.measure("mux", waves)
        self.assertEqual(result["status"], "PASS", result)
        self.assertFalse(result["above_4v75"])
        self.assertGreater(result["minimum_to_in2_v"], result["minimum_return_v"])
        waves["V1"][54000] = .01
        self.assertFalse(pp.measure("mux", waves)["criteria"]["no_sustained_reverse"])
        # An imposed output voltage with no transferred current cannot qualify.
        for name in ("V1", "V2"):
            waves[name] = [0.] * len(waves["time"])
        for key in ("mux", "mux_vendor"):
            result = pp.measure(key, waves)
            self.assertEqual(result["status"], "FAIL")
            self.assertFalse(result["criteria"]["equal_prefers_in2"])
            self.assertFalse(result["criteria"]["break_before_make"])

    def test_mux_margin_is_conditional_on_ramp_rate(self):
        base = pp.CASES["mux"]
        for duration, target in ((2, True), (8, False)):
            with self.subTest(ms=duration):
                case = pp._margin_case(100, duration)
                results = pp._margin_metrics(case, solve("mux", case=case))
                self.assertTrue(all(results["criteria"].values()))
                self.assertEqual(results["above_4v75"], target)
        self.assertIn("C3 out 0 10u", base["passives"])
        self.assertEqual(base["stop_us"], 33000)
        self.assertIn("31000u 4.1", next(s for s in base["lines"] if s.startswith("V2 ")))

    def test_reduced_hold_up_capacitor_exposes_brownout(self):
        waves = solve("mux", ("C3 out 0 10u", "C3 out 0 1u"))
        result = pp.measure("mux", waves)
        self.assertLess(result["minimum_return_v"], 4.3)
        self.assertFalse(result["criteria"]["hold_up"])


if __name__ == "__main__":
    unittest.main()
