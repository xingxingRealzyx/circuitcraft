"""Regress the populated R14 netlist without any proprietary or kernel input."""

import copy
import csv
import tempfile
import unittest
from collections import Counter, defaultdict
from pathlib import Path

from check74 import FAST_LOGIC, Simulator, Z
from hc_audit import audit
from hc_bench import run
from hc_compile import Netlist
from hc_cpu import build
from hc_fast import write_changes
from hc_fast_catalog import FAST_SHA256
from hc_sta import analyze
from test_hc_backplane import BOOT, TREE, binary


class FastBoard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def populate(fast):
            return build(binary(BOOT), rx=True, dtb=TREE, scrub=False, divider=32, fast=fast)

        cls.hc = populate(False)
        cls.ac = populate(True)

    def test_physical_substitutions_and_decoupling(self):
        stats = audit(self.ac)
        self.assertEqual(self.ac["fast74_sha256"], FAST_SHA256)
        self.assertNotIn("fast74_sha256", self.hc)
        for new, old in FAST_LOGIC.items():
            self.assertNotIn(old, stats["bom"])
            self.assertGreater(stats["bom"][new]["quantity"], 0)
        self.assertEqual(stats["bom"]["74ACT244"]["footprint"], "PW0020A")
        extras = len(self.ac["chips"]) - len(self.hc["chips"])
        self.assertEqual(len(self.ac["passives"]) - len(self.hc["passives"]), extras)
        self.assertEqual(self.ac["clock"], self.hc["clock"])
        for field in ("connectors", "ports", "flash", "probes", "states"):
            self.assertEqual(self.ac[field], self.hc[field], field)

    def test_all_original_terminals_after_unbuffering(self):
        # Verify every sink (including strobes) on every original physical pin.
        drivers = {}
        counts = Counter()
        depths = defaultdict(set)
        for chip in self.ac["chips"]:
            p = chip["pins"]
            counts.update(p.values())
            if chip["section"] == "logic_distribution":
                self.assertEqual(chip["model"], "74ACT244")
                self.assertEqual((p["/OE1"], p["/OE2"]), ("GND", "GND"))
                for i in range(8):
                    y, a = p[f"Y{i}"], p[f"A{i}"]
                    if y.startswith("NC_"):
                        self.assertEqual(a, "GND")
                    else:
                        self.assertNotIn(y, drivers)
                        drivers[y] = a
        self.assertTrue(drivers)
        for net in set(drivers) | set(drivers.values()):
            self.assertIn(counts[net] - 1, range(1, 5))
        used = set()
        for orig, new in zip(self.hc["chips"], self.ac["chips"]):
            self.assertEqual(orig["ref"], new["ref"])
            self.assertEqual(orig["model"], FAST_LOGIC.get(new["model"], new["model"]))
            self.assertEqual(orig["physical"], new["physical"])
            for pin, net in new["pins"].items():
                path = set()
                while net in drivers:
                    self.assertNotIn(net, path)
                    path.add(net)
                    net = drivers[net]
                self.assertEqual(orig["pins"][pin], net, (orig["ref"], pin))
                if path:
                    depths[net].add(len(path))
                    used.update(path)
        self.assertEqual(used, set(drivers))
        self.assertTrue(all(len(ds) == 1 for ds in depths.values()))

    def test_changes_csv_matches_reference_board(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "changes.csv"
            write_changes(self.ac, path)
            with path.open() as f:
                rows = list(csv.DictReader(f))
        original = {p["ref"]: p for p in self.hc["chips"] + self.hc["passives"]}
        current = {p["ref"]: p for p in self.ac["chips"] + self.ac["passives"]}
        changed = {k for k, p in current.items() if original.get(k, {}).get("mpn") != p["mpn"]}
        self.assertCountEqual([r["ref"] for r in rows], changed)
        for row in rows:
            ref = row["ref"]
            self.assertEqual(row["action"], "replace" if ref in original else "add")
            for key in ("part_id", "mpn", "footprint"):
                self.assertEqual(row[key], current[ref][key])
                self.assertEqual(row["old_" + key], original.get(ref, {}).get(key, ""))

    def test_nor_sram_same_four_state_execution(self):
        old, new = run(self.hc), run(self.ac)
        self.assertEqual(new["halt"], "poweroff")
        for key in ("clocks", "clock_edges", "retired", "trace", "registers", "traps", "uart"):
            self.assertEqual(old[key], new[key], key)

    def test_actual_delays_and_buffer_loads(self):
        result = analyze(self.ac)
        self.assertEqual(result["fast_logic"]["overloaded_by_model"], {})
        self.assertEqual(result["tables_sha256"]["fast74.json"], FAST_SHA256)
        self.assertEqual(result["skew_budget_ns"], 3 * (10 + result["wire_ns"]))
        self.assertEqual(result["recommended_divider"], 32)
        self.assertEqual(result["negative_slack"], 0)
        self.assertEqual(result["structural"]["period_ns"], 4130)
        self.assertLess(result["period_ns"], result["structural"]["period_ns"])
        self.assertFalse(result["physical_signoff"])
        by_ref = {p["ref"]: p for p in self.ac["chips"]}
        critical = [by_ref[hop.split(".")[0]] for hop in result["critical"]["path"][1:]]
        self.assertTrue(any(p["section"] == "logic_distribution" for p in critical))
        self.assertTrue(FAST_LOGIC.keys() <= {p["model"] for p in critical})

    def test_misrouted_logic_tree(self):
        board = copy.deepcopy(self.ac)
        p = next(c["pins"] for c in board["chips"] if c["section"] == "logic_distribution")
        other = next(f"A{i}" for i in range(1, 8) if p[f"A{i}"] != p["A0"])
        p["A0"], p[other] = p[other], p["A0"]
        with self.assertRaisesRegex(ValueError, "distribution"):
            audit(board)

    def test_reject_bad_bindings_and_clock(self):
        for fault in ("digest", "footprint", "pin", "enable"):
            board = copy.deepcopy(self.ac)
            part = next(
                p for p in board["chips"] if p["model"] == "74ACT244" and p["section"] == "clock"
            )
            if fault == "digest":
                del board["fast74_sha256"]
            elif fault == "footprint":
                part["footprint"] = "DW0020A"
            elif fault == "pin":
                part["physical"].reverse()
            else:
                part["pins"]["/OE1"] = "VCC"
            # A four-state bench can exercise an intentionally open OE.
            # The clock audit and the compiled graph must refuse that tree.
            if fault == "enable":
                sim = Simulator(board)
                for lane in range(8):
                    self.assertEqual(sim.v[part["pins"][f"Y{lane}"]], Z if lane < 4 else 0)
            for check in (audit, Netlist) if fault == "enable" else (audit, Netlist, Simulator):
                with self.subTest(fault=fault, check=check), self.assertRaises(ValueError):
                    check(board)


if __name__ == "__main__":
    unittest.main()
