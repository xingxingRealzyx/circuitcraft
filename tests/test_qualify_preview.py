"""The release gate must distinguish design limits, coverage and tool failures."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import qualify_preview as gate


def examples():
    rows = []
    for command, names in gate.preview.EXAMPLES.items():
        for name in names:
            row = dict(name=name, command=command)
            if command == "solve":
                full = {"orion-reset.cir", "comparator.cir", "acquisition.cir"}
                row["verification"] = dict(status="pass" if name in full else "partial")
            rows.append(row)
    control = {name: dict(hardware_verified=False, source_kind="synthetic",
                          status="validation_regression" if name == "validation_regression" else "pass")
               for name in gate.CALIBRATIONS | {"validation_regression", "rc-csv"}}
    return dict(solver_sha256="solver", verification_supported=True, calibration_supported=True,
                passed=16, examples=rows, calibration=control, out_of_spec=["buck.json"],
                studies_with_failed_runs=["hot-switch.json", "matched-divider.json"])


class Qualification(TestCase):
    def test_no_silent_downgrade_or_missing_design_limit(self):
        doc = examples()
        self.assertEqual(gate.examples(doc, "solver")["examples"], 16)
        for change in [dict(verification_supported=False), dict(calibration_supported=False),
                       dict(solver_sha256="replacement"), dict(out_of_spec=[]), dict(calibration={}),
                       dict(studies_with_failed_runs=[]), dict(examples=doc["examples"][:-1]),
                       dict(examples=doc["examples"][:-1] + [doc["examples"][-2]])]:
            with self.subTest(change=next(iter(change))), self.assertRaises(ValueError):
                gate.examples(doc | change, "solver")

    def test_no_falsely_complete_checks(self):
        doc = examples()
        doc["examples"][1]["verification"]["status"] = "pass"
        with self.assertRaises(ValueError):
            gate.examples(doc, "solver")
        for change in [dict(status="pass"), dict(source_kind="measured"), dict(hardware_verified=True)]:
            doc = examples()
            doc["calibration"]["validation_regression"].update(change)
            with self.assertRaises(ValueError):
                gate.examples(doc, "solver")

    def test_incomplete_or_failed_reference(self):
        checks = [dict(passed=True, samples=2), dict(passed=True, samples=3)]
        self.assertEqual(gate.samples(checks, 2, 5)["samples"], 5)
        for bad in [checks[:1], checks + checks, [checks[0], dict(passed=False, samples=3)],
                    [checks[0], dict(passed=True, samples=4)]]:
            with self.assertRaises(ValueError):
                gate.samples(bad, 2, 5)

    def test_duplicate_probes_cannot_replace_missing_measurements(self):
        voltage = dict(example="mos-body-n.cir", kind="op", node="out", limit_v=1e-6, max_abs_error_v=0)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            gate.analog_probes([voltage, voltage])
        current = dict(kind="op", signal="Q1", unit="A", limit=2e-7, max_abs_error=0)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            gate.semiconductor_probes("bjt-early", [current, current])
        with self.assertRaisesRegex(ValueError, "missing"):
            gate.semiconductor_probes("bjt-early", [current])

    def test_missing_sparse_noise_part_and_duplicate_tone(self):
        errors = dict(output_spectrum=0, input_spectrum=0, gain=0, output_rms=0, input_rms_quadrature=0)
        row = dict(errors=errors, source_rms_errors={"R1.thermal": 0, "R2.thermal": 0})
        self.assertEqual(gate.noise_sources("rc-divider", dict(dense=row, sparse=row)), 2)
        with self.assertRaisesRegex(ValueError, "noise"):
            gate.noise_sources("rc-divider", dict(dense=row, sparse=dict(row, source_rms_errors={})))
        doc = dict(matched=983, independent=522, identical_transients=288, matrix="auto",
                   binary_sha256="b", two_tone_reference=[dict(frequency_hz=900)] * 8)
        with self.assertRaisesRegex(ValueError, "two-tone"):
            gate.validate("signal", doc, "b", "reference")

    def test_reference_is_explicit(self):
        for ref, expected in [(None, 3), ("ng", 9)]:
            suites = list(gate.suites("solver", ref))
            self.assertEqual(len(suites), expected)
            self.assertEqual(len({name for name, _, _ in suites}), expected)
            for name, _, args in suites:
                self.assertIn("solver", args)
                self.assertEqual("--ngspice" in args, bool(ref) and not name.startswith("advanced-"))
        doc = dict(matched=983, independent=522, identical_transients=288, matrix="auto", binary_sha256="b")
        self.assertEqual(gate.validate("signal", doc, "b", None)["reference_tones"], 0)
        with self.assertRaises(ValueError):
            gate.validate("signal", doc, "b", "reference")

    def test_numerical_control_cannot_pass_or_use_a_different_result(self):
        key = gate.sha256(gate.PRECISION).hexdigest()
        solution = (dict(input_sha256=key), "result")
        control = dict(status="fail", result_sha256="result", input_sha256=key, violations=2,
                       format="circuitcraft.verification/1", analyses=[dict(checks=[dict(id="kcl", violations=2)])])
        for change in [dict(status="pass"), dict(violations=0), dict(result_sha256="old"),
                       dict(input_sha256="changed"), dict(analyses=[dict(checks=[])])]:
            with patch.object(gate.preview, "invoke", side_effect=[solution, control | change]), \
                    self.assertRaises(ValueError):
                gate.negative_control("unused")

    def test_report_survives_error_and_is_not_overwritten(self):
        with TemporaryDirectory() as d:
            root, out = Path(d) / "package", Path(d) / "out"
            root.mkdir()
            with self.assertRaises(ValueError):
                gate.qualify(root, root / "inside")
            with self.assertRaises(OSError):
                gate.qualify(root, out)
            data = json.loads((out / "summary.json").read_bytes())
            self.assertEqual((data["status"], data["failed_stage"], data["external_reference"]),
                             ("fail", "package", "not_run"))
            with self.assertRaises(FileExistsError):
                gate.qualify(root, out)

    def test_manifest_rechecked_after_all_suites(self):
        with TemporaryDirectory() as d:
            root, out = Path(d) / "package", Path(d) / "out"
            root.mkdir()
            binary = root / "solver"
            binary.write_bytes(b"solver")
            fixture = examples() | dict(solver_sha256=gate.manager.digest(binary))
            with patch.object(gate.manager, "inspect_package",
                              side_effect=[("1", "pin"), ValueError("changed")]) as inspect, \
                    patch.object(gate.manager, "verify", return_value=dict(cli=str(binary), reset_v=3.2)), \
                    patch.object(gate.manager, "host", return_value="local"), \
                    patch.object(gate.preview, "check", return_value=fixture), \
                    patch.object(gate, "negative_control", return_value=dict(violations=2)), \
                    patch.object(gate, "suites", return_value=[]), self.assertRaisesRegex(ValueError, "changed"):
                gate.qualify(root, out)
            inspect.assert_called_with(root.resolve(), "1", "pin")
            doc = json.loads((out / "summary.json").read_bytes())
            self.assertEqual(doc["failed_stage"], "integrity")
            self.assertEqual(doc["reports"]["examples"], gate.manager.digest(out / "examples.json"))
