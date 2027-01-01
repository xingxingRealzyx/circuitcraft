"""Verify staging rules without executing fabricated Windows binaries."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "release"))
import preview


def executable():
    header = b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0\x64\x86"
    return (header + b"circuitcraft.capabilities/1\0verify\0circuitcraft.verification/1\0"
            b"calibrate\0circuitcraft.calibration/1\0")


class BundlePreviewTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.package = root / "preview"
        self.package.mkdir()
        self.source = root / "circuitcraft.exe"
        self.dest = self.package / "bin/circuitcraft.exe"

    def test_calibration_bundle_works_without_source_checkout(self):
        preview.calibration(self.package)
        shutil.copyfile(ROOT / "tools/check_preview.py", self.package / "check_preview.py")
        files = preview.manager.inventory(self.package)
        names = {"dc-divider.json", "ac-inductor.json", "rc-step.json", "rc-template.json",
                 "rc-fit.csv", "rc-validation.csv"}
        self.assertEqual(set(files), {"check_preview.py", "calibration_csv.py"} |
                         {"calibration/"+name for name in names})
        for name in names:
            self.assertEqual(files["calibration/"+name],
                             preview.manager.digest(ROOT / "examples/calibration" / name))
        output = self.package.parent / "request.json"
        subprocess.run([sys.executable, "-B", "calibration_csv.py", "--kind", "synthetic",
                        "--template", "calibration/rc-template.json", "--fit", "calibration/rc-fit.csv",
                        "--validation", "calibration/rc-validation.csv", "--out", output],
                       cwd=self.package, check=True, timeout=20)
        request = preview.manager.decode(output.read_bytes())
        self.assertEqual(request["parameter"]["reference"], "C1")
        for key in ("fit", "validation"):
            self.assertEqual(request[key]["source"]["artifact_sha256"], files["calibration/rc-"+key+".csv"])
        self.assertEqual(preview.manager.inventory(self.package), files)

    def test_cargo_hard_links_allowed_only_before_staging(self):
        self.source.write_bytes(executable())
        linked = self.source.with_suffix(".deps")
        os.link(self.source, linked)
        self.assertGreater(self.source.stat().st_nlink, 1)
        preview.stage_pe(self.source, self.dest, solver=True)
        self.assertEqual(self.dest.read_bytes(), executable())
        self.assertFalse(self.dest.samefile(self.source))
        self.assertIn("bin/circuitcraft.exe", preview.manager.inventory(self.package))
        os.link(self.dest, self.source.with_suffix(".link"))
        with self.assertRaisesRegex(ValueError, "without links"):
            preview.manager.inventory(self.package)

    def test_reject_symbolic_build_outputs(self):
        real = self.source.with_suffix(".real")
        real.write_bytes(executable())
        try:
            self.source.symlink_to(real)
        except OSError as exc:
            self.skipTest(str(exc))
        with self.assertRaises(ValueError):
            preview.stage_pe(self.source, self.dest, solver=True)
        self.assertFalse(self.dest.exists())

    def test_cross_solver_must_have_both_current_formats_and_amd64_header(self):
        for old in (b"circuitcraft.verification/1", b"circuitcraft.calibration/1", b"MZ", b"PE\0\0\x64\x86"):
            with self.subTest(old=old):
                self.source.write_bytes(executable().replace(old, old+b"0" if old.endswith(b"/1") else b"bad"))
                with self.assertRaises(ValueError):
                    preview.stage_pe(self.source, self.dest, solver=True)
                self.dest.unlink(missing_ok=True)

    def test_native_capabilities_require_matching_names_and_formats(self):
        profile = dict(product="circuitcraft", version="0.6.0", format="circuitcraft.capabilities/1",
                       commands=dict(preview.manager.PROTOCOLS, verify="circuitcraft.verification/1",
                                     calibrate="circuitcraft.calibration/1"),
                       matrix=["dense", "auto", "sparse"], analysis=["op", "ac", "tran", "dc", "noise"],
                       limits=dict(netlist_bytes=2**21, request_bytes=6*2**20, dense_unknowns=256,
                                   max_unknowns=32768, max_points=100000))
        with patch.object(preview.manager, "command") as command:
            command.return_value = json.dumps(profile).encode()
            preview.solver_protocol(self.dest, self.package, "0.6.0")
            command.assert_called_once_with([self.dest, "--capabilities"], self.package)
            for name in ("calibrate", "verify"):
                original = profile["commands"].pop(name)
                for missing in (True, False):
                    if not missing:
                        profile["commands"][name] = original + "0"
                    command.return_value = json.dumps(profile).encode()
                    with self.subTest(name=name, missing=missing), self.assertRaises(ValueError):
                        preview.solver_protocol(self.dest, self.package, "0.6.0")
                profile["commands"][name] = original
