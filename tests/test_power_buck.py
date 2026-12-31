"""Offline checks for the generic switching buck. No licensed model inputs."""
from array import array
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import power_buck as buck


def fixture():
    """Independent piecewise linear trace with a 400 kHz carrier and two load steps."""
    columns = {key: array("d") for key in ("time", "in", "out", "fb", "sw", "L1")}
    for i in range(71001):
        phase = (i % 25) / 25
        ramp = max(0., min(1., (i-1000)/50000))
        out = ramp * (3.281 + .0018*math.sin(2*math.pi*phase))
        out += .1*max(0., 1.-abs(i-56500)/500)
        out -= .1*max(0., 1.-abs(i-64000)/500)
        current = ramp*(.795 + .24*(4*abs(phase-.5)-1)) - (.4 if 56000 <= i < 63500 else 0.)
        row = (i*1e-7, min(8., .008*i), out, out*22.2/122.2, 8. if phase < .44 else 0., current)
        for column, sample in zip(columns.values(), row):
            column.append(sample)
    return columns


class Buck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.columns = fixture()

    def test_feedback_and_switching_on_each_load_plateau(self):
        case = buck.CASES["buck_proxy"]
        self.assertEqual(case["basis"], "engineering")
        self.assertEqual(case["ports"], "boot nc5 0 sw in fb")
        self.assertEqual(len(case["passives"]), 14)
        self.assertNotIn("model_sha256", case)
        result = buck.measure("buck_proxy", self.columns)
        self.assertEqual(result["status"], "PASS", result["criteria"])
        for phase, expected in (("nominal", .795), ("lighter", .395), ("restored", .795)):
            w = result["windows"][phase]
            self.assertEqual(w["rises"], 60)
            self.assertAlmostEqual(w["mean_a"], expected, delta=.001)
            self.assertAlmostEqual(w["ripple_v"], .0036, delta=.00005)
            self.assertGreater(w["rms_a"], expected)

    def test_clip_and_integrate_adaptive_steps(self):
        # A linear ramp with a cluster near zero would bias a sample mean.
        ramp = [0., .01, .02, .05, .1, 1.]
        data = {name: ramp for name in self.columns}
        result = buck._window(data, 25_000, 925_000)
        self.assertAlmostEqual(result["mean_v"], .475)
        self.assertAlmostEqual(result["ripple_a"], .9)
        self.assertAlmostEqual(result["rms_a"], math.sqrt((.925**3 - .025**3) / 2.7))

    def test_failed_physical_criteria_are_identifiable(self):
        for name, start, end, value, criterion in (
            ("out", 0, 1, 3., "soft_start"),
            ("out", 56500, 56501, 3.5, "transient"),
            ("out", 56000, 57000, 3.28, "load_response"),
            ("sw", 54000, 55501, 4., "nominal_switching"),
            ("L1", 61500, 63001, .395, "lighter_ripple"),
            ("L1", 60000, 60001, 2., "inductor"),
            ("fb", 69500, 71001, .5, "restored_regulation"),
        ):
            with self.subTest(check=criterion):
                trace = dict(self.columns)
                trace[name] = trace[name][:]
                trace[name][start:end] = array("d", [value]) * (end-start)
                result = buck.measure("buck_proxy", trace)
                self.assertEqual(result["status"], "FAIL")
                self.assertFalse(result["criteria"][criterion])

    def test_missing_nonfinite_and_sparse_data_are_rejected(self):
        for name, data in (("fb", []), ("sw", [math.nan]*71001), ("time", self.columns["time"][:-1])):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "trace"):
                buck.measure("buck_proxy", dict(self.columns, **{name: data}))
        with self.assertRaisesRegex(ValueError, "trace"):
            buck.measure("buck_proxy", {name: v[::2] for name, v in self.columns.items()})
        with self.assertRaisesRegex(ValueError, "probes"):
            buck.measure("buck_proxy", {"time": self.columns["time"]})
        with self.assertRaisesRegex(ValueError, "fixture"):
            buck.measure("unknown", self.columns)


if __name__ == "__main__":
    unittest.main()
