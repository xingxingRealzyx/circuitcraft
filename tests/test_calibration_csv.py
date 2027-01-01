import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from calibration_csv import convert, dataset

EXAMPLE = ROOT / "examples/calibration"


class CalibrationInputs(unittest.TestCase):
    def request(self, kind="synthetic", instrument=None):
        return convert(EXAMPLE/"rc-template.json", EXAMPLE/"rc-fit.csv",
                       EXAMPLE/"rc-validation.csv", kind, instrument)

    def test_scale_and_bind_both_inputs(self):
        request = self.request()
        expected = json.loads((EXAMPLE/"rc-step.json").read_text())
        for role in ("fit", "validation"):
            self.assertEqual(request[role]["source"]["kind"], "synthetic")
            self.assertEqual(request[role]["source"]["artifact_sha256"],
                             hashlib.sha256((EXAMPLE/f"rc-{role}.csv").read_bytes()).hexdigest())
            for point, original in zip(request[role]["points"], expected[role]["points"]):
                for key in point:
                    self.assertAlmostEqual(point[key], original[key], places=12)

    def test_metadata_does_not_default_to_measurement(self):
        for kind, instrument in (("synthetic", "Scope"), ("measured", None), ("measured", " ")):
            with self.assertRaises(ValueError):
                self.request(kind, instrument)
        self.assertEqual(self.request("measured", "Scope")["validation"]["source"]["instrument"], "Scope")

    def test_invalid_records_and_overlap(self):
        probe = dict(axis_unit="s", unit="V")
        with tempfile.TemporaryDirectory() as tmp:
            second = Path(tmp)/"copy.csv"
            for token in ("", "nan", "-1", "1e999", "1e-999", "'20", "1,2"):
                second.write_text(f"at[ms],value[V],uncertainty[uV]\n0,1,1\n1,1,{token}\n2,1,1\n")
                with self.assertRaises(ValueError):
                    dataset(second, probe, "measured", "Demo")
            for header in ("at[Hz],value[V],uncertainty[V]", "t,y,error", "at[s],value[A],uncertainty[V]"):
                second.write_text(header+"\n0,1,1\n1,2,1\n2,3,1\n")
                with self.assertRaises(ValueError):
                    dataset(second, probe, "synthetic", None)
            second.write_text("at[ms],value[V],uncertainty[uV]\n0.1,2,1\n1,3,1\n2,4,1\n")
            with self.assertRaisesRegex(ValueError, "overlapping"):
                convert(EXAMPLE/"rc-template.json", EXAMPLE/"rc-fit.csv", second, "synthetic")


if __name__ == "__main__":
    unittest.main()
