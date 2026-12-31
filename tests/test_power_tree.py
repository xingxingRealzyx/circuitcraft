"""Offline unit tests and an optional real transient without private files."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import check_power_tree as tree


def fixture():
    def buck(vout, iout, **parts):
        return dict(parameters=dict(vout=vout, iout=iout), passives_si=dict(L1=2.2e-6, **parts))

    return dict(stages={"mux": dict(passives_si=dict(R1=100000.)),
                        "fuse": dict(passives_si=dict(R1=1100.)),
                        "33": buck(3.3, .3), "18": buck(1.8, .1, R1=0.),
                        "12": buck(1.2, .3, R1=5100, R2=499, R3=100, R4=10000)},
                capacitance_f=dict(usb=.1e-6, bat=.1e-6, mux=10.1e-6, bus=31e-6,
                                   v33=26.7e-6, v18=10e-6, v12=44e-6),
                dcr_ohm=.062)


class PowerTree(unittest.TestCase):
    def test_feedback_and_reflected_load(self):
        b = fixture()
        single, pair = (tree.parameters(b, mode) for mode in (False, True))
        self.assertLess(single["mux_limit_a"], single["fuse_limit_a"])
        self.assertGreater(pair["mux_limit_a"], pair["fuse_limit_a"])
        self.assertEqual(pair["fb_top_ohm"], 5699)
        text = tree.deck(b, pair, .25)
        self.assertIn("Gin18 v33 0", text)
        self.assertIn("Esw18 sw18 0 VALUE={V(v33)*V(d18)}", text)
        self.assertIn("Ed12 d12 0 VALUE={LIMIT((V(v12)+3*(LIMIT(20*(.768-V(fb))", text)
        self.assertIn("Cv33 v33 0 2.67e-05", text)
        b["stages"]["18"]["passives_si"]["R1"] = 1.
        with self.assertRaisesRegex(ValueError, "jumper"):
            tree.parameters(b)

    def test_reject_release_drift(self):
        with patch.object(tree, "run", return_value=json.dumps({"pin": {}})):
            with self.assertRaisesRegex(ValueError, "R30/M26"):
                tree.bind("sdk", Path("."))
        with patch.object(tree, "run", return_value=json.dumps({"pin": tree.PIN})), \
                patch.object(tree, "read", return_value=({}, "bad")):
            with self.assertRaisesRegex(ValueError, "index mismatch"):
                tree.bind("sdk", Path("."))

    def test_unbalanced_load(self):
        # A one-second rectangular load at 1 V draws 1 J + the 1 Mohm shunt.
        binding = dict(capacitance_f=dict(bus=1e-6))
        params = dict(rails={}, fb_top_ohm=1., fb_bottom_ohm=1.)
        point = dict(usb=1, bat=0, Gusb=1.000001, Gbat=0, mux=1, bus=1, Gfuse=1.000001,
                     v12=0, v18=0, v33=0, child=0, step=0, local=0, short=0, over=1)
        data = {k: [v, v] for k, v in point.items()}
        data["time_s"] = [0., 1.]
        self.assertAlmostEqual(tree.energy(data, binding, params)["residual_j"], 0.)
        data["over"] = [1., 2.]
        self.assertAlmostEqual(tree.energy(data, binding, params)["residual_j"], -.5)

    def test_detect_spike_on_common_grid(self):
        keys = ("mux", "bus", "v33", "v18", "v12", "Gusb", "Gbat", "Gfuse")
        a, b = ({k: [0.] * n for k in keys} for n in [3, 5])
        self.assertEqual(tree.compare(a, b)["v12"], 0)
        b["v12"][2] = .02
        with self.assertRaisesRegex(ValueError, "grid sensitivity v12"):
            tree.compare(a, b)

    def test_no_overwrite_or_in_tree_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for dest in (work, work / "inside"):
                argv = ["check_power_tree", "--out", str(dest), "--bin", tmp,
                        "--sdk", tmp, "--library", tmp]
                with patch.object(sys, "argv", argv), patch.object(sys, "stderr"):
                    with self.assertRaises(SystemExit):
                        tree.main()
            self.assertFalse(list(work.iterdir()))


BINARY = ROOT / "target/release/circuitcraft"


@unittest.skipUnless(BINARY.is_file(), "build the release binary for the native transient tests")
class NativePowerTree(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binding = fixture()
        cls.params = tree.parameters(cls.binding)
        cls.data, _ = tree.solve(BINARY, tree.deck(cls.binding, cls.params, .5), .5)

    def test_solves_entire_sequence(self):
        metrics = tree.measure(self.data, self.binding, self.params)
        self.assertGreater(metrics["child_step_delta_a"]["L33"], .05)
        self.assertLess(metrics["recovery_us"]["bus_short"], 250.)
        self.assertGreater(metrics["minima_v"]["switch"]["bus"], 4.75)
        self.assertLess(metrics["minima_v"]["branch_short"]["v12"], .05)

    def test_detect_incomplete_or_nonphysical_response(self):
        for node, start, end, value, message in (
            ("short", 3200, 3201, 0, "unexpected stimulus"),
            ("Gusb", 770, 771, -.02, "Gusb outside"),
            ("Gbat", 1000, 1001, 0, "Gbat outside"),
            ("L33", 1320, 1370, .357, "did not propagate"),
            ("v18", 3500, 3650, 0, "recovery exceeded"),
            ("Gfuse", 3150, 3151, 2., "Gfuse outside"),
            ("Gin12", 100, 101, .2, "power reflection"),
            ("Gusb", 1300, 1400, 1., "energy imbalance"),
        ):
            with self.subTest(node=node, message=message):
                changed = dict(self.data)
                changed[node] = list(self.data[node])
                changed[node][2*start:2*end] = [value] * (2*(end-start))
                with self.assertRaisesRegex(ValueError, message):
                    tree.measure(changed, self.binding, self.params)


if __name__ == "__main__":
    unittest.main()
