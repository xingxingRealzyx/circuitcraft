"""Check archive publication and stale-input protection on a small local fixture."""

import contextlib
import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from . import package_routes as export


class PackageTests(unittest.TestCase):
    def test_round_trip_and_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "final").mkdir()
            data = b"link to PCBCraft"
            sha = hashlib.sha256(data).hexdigest()
            files = {name: (data, sha) for name in ("README.md", "assembly.csv", "final/ROUTED.md")}
            with (
                patch.object(export, "assemble", return_value=files),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                path = export.package(root)
                self.assertEqual((root / "final" / "ROUTED.md").read_bytes(), data)
                expected = hashlib.sha256(path.read_bytes()).hexdigest()
                self.assertTrue(path.with_suffix(".zip.sha256").read_text().startswith(expected))
                with ZipFile(path) as archive:
                    self.assertEqual(archive.read(export.NAME + "/final/ROUTED.md"), data)
                files["README.md"] = (b"unexpected", sha)
                with self.assertRaisesRegex(ValueError, "Input changed"):
                    export.package(root)
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), expected)
