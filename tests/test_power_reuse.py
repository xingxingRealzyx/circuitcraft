"""Reuse only complete, matching primary records. Never trust a cached verdict."""
from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import check_power_vendors as batch


class Reuse(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.bins = dict(bin="a"*64, ngspice="b"*64, sdk="c"*64)
        self.old = self.base / "first"
        self.out = self.base / "next"
        self.out.mkdir()
        self.args = SimpleNamespace(case=None, reuse=[self.old], replay=None, out=self.out,
                                    library=None, sdk=None, vendor_dir=None, bin=None,
                                    jobs=2, timeout=5, check_only=False, ngspice=None)
        self.identity = dict(pin={}, applications_sha256="apps", reference_deck_sha256=batch.prior.sha(b"deck"),
                             circuitcraft_sha256=self.bins["bin"], reference="ngspice-47")
        self.first = self.run_report(self.old, ["ldo", "switch", "buck"], legacy=True)

    def run_report(self, root, keys, legacy=False):
        root.mkdir()
        records = {}
        for key in keys:
            directory = root / key
            directory.mkdir()
            for name in ("native.json", "fine.json"):
                batch.dump(directory / name, dict(voltages_v=dict(out=[0.])))
            (directory / "reference.raw").write_bytes(b"reference")
            digests = {p.name: batch.ref.digest(p) for p in directory.iterdir()}
            receipt = dict(identity=self.identity, artifacts=digests, ngspice_sha256=self.bins["ngspice"])
            batch.dump(directory / "identity.json", receipt)
            records[key] = dict(status="PASS", **receipt)
            if legacy:
                del records[key]["ngspice_sha256"]
        if legacy:
            records["tps62162"] = dict(status="PASS", source="archived_schematic_waveforms")
        count = len(records)
        summary = dict(outcomes=dict(PASS=count), full_circuit_verified=count,
                       verified_applications={"app-" + key: key for key in records})
        report = dict(format="circuitcraft.power-vendors/1", binaries=self.bins, cases=records, summary=summary)
        path = root / ("report-initial.json" if legacy else "report.json")
        batch.dump(path, report)
        return path

    def solve(self, key="ldo", *, verdict="PASS"):
        args = self.args
        _, records = batch.plan(args, self.bins)
        with patch.object(batch, "bind", return_value=({}, "ports", b"model")), \
                patch.object(batch, "fixtures", return_value=(b"deck", {})), \
                patch.object(batch, "preflight", return_value=(b"native", {})), \
                patch.object(batch, "measure", return_value={}), \
                patch.object(batch.metrics, "analyze", return_value={}), \
                patch.object(batch, "compare_runs", return_value=dict(status=verdict)) as compare, \
                patch.object(batch.ref, "run_solver", side_effect=AssertionError("unexpected external solve")), \
                patch.object(batch.native, "invoke", side_effect=AssertionError("unexpected native solve")):
            result = batch.solve_case(args, key, {}, {}, "apps", self.bins, records.get(key))
            compare.assert_called_once()
            return result

    def test_legacy_replay_uses_canonical_order_and_no_reuse_marker(self):
        self.args.replay, self.args.reuse = self.old, []
        keys, _ = batch.plan(self.args, self.bins)
        self.assertEqual(keys, ["buck", "ldo", "switch"])
        self.assertNotIn("source", self.solve())
        self.assertFalse(list(self.out.iterdir()))
        self.first.unlink()  # Receipt-only archives retain explicit --case support.
        self.args.case = ["buck"]
        self.assertEqual(self.solve("buck")["status"], "PASS")

    def test_disjoint_sources_leave_new_cases_to_solve(self):
        self.args.reuse = [self.base / "a", self.base / "b"]
        self.run_report(self.args.reuse[0], ["ldo"])
        self.run_report(self.args.reuse[1], ["buck"])
        keys, records = batch.plan(self.args, self.bins)
        self.assertEqual(tuple(keys), tuple(batch.CASES))
        self.assertEqual(list(records), ["ldo", "buck"])
        self.args.case = ["buck", "ldo", "switch"]
        self.assertEqual(batch.plan(self.args, self.bins)[0], self.args.case)
        self.args.reuse.append(self.old)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            batch.plan(self.args, self.bins)

    def test_copy_is_independent_and_previous_pass_can_fail(self):
        (self.old / "ldo/vendor.lib").write_text("private")
        result = self.solve(verdict="FAIL")
        self.assertEqual(result["source"], "reused_waveforms")
        self.assertEqual(result["status"], "FAIL")
        self.assertNotIn(str(self.old), json.dumps(result))
        dest = self.out / "ldo"
        self.assertEqual({p.name for p in dest.iterdir()}, {"identity.json", *result["artifacts"]})
        for p in dest.iterdir():
            self.assertFalse(p.is_symlink() or p.samefile(self.old / "ldo" / p.name))
        (self.old / "ldo/reference.raw").write_bytes(b"changed")
        self.args.replay, self.args.reuse, self.args.case = self.out, [], ["ldo"]
        self.assertEqual(self.solve()["artifacts"], result["artifacts"])

    def test_reject_missing_damage_and_symlinks_without_fallback(self):
        directory = self.old / "ldo"
        for name in ["identity.json", "native.json", "fine.json", "reference.raw"]:
            with self.subTest(name=name):
                path = directory / name
                saved = path.rename(self.base / name)
                with self.assertRaises(ValueError):
                    self.solve()
                path.symlink_to(saved)
                with self.assertRaises(ValueError):
                    self.solve()
                path.unlink()
                path.write_bytes(saved.read_bytes() + b" " if name != "identity.json" else b"{}")
                with self.assertRaises(ValueError):
                    self.solve()
                saved.replace(path)
                self.assertFalse((self.out / "ldo").exists())

    def test_receipt_and_report_must_both_match(self):
        path = self.old / "ldo/identity.json"
        receipt = json.loads(path.read_bytes())
        changes = [dict(ngspice_sha256="1"*64), dict(identity={"changed": 1}),
                   dict(artifacts=dict(receipt["artifacts"], **{"reference.raw": "2"*64}))]
        for change in changes:
            path.write_text(json.dumps(dict(receipt, **change)))
            with self.assertRaises(ValueError):
                self.solve()
        path.write_text(json.dumps(receipt))
        for name in ("bin", "ngspice"):
            with self.assertRaisesRegex(ValueError, "solver mismatch"):
                batch.plan(self.args, dict(self.bins, **{name: "e"*64}))

    def test_reject_undeclared_partial_or_missing_run_reports(self):
        (self.old / "buck").rename(self.base / "removed")
        with self.assertRaises(ValueError):
            self.solve("buck")
        report = json.loads(self.first.read_bytes())
        del report["cases"]["buck"]
        self.first.write_text(json.dumps(report))
        with self.assertRaisesRegex(ValueError, "coverage"):
            batch.plan(self.args, self.bins)
        self.first.unlink()
        with self.assertRaisesRegex(ValueError, "original run report"):
            batch.plan(self.args, self.bins)

    def test_cli_reuse_requires_external_engine(self):
        argv = ["check", "--bin", ".", "--library", ".", "--sdk", ".", "--vendor-dir", ".",
                "--out", ".", "--reuse", "."]
        for cmd in (["--check-only"], ["--replay", "."]):
            with patch.object(sys, "argv", argv + cmd), redirect_stderr(StringIO()) as error:
                with self.assertRaises(SystemExit):
                    batch.main()
                self.assertIn("--reuse requires --ngspice", error.getvalue())


if __name__ == "__main__":
    unittest.main()
