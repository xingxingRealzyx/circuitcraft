"""Exercise the four-layer router on small boards without using library snapshots."""

import contextlib
import hashlib
import io
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from . import package_four, package_routes
from .check_routes import ready_cards

CXX = shutil.which("clang++") or shutil.which("g++")


@unittest.skipUnless(CXX, "requires C++17")
class FourRouter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.router = Path(folder.name) / "four"
        subprocess.run(
            [
                CXX,
                "-std=c++17",
                "-O1",
                Path(__file__).with_name("four_route.cpp"),
                "-o",
                cls.router,
            ],
            check=True,
        )

    def run_route(self, *rows):
        return subprocess.run(
            [self.router, "32", "40", "42000"],
            input="\n".join(rows) + "\n",
            capture_output=True,
            text=True,
            timeout=20,
        )

    def test_surface_transitions_and_power(self):
        run = self.run_route(
            "pad 1 DATA U1-1 2000000 4000000 0 450000 500000",
            "pad 1 DATA U2-2 9000000 4000000 1 450000 500000",
            "pad -1 - J1-1 5500000 4000000 2 1200000 1600000",
            "pad 2 GND U1-2 2000000 5000000 0 450000 500000",
            "pad 3 VCC U2-1 9000000 5000000 1 450000 500000",
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        rows = [s.split() for s in run.stdout.splitlines()]
        self.assertEqual({r[1] for r in rows if r[0] == "V"}, {"DATA", "GND", "VCC"})
        self.assertEqual({r[2] for r in rows if r[0] == "T" and r[1] == "DATA"}, {"0", "3"})
        for row in rows:
            if row[0] == "V":
                self.assertEqual(row[-2:], ["0", "3"])
            else:
                self.assertIn(row[2], ("0", "3"))
                self.assertEqual(row[-1], "175000" if row[1] == "DATA" else "250000")
                x1, y1, x2, y2 = map(int, row[3:7])
                self.assertTrue(x1 == x2 or y1 == y2 or abs(x1 - x2) == abs(y1 - y2))

    def test_fixed_copper_by_endpoints(self):
        run = self.run_route(
            "pad 1 LED_ANODE_001 A-1 2000000 2000000 0 400000 400000",
            "pad 1 LED_ANODE_001 A-2 6000000 2000000 0 400000 400000",
            "pad 2 BUS B-1 2000000 4000000 0 400000 400000",
            "pad 2 BUS B-2 6000000 4000000 0 400000 400000",
            "line 2 BUS - 6000000 4000000 0 2000000 4000051",
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("T LED_ANODE_001 ", run.stdout)
        self.assertNotIn(" BUS ", run.stdout)

    def test_no_partial_route_on_bad_input(self):
        pads = (
            "pad 1 CLK A-1 2000000 4000000 0 400000 400000",
            "pad 1 CLK B-1 7000000 4000000 0 400000 400000",
        )
        for obstacle in (
            "pad -1 - J-1 7000000 4000000 2 3000000 3000000",
            "pad 2 DATA C-1 42000000 1230000 4 500000 500000",
            "pad 2 DATA C-1 42000000",
        ):
            run = self.run_route(*pads, obstacle)
            self.assertNotEqual(run.returncode, 0)
            self.assertEqual(run.stdout, "")


class FourExport(unittest.TestCase):
    def test_out_of_order_completion_never_hides_missing_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ids = ["B01", "B02", "B100"]
            (root / "B02").mkdir()
            (root / "B02" / "summary.json").write_text("{}")
            completed = ready_cards(root, ids, 60)
            self.assertEqual(next(completed), "B02")
            self.assertEqual(list(ready_cards(root, ids, 0)), ids)

    def test_archive_manifest_uses_four_layer_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "final").mkdir()
            files = {}
            for name in ("README.md", "assembly.csv", "final/ROUTED.md"):
                package_four.add_bytes(files, name, b"test")
            with contextlib.redirect_stdout(io.StringIO()):
                archive = package_routes.publish(root, files, 1, package_four.NAME)
            with ZipFile(archive) as z:
                contents = z.read(package_four.NAME + "/SHA256SUMS").decode()
                self.assertEqual(contents.count(hashlib.sha256(b"test").hexdigest()), len(files))
