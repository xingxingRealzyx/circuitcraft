"""Compare the accelerated pin graph against the independent four-state engine."""

import csv
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from check74 import BASE
from hc_audit import audit
from hc_bench import run
from hc_cpu import build
from hc_linux import TRACE_KEYS, execute, program
from test_hc_backplane import TREE


class Native(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out = Path(folder.name)
        self.board = build((BASE / "smoke/smoke.bin").read_bytes(), rx=True, dtb=TREE, scrub=False)

    def test_missing_flash_is_rejected(self):
        self.board["flash"].pop(next(iter(self.board["flash"])))
        with self.assertRaisesRegex(ValueError, "inconsistent Flash"):
            program(self.board, self.out)

    @unittest.skipUnless(shutil.which(os.environ.get("CXX", "c++")), "C++17 compiler unavailable")
    def test_same_physical_bus(self):
        audit(self.board)
        pin = run(self.board)
        fast = execute(self.board, self.out, 5000)
        self.assertEqual(fast["retired"], 63)
        self.assertEqual(fast["uart_clocks"], dict(welcome=0, login=0, shell=0, checked=0))
        for key in ("registers", "pc", "retired", "halt", "clocks"):
            self.assertEqual(fast[key], pin[key], key)
        self.assertEqual(fast["a0"], 0)
        self.assertEqual(fast["a1"], 0x83FFC000)
        self.assertEqual(fast["boot_writes"], 112 + len(TREE))
        self.assertEqual((self.out / "uart.log").read_bytes(), b"TTL32_OK\n")
        with (self.out / "trace.csv").open() as stream:
            self.assertEqual(
                [list(map(int, row)) for row in csv.reader(stream)],
                [[record[k] for k in TRACE_KEYS] for record in pin["trace"]],
            )


if __name__ == "__main__":
    unittest.main()
