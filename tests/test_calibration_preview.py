"""Offline calibration checks. Run the solver only for a trusted preview path."""
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import shutil
from subprocess import CompletedProcess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import check_preview as preview

PROFILE = dict(version="0.6.0", commands={"calibrate": "circuitcraft.calibration/1"},
               limits={"calibration_bytes": 6 * 2**20})


def divider(regression=False):
    """Ideal predictions and metrics from Ohm's law without calling a solver."""
    req = json.loads((ROOT/"examples/calibration/dc-divider.json").read_bytes())
    if regression:
        for p in req["validation"]["points"]:
            p["value"] = p["at"]/2
    data = json.dumps(req).encode()
    report = dict(format="circuitcraft.calibration/1", version=PROFILE["version"], analysis="dc",
                  matrix=dict(unknowns=4, backend="dense"), status="validation_regression" if regression else "pass",
                  input_sha256=sha256(data).hexdigest(), netlist_sha256=sha256(req["netlist"].encode()).hexdigest(),
                  source_kind="synthetic", hardware_verified=False, identifiable=True, at_bound=False,
                  validation_degraded=regression, parameter=dict(req["parameter"], nominal=10000, fitted=12000),
                  probe=req["probe"], tolerance=req["tolerance"])
    for role in ("fit", "validation"):
        bad = regression and role == "validation"
        rows = []
        for p in req[role]["points"]:
            v = p["at"] * 6/11
            rows.append(dict(p, baseline=p["at"]/2, prediction=v, residual=v-p["value"],
                             allowed=.0002+.001*p["value"], status="out_of_spec" if bad else "pass"))
        report[role] = dict(source=req[role]["source"], residuals=rows)
        for key, field in (("baseline", "baseline"), ("calibrated", "prediction")):
            count = len(rows)
            errors = [r[field]-r["value"] for r in rows]
            good = sum(abs(e)+r["uncertainty"] <= r["allowed"] for e, r in zip(errors, rows))
            report[role][key] = dict(points=count, passed=good, failed=count-good, uncertain=0,
                                     rmse=math.sqrt(sum(e*e for e in errors)/count))
    return data, report


