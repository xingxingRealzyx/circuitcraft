"""Integration checks for the parallel-read, clocked TTL32 board."""

import csv
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from check74 import BASE
from hc_audit import audit
from hc_backplane import DTB_SLOT, FLASH
from hc_bench import run
from hc_cpu import build
from hc_linux import TRACE_KEYS, execute, linux_images, sha
from hc_sta import analyze
from test_hc_backplane import BOOT, TREE, lui, lw
from test_hc_cpu import OFF, VECTOR, atomic, binary, csr, imm, store


def populate(code, *, scrub=False):
    return build(binary(code), rx=True, fast=True, dtb=TREE, scrub=scrub, pipeline=True, divider=8)


class Pipeline(unittest.TestCase):
    def test_timing_and_clock_tree(self):
        board = populate(BOOT, scrub=True)
        audit(board)
        timing = analyze(board)
        self.assertEqual(timing["clock"]["cpu_hz"], 500000)
        self.assertEqual(timing["clock"]["timebase_hz"], 500000)
        self.assertEqual(timing["recommended_divider"], 8)
        self.assertEqual(timing["negative_slack"], 0)
        self.assertGreater(timing["structural"]["negative_slack"], 0)
        self.assertTrue(timing["hold_unproven"])
        self.assertFalse(timing["physical_signoff"])
        self.assertEqual(timing["fast_logic"]["overloaded_by_model"], {})
        self.assertIn("S_PREFETCH", timing["state_predecessors"]["S_OPA"])
        for state in ("S_R0_END", "S_R1_END"):
            self.assertIn("PC_CLK", timing["state_strobes"][state]["fall"])
            self.assertIn("X2_1_CLK", timing["state_strobes"][state]["fall"])
        with self.assertRaisesRegex(ValueError, "AC/ACT"):
            build(binary(OFF), pipeline=True)

    def test_original_trace_and_both_operands(self):
        image = (BASE / "smoke/smoke.bin").read_bytes()
        old, new = [run(build(image, fast=True, overlap=True, pipeline=on)) for on in (False, True)]
        for key in ("trace", "registers", "pc", "traps", "uart", "retired", "halt"):
            self.assertEqual(old[key], new[key], key)
        self.assertEqual((old["clocks"], new["clocks"]), (682, 562))
        for state in ("S_FETCH_END", "S_RS_GAP", "S_OPB"):
            self.assertNotIn(state, new["states"])
        self.assertEqual(new["clock_edges"]["A_CLK"], new["retired"])
        self.assertEqual(new["clock_edges"]["B_CLK"], new["retired"])

    def test_trap_before_early_writes(self):
        for fault, cause in [(0xFFFFFFFF, 2), (lw(5, 0, 4), 5), (store(5, 0), 7), (0x002002EF, 0)]:
            with self.subTest(fault=hex(fault)):
                code = VECTOR + [imm(5, 123), fault]
                code += [0] * (16 - len(code)) + [csr(0x342, 6), imm(7, 1, 5)] + OFF
                r = run(populate(code))
                self.assertEqual(r["halt"], "poweroff")
                self.assertEqual([t["cause"] for t in r["traps"]], [cause])
                self.assertEqual(r["registers"][5:8], [123, cause, 124])
                self.assertEqual([t["address"] for t in r["trace"] if t["write"]], [0x11100000])

    def test_load_then_both_sources_and_csr_modify(self):
        # Last split read commits exactly once. The following instruction
        # consumes rd on both ports, before changing the same register.
        code = [
            lui(1, 0x82000000),
            imm(2, 42),
            store(2),
            store(2, disp=-4),
            store(2, disp=-1),
            lw(3, 1, -1),
            0x003181B3,
            csr(0x340, 0, 3, 1),
            csr(0x340, 3, 2, 2),
            csr(0x340, 4, 2, 3),
            csr(0x340, 5),
            store(3),
            atomic(2, 6, 0),
            atomic(3, 7, 2),
            lw(8, 1),
        ]
        r = run(populate(code + OFF))
        self.assertEqual(r["halt"], "poweroff")
        self.assertEqual(r["registers"][3:9], [84, 126, 84, 84, 0, 42])
        self.assertEqual(r["bus"]["split"], 2)
        for clk in ("X3_CLK", "X2_3_CLK"):
            self.assertEqual(r["clock_edges"][clk], 4)

    @unittest.skipUnless(shutil.which(os.environ.get("CXX", "c++")), "C++17 compiler unavailable")
    def test_native_uses_physical_writeback(self):
        b = populate(BOOT)
        pin = run(b)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            native = execute(b, path, 1000)
            for key in ("registers", "retired", "clocks", "halt", "pc", "prefetches"):
                self.assertEqual(native[key], pin[key], key)
            self.assertEqual(native["unwritten_reads"], 0)
            with (path / "trace.csv").open() as f:
                self.assertEqual(
                    [list(map(int, r)) for r in csv.reader(f)],
                    [[t[k] for k in TRACE_KEYS] for t in pin["trace"]],
                )

    def test_local_kernel_keeps_verified_dtb(self):
        with tempfile.TemporaryDirectory() as tmp, patch("hc_linux.BASE", Path(tmp)):
            directory = Path(tmp)
            (directory / "linux-pins.json").write_text(
                json.dumps(
                    {"dtb": {"file": "test.dtb", "sha256": sha(TREE)}, "image": {"file": "absent"}}
                )
            )
            (directory / "test.dtb").write_bytes(TREE)
            self.assertEqual(linux_images(kernel=b"kernel"), [b"kernel", TREE])
            for raw in (b"", bytes(FLASH - DTB_SLOT + 1)):
                with self.assertRaisesRegex(ValueError, "partition"):
                    linux_images(kernel=raw)
            (directory / "test.dtb").write_bytes(TREE + b"bad")
            with self.assertRaisesRegex(ValueError, "checksum"):
                linux_images(kernel=b"kernel")


if __name__ == "__main__":
    unittest.main()
