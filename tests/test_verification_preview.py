"""Offline regression must reject incomplete or misattributed numerical evidence."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from check_preview import invoke, verification_summary
from check_closed_loop import audit_solution


def evidence():
    meta = dict(version="0.6.0", matrix=dict(unknowns=3, backend="dense"), input_sha256="a"*64)
    result = dict(**meta, analyses=[dict(kind="tran", time_s=[0., 1.], voltages_v={"out": [1., 1.]},
                                        currents_a={"V1": [0., 0.], "C1": [0., 0.]})])
    checks = []
    for name, count in (("kcl", 2), ("constitutive_voltage", 2), ("constitutive_current", 1),
                        ("refined_charge", 1), ("backend_current", 4), ("backend_voltage", 2),
                        ("refinement_current", 4), ("refinement_voltage", 2)):
        worst = dict(sample=0, at=0., probe="out", absolute_error=0., allowed_error=1e-7, ratio=0.)
        checks.append(dict(id=name, status="pass", checked=count, skipped=0, violations=0,
                           max_absolute_error=0., worst=worst))
    audit = dict(kind="tran", axis_unit="s", diagnostics=[], checks=checks, status="pass", index=0, samples=2)
    report = dict(**meta, format="circuitcraft.verification/1", result_sha256="b"*64,
                  comparison_backend="sparse", status="pass", checked=18, skipped=0, violations=0,
                  analyses=[audit])
    return report, result


class Verification(unittest.TestCase):
    def test_closed_loop_needs_both_interval_checks_and_a_matching_solution(self):
        doc, solution = evidence()
        with self.assertRaises(ValueError):
            audit_solution(solution, "b"*64, doc, 0)
        rows = doc["analyses"][0]["checks"]
        rows.append(dict(rows[3], id="refined_flux"))
        solution["analyses"][0]["currents_a"].update(C2=[0., 0.], Cint=[0., 0.], L1=[0., 0.])
        for row in rows:
            if row["id"] in {"backend_current", "refinement_current"}:
                row["checked"] = 10
        rows[1]["checked"] = 7
        doc["checked"] = 36
        # Correct total, but two missing capacitor intervals attributed to voltage laws.
        with self.assertRaisesRegex(ValueError, "wrong interval count"):
            audit_solution(solution, "b"*64, doc, 0)
        rows[1]["checked"] -= 2
        rows[3]["checked"] += 2
        self.assertEqual(audit_solution(solution, "b"*64, doc, 0), "PASS")
        with self.assertRaises(ValueError):
            audit_solution(solution, "x"*64, doc, 0)
        rows[-1].update(status="not_checked", skipped=1, checked=0, worst=None,
                        reasons={"insufficient quadrature resolution": 1})
        doc["analyses"][0]["status"] = "partial"
        doc.update(checked=35, skipped=1, status="partial")
        self.assertEqual(audit_solution(solution, "b"*64, doc, 0), "HOLD")
        rows[0].update(status="fail", violations=1)
        doc.update(violations=1, status="fail")
        doc["analyses"][0]["status"] = "fail"
        with self.assertRaises(ValueError):
            audit_solution(solution, "b"*64, doc, 0)
        self.assertEqual(audit_solution(solution, "b"*64, doc, 2), "FAIL")

    def test_hash_is_of_wire_bytes_before_any_reformatting(self):
        wire = b'{"value":1e-7}'
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, wire+b"\r\n", b"")):
            result, digest = invoke("cli", None, ["solve", "-"], with_digest=True)
        self.assertEqual(result["value"], 1e-7)
        self.assertEqual(digest, sha256(wire).hexdigest())

    def test_same_deck_but_different_output_or_mode(self):
        audit, result = evidence()
        self.assertEqual(verification_summary(audit, result, "b"*64)["checked"], 18)
        with self.assertRaises(ValueError):
            verification_summary(audit, result, "c"*64)
        for field, value in (("comparison_backend", "dense"), ("violations", False),
                             ("version", "0.5.0"), ("input_sha256", "d"*64)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                verification_summary(dict(audit, **{field: value}), result, "b"*64)

    def test_incomplete_coverage_even_when_totals_agree(self):
        audit, result = evidence()
        for i in range(len(audit["analyses"][0]["checks"])):
            altered = deepcopy(audit)
            checks = altered["analyses"][0]["checks"]
            altered["checked"] -= 1
            if checks[i]["checked"] == 1:
                del checks[i]
            else:
                checks[i]["checked"] -= 1
            with self.subTest(check=i), self.assertRaises(ValueError):
                verification_summary(altered, result, "b"*64)

    def test_bad_position_error_or_reasons(self):
        audit, result = evidence()
        check = audit["analyses"][0]["checks"][0]
        for key, val in (("at", .1), ("sample", False), ("ratio", .1), ("allowed_error", 0.)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                old = check["worst"][key]
                check["worst"][key] = val
                try:
                    verification_summary(audit, result, "b"*64)
                finally:
                    check["worst"][key] = old
        check["reasons"] = {"hidden": 1}
        with self.assertRaises(ValueError):
            verification_summary(audit, result, "b"*64)

    def test_exit_two_preserves_failing_probe(self):
        report, result = evidence()
        report["status"] = "fail"
        report["analyses"][0]["checks"][0]["violations"] = 1
        for code in (0, 2):
            completed = subprocess.CompletedProcess([], code, json.dumps(report).encode(), b"")
            message = "inconsistent" if code == 0 else "kcl at out sample 0"
            with patch("subprocess.run", return_value=completed), self.assertRaisesRegex(ValueError, message):
                verification_summary(invoke("cli", None, ["verify", "-"]), result, "b"*64)


if __name__ == "__main__":
    unittest.main()