class CalibrationPreview(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()
        self.root = self.work/"preview bundle"
        self.root.mkdir()

    def populate(self):
        shutil.copytree(ROOT/"examples/calibration", self.root/"calibration")
        for name in ("check_preview.py", "calibration_csv.py"):
            shutil.copyfile(ROOT/"tools"/name, self.root/name)

    def run_checks(self, doc=PROFILE):
        return preview.calibration_checks(self.root, "unused", self.work, doc)

    def test_legacy_package_with_either_feature_missing_is_accepted(self):
        with patch.object(preview.subprocess, "run") as run:
            self.assertEqual(self.run_checks(), {})
            self.populate()
            self.assertEqual(self.run_checks(dict(commands={})), {})
            run.assert_not_called()

    def test_advertised_packages_require_the_protocol_and_complete_examples(self):
        self.populate()
        with patch.object(preview.subprocess, "run") as run:
            for doc in (dict(PROFILE, commands={"calibrate": "wrong"}),
                        dict(PROFILE, limits=dict(calibration_bytes=42))):
                with self.assertRaisesRegex(ValueError, "protocol"):
                    self.run_checks(doc)
            for path in (self.root/"calibration").iterdir():
                content = path.read_bytes()
                path.unlink()
                with self.assertRaisesRegex(ValueError, path.name):
                    self.run_checks()
                path.write_bytes(content)
            run.assert_not_called()

    def test_calibration_status_and_exit_code_are_bound(self):
        for status, code in [("pass", 0), ("validation_regression", 2), ("out_of_spec", 2)]:
            out = json.dumps(dict(status=status)).encode()
            for actual in [0, 1, 2]:
                with patch.object(preview.subprocess, "run", return_value=CompletedProcess([], actual, out, b"")):
                    if actual != code:
                        with self.assertRaises(ValueError):
                            preview.invoke("cli", self.work, ["calibrate", "-"])
                    else:
                        self.assertEqual(preview.invoke("cli", self.work, ["calibrate", "-"])["status"], status)
                    if actual == 2:
                        with self.assertRaises(ValueError):
                            preview.invoke("cli", self.work, ["solve", "-"])

    def test_ideal_divider_recovers_value_and_reports_held_out_regression(self):
        for bad in (False, True):
            raw, report = divider(bad)
            with patch.object(preview, "invoke", return_value=report):
                case = preview._calibrate("cli", self.work, "0.6.0", "dc-divider", raw, regression=bad)
            self.assertEqual(case["fitted"], 12000)
            self.assertEqual(case["validation_failed"], 5 if bad else 0)
            self.assertEqual(case["status"], "validation_regression" if bad else "pass")
            self.assertIs(case["hardware_verified"], False)

    def test_rejects_tampered_provenance_parameters_waveforms_and_metrics(self):
        for keys, wrong in [
            (["format"], "obsolete"), (["input_sha256"], "old"), (["netlist_sha256"], "old"),
            (["version"], "0.5.9"), (["source_kind"], "measured"), (["hardware_verified"], 0),
            (["validation_degraded"], True), (["at_bound"], True), (["identifiable"], False),
            (["parameter", "fitted"], 10e3), (["parameter", "unit"], "H"),
            (["probe", "axis_unit"], "s"), (["fit", "source", "id"], "unrelated"),
            (["validation", "residuals", 1, "prediction"], 0),
            (["fit", "residuals", 1, "at"], True), (["fit", "residuals", 0, "baseline"], .2),
            (["validation", "residuals", 0, "residual"], None), (["fit", "residuals", 1, "allowed"], 100),
            (["validation", "baseline", "rmse"], 0), (["validation", "calibrated", "failed"], False),
            (["fit", "calibrated", "passed"], 6),
        ]:
            raw, report = divider()
            item = report
            for key in keys[:-1]:
                item = item[key]
            item[keys[-1]] = wrong
            with self.subTest(keys=keys), patch.object(preview, "invoke", return_value=report), self.assertRaises(ValueError):
                preview._calibrate("cli", self.work, "0.6.0", "dc-divider", raw)

    def test_analytical_inputs_cannot_claim_measurements(self):
        raw, _ = divider()
        req = json.loads(raw)
        req["fit"]["source"]["kind"] = "measured"
        with patch.object(preview, "invoke") as run, self.assertRaisesRegex(ValueError, "synthetic"):
            preview._calibrate("cli", self.work, "0.6.0", "dc-divider", json.dumps(req).encode())
        run.assert_not_called()

    def test_real_csv_converter_and_held_out_mutation(self):
        self.populate()
        with patch.object(preview, "_calibrate", return_value=dict(fitted=12000)) as run:
            cases = self.run_checks()
        self.assertEqual(set(cases), {"dc-divider", "ac-inductor", "rc-step", "rc-csv", "validation_regression"})
        self.assertEqual(run.call_count, 5)
        converted = json.loads(run.call_args_list[3].args[4])
        for role in ("fit", "validation"):
            source = converted[role]["source"]
            self.assertEqual(source["kind"], "synthetic")
            raw = (self.root/f"calibration/rc-{role}.csv").read_bytes()
            self.assertEqual(source["artifact_sha256"], sha256(raw).hexdigest())
        original, negative = [json.loads(run.call_args_list[i].args[4]) for i in (0, 4)]
        self.assertEqual(original["fit"], negative["fit"])
        self.assertNotEqual(original["validation"], negative["validation"])
        self.assertIs(run.call_args.kwargs["regression"], True)

    def test_wrong_csv_scaling_fails_before_calibration(self):
        self.populate()
        fit = self.root/"calibration/rc-fit.csv"
        fit.write_bytes(fit.read_bytes().replace(b"at[ms]", b"at[s]"))
        with patch.object(preview, "_calibrate") as run, self.assertRaisesRegex(ValueError, "CSV"):
            self.run_checks()
        self.assertEqual(run.call_count, 3)


@unittest.skipUnless(os.environ.get("CIRCUITCRAFT_TEST_PREVIEW"), "set CIRCUITCRAFT_TEST_PREVIEW to a trusted package")
class NativeCalibration(unittest.TestCase):
    def test_shipped_calibration_and_regression(self):
        root = Path(os.environ["CIRCUITCRAFT_TEST_PREVIEW"]).resolve()
        _, _, cli, _, _ = preview.layout(root)
        with TemporaryDirectory() as tmp:
            doc = preview.invoke(cli, tmp, ["--capabilities"])
            cases = preview.calibration_checks(root, cli, tmp, doc)
        self.assertEqual(len(cases), 5)
        self.assertEqual([k for k, row in cases.items() if row["status"] != "pass"], ["validation_regression"])
        self.assertEqual(cases["validation_regression"]["validation_failed"], 5)
        self.assertAlmostEqual(cases["rc-csv"]["fitted"], cases["rc-step"]["fitted"], delta=1e-11)


if __name__ == "__main__":
    unittest.main()
