"""Overlapped control uses physical register and memory edges throughout."""

import csv
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from check74 import BASE
from hc_audit import audit
from hc_bench import run
from hc_cpu import build
from hc_linux import TRACE_KEYS, execute
from hc_sta import analyze
from test_hc_backplane import BOOT, TREE, lui, lw
from test_hc_cpu import MRET, OFF, VECTOR, atomic, binary, csr, imm, store


def populate(image, *, overlap=True, linux=False):
    extra = dict(rx=True, dtb=TREE, scrub=False, divider=16) if linux else {}
    return build(image, fast=True, overlap=overlap, **extra)


class Overlap(unittest.TestCase):
    def compare(self, code, linux=False):
        image = binary(code)
        boards = [populate(image, overlap=o, linux=linux) for o in (False, True)]
        for board in boards:
            audit(board)
        old, new = [run(b) for b in boards]
        self.assertEqual(new["halt"], "poweroff")
        for field in ("retired", "pc", "registers", "uart", "trace", "traps"):
            self.assertEqual(new[field], old[field], field)
        self.assertLess(new["clocks"], old["clocks"])
        self.assertGreater(new["prefetches"], 0)
        self.assertEqual(new["discarded_prefetches"], 0)
        return new

    def test_zero_wait_datapath_and_bus_turnaround(self):
        data = (BASE / "smoke/smoke.bin").read_bytes()
        old, new = [run(populate(data, overlap=v)) for v in (False, True)]
        self.assertEqual(new["trace"], old["trace"])
        self.assertEqual(new["registers"], old["registers"])
        self.assertEqual(new["uart"], "TTL32_OK\n")
        self.assertEqual(new["bus"], dict(fetch=63, beats=87, split=2))
        self.assertEqual((old["clocks"], new["clocks"]), (1184, 682))
        self.assertEqual(new["states"]["S_W_CHECK"], 1)
        self.assertEqual(new["states"]["S_R_CHECK"], 1)
        self.assertEqual(new["states"]["S_W_OFF"], new["states"]["S_W0"])
        self.assertEqual(new["states"]["S_RS_GAP"], new["states"]["S_OPB"])
        self.assertEqual(new["clock_edges"]["IR_CLK"], new["retired"])

    def test_all_immediate_operands_latched_without_second_read(self):
        code = [imm(1, 42), imm(2, -5, 1), imm(3, 7, 2, f=4), imm(1, 1, 1)] + OFF
        result = self.compare(code)
        self.assertEqual(result["registers"][1:4], [43, 37, 34])
        self.assertEqual(result["states"]["S_OPB"], 1)  # power-off store
        self.assertEqual(result["clock_edges"]["B_CLK"], len(code))

    def test_link_and_csr_read_before_write(self):
        code = [
            0x00C002EF,  # jal x5, +12
            imm(7, -1),
            0x00C0006F,  # jal x0, +12
            imm(6, 1, 5, 0x67),
            0xFFFFFFFF,
            imm(8, 123),
            csr(0x340, 8, 8, 1),
            csr(0x340, 9),
        ]
        result = self.compare(code + OFF)
        self.assertEqual(result["registers"][5:10], [0x80000004, 0x80000010, 0xFFFFFFFF, 0, 123])

    def test_reservation_survives_prefetch_and_split_memory(self):
        code = [
            lui(1, 0x82000000),
            imm(2, 42),
            store(2),
            store(2, disp=-4),
            imm(3, 8),
            atomic(2, 4, 0),
            atomic(3, 5, 3),
            atomic(3, 6, 2),
            atomic(0, 7, 2),
            lw(8, 1),
            store(2, disp=-1),
            lw(9, 1, -1),
        ]
        result = self.compare(code + OFF, linux=True)
        self.assertEqual(result["registers"][4:10], [42, 0, 1, 8, 50, 42])
        self.assertEqual(result["bus"]["split"], 2)

    def test_early_address_does_not_write_faulting_rd(self):
        for failing in [0x002002EF, lw(5, 0, 32), store(5, 0), 0xFFFFFFFF]:
            with self.subTest(failing=failing):
                code = VECTOR + [imm(5, 123), failing]
                code += [0] * (16 - len(code)) + [csr(0x342, 7)] + OFF
                result = self.compare(code)
                self.assertEqual(len(result["traps"]), 1)
                self.assertEqual(result["registers"][5], 123)
                self.assertEqual(result["registers"][7], result["traps"][0]["cause"])

    def test_timer_interrupt_and_resume_with_precise_pc(self):
        code = VECTOR + [
            0x110040B7,
            imm(2, 420),
            store(2),
            store(0, disp=4),
            imm(3, 128),
            csr(0x304, 0, 3, 1),
            csr(0x300, 0, 8, 6),
            0x10500073,
            imm(9, 17),
        ]
        code += OFF + [csr(0x342, 6), csr(0x341, 7), csr(0x304, 0, 0, 1), MRET]
        result = run(populate(binary(code)))
        self.assertEqual(result["halt"], "poweroff")
        self.assertGreater(result["states"]["S_SLEEP"], 20)
        self.assertEqual(result["registers"][6:8], [0x80000007, 0x8000002C])
        self.assertEqual(result["registers"][9], 17)

    def test_clock_and_storage_wiring(self):
        b = populate(binary(OFF), linux=True)
        t = analyze(b)
        self.assertTrue(t["state_refinement"])
        self.assertEqual(t["clock"]["timebase_hz"], 250000)
        self.assertEqual(t["clock"]["divider"], 16)
        self.assertIn("S_PREFETCH", t["state_predecessors"]["S_FETCH_END"])
        self.assertIn("IR_CLK", t["state_strobes"]["S_PREFETCH"]["fall"])
        self.assertEqual(t["fast_logic"]["overloaded_by_model"], {})
        self.assertFalse(any(n["net"].startswith("S_") for n in t["loads"]["overloaded"]))
        self.assertTrue(t["hold_unproven"])
        self.assertFalse(t["physical_signoff"])
        self.assertTrue(t["structural"]["negative_slack"])
        # The physical timer increments every CPU cycle.
        pins = t["loads"]["net_pf"]
        self.assertFalse(any(k.startswith("MEM_PRESCALE_") for k in pins))
        self.assertEqual([pins[k] for k in ("IR_CLK", "PC_CLK")], [50, 50])
        phase = [pf for k, pf in pins.items() if k.startswith("PHASE_N_")]
        self.assertTrue(phase and max(phase) <= 50)

    def test_no_extra_dma_edge_with_external_clock(self):
        board = build(binary(BOOT), rx=True, dtb=TREE, scrub=False, fast=True, overlap=True)
        result = run(board, limit=800)
        words = len(BOOT) + len(TREE) // 4
        self.assertEqual(result["states"]["S_DMA_COUNT"], words - 1)
        self.assertEqual(result["states"]["S_DMA_WRITE"], words)
        self.assertEqual(result["halt"], "poweroff")
        self.assertEqual(result["registers"][12], 0xEDFE0DD0)

    def test_store_to_next_instruction_before_prefetch(self):
        # Replace the next invalid instruction in SRAM with ADDI x9,x0,74.
        code = [
            lui(1, 0x80000000),
            lui(2, 0x04A00000),
            imm(2, 0x493, 2),
            store(2, disp=16),
            0xFFFFFFFF,
        ]
        r = self.compare(code + OFF, linux=True)
        self.assertEqual(r["registers"][9], 74)
        self.assertEqual([b["data"] for b in r["trace"] if b["fetch"]][4], imm(9, 74))

    @unittest.skipUnless(shutil.which(os.environ.get("CXX", "c++")), "C++17 compiler unavailable")
    def test_native_sram_boot_and_fetch_accounting(self):
        # All accessed words are in the programmed portion of the compact
        # test image. Exercise a timer arriving on the speculative read.
        from test_hc_prefetch import HANDLER

        code = (
            VECTOR
            + [
                lui(1, 0x11004000),
                imm(2, 293),
                store(2),
                store(0, disp=4),
                imm(3, 128),
                csr(0x304, 0, 3, 1),
                csr(0x300, 0, 8, 6),
                imm(9, 1, 9),
            ]
            + OFF
            + [0]
            + HANDLER
        )
        b = populate(binary(code), linux=True)
        audit(b)
        pin = run(json.loads(json.dumps(b)))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            native = execute(b, path, 5000)
            for key in (
                "prefetches",
                "discarded_prefetches",
                "clocks",
                "retired",
                "registers",
                "pc",
                "halt",
            ):
                self.assertEqual(pin[key], native[key], key)
            self.assertEqual(native["unwritten_reads"], 0)
            self.assertEqual(native["discarded_prefetches"], 1)
            self.assertEqual(native["irq_windows"]["complete"], 1)
            self.assertEqual(native["irq_windows"]["retired"], len(HANDLER))
            self.assertGreater(native["irq_windows"]["clocks"], len(HANDLER))
            with (path / "trace.csv").open() as f:
                self.assertEqual(
                    [list(map(int, r)) for r in csv.reader(f)],
                    [[b[k] for k in TRACE_KEYS] for b in pin["trace"]],
                )


if __name__ == "__main__":
    unittest.main()
