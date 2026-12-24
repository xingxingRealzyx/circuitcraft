"""Interrupt and access-fault boundaries on the overlapping 74xx fetch path."""

import unittest

from hc_bench import run
from hc_cpu import build
from hc_memory import ROM_BASE
from test_hc_backplane import TREE, lui
from test_hc_cpu import MRET, OFF, VECTOR, binary, csr, imm, store

TIMER_IRQ = 0x80000007
READ_TRAP = [csr(0x342, 6), csr(0x341, 7), csr(0x343, 8)]  # mcause, mepc, mtval
HANDLER = READ_TRAP + [imm(10, 0, 9), csr(0x304, 0, 0, 1), MRET]  # save x9, mask MTIE


class FetchPins:
    """Observe physical read cycles, including a word squashed before execution."""

    def __init__(self, board):
        self.probes = board["probes"]
        self.prefetch = []
        self.faults = []

    def observe(self, t, s):
        p = self.probes
        if s.v["CLK"] != 1:
            return
        if s.v["S_PREFETCH"]:
            self.prefetch.append((s.bus("PC"), s.bus("MEM_TIME_"), s.v[p["irq"]], s.bus("DB")))
        if s.v["S_FETCH_DATA"] and s.v[p["fault"]]:
            s.drivers_on("DB", 0)
            self.faults.append(
                (s.bus("PC"), s.v[p["read"]], s.v[p["write"]], [s.v[n] for n in p["lanes"]])
            )


class Prefetch(unittest.TestCase):
    pipeline = False

    def execute(self, code, handler):
        self.assertLessEqual(len(code), 16)
        program = code + [0] * (16 - len(code)) + handler
        board = build(
            binary(program),
            rx=True,
            dtb=TREE,
            scrub=False,
            divider=8 if self.pipeline else 16,
            fast=True,
            overlap=True,
            pipeline=self.pipeline,
        )
        pins = FetchPins(board)
        result = run(board, limit=1000, wave=pins)
        self.assertEqual(result["halt"], "poweroff", result["traps"])
        return result, pins

    def timer(self, compare, sleep=False):
        # The guest sets both halves of mtimecmp, then enables MTIE and MIE.
        code = VECTOR + [
            lui(1, 0x11004000),
            imm(2, compare),
            store(2),
            store(0, disp=4),
            imm(3, 128),
            csr(0x304, 0, 3, 1),
            csr(0x300, 0, 8, 6),
        ]
        if sleep:
            code.append(0x10500073)  # WFI
        return self.execute(code + [imm(9, 1, 9)] + OFF, HANDLER)

    def check_irq(self, result, resume, previous, discarded, end):
        pc = ROM_BASE + 4 * resume
        self.assertEqual(result["traps"], [dict(pc=pc, cause=TIMER_IRQ, tval=0)])
        self.assertEqual(result["registers"][6:11], [TIMER_IRQ, pc, 0, 1, previous])
        self.assertEqual(result["clock_edges"]["X9_CLK"], 2)  # reset and one ADDI
        self.assertEqual(result["discarded_prefetches"], discarded)
        order = [*range(resume), *range(16, 16 + len(HANDLER)), *range(resume, end)]
        accepted = [b["address"] for b in result["trace"] if b["fetch"]]
        self.assertEqual(accepted, [ROM_BASE + 4 * i for i in order])
        self.assertEqual(result["retired"], len(order))
        self.assertEqual(result["bus"]["fetch"], len(order))
        self.assertEqual(result["clock_edges"]["IR_CLK"], len(order) + discarded)

    def test_irq_before_during_and_after_prefetch(self):
        # Measure when the ADDI is on DB without an interrupt. Vary the real
        # timer deadline, never the clock, program counter or internal IRQ net.
        target = ROM_BASE + 40
        baseline, pins = self.timer(2047)
        self.assertFalse(baseline["traps"])
        times = [t for pc, t, irq, data in pins.prefetch if pc == target and data == imm(9, 1, 9)]
        self.assertEqual(len(times), 1)
        deadline = times[0]
        for delta in (-1, 0, 1):
            with self.subTest(delta=delta):
                result, pins = self.timer(deadline + delta)
                interrupted = [beat for beat in pins.prefetch if beat[2]]
                expected = [(target, deadline, 1, imm(9, 1, 9))] if delta == 0 else []
                self.assertEqual(interrupted, expected)
                # A later IRQ must see the ADDI retired. Earlier arrivals
                # must see x9 untouched, then re-fetch that ADDI after MRET.
                done = int(delta > 0)
                self.check_irq(result, 10 + done, done, len(expected), 15)

    def test_wfi_does_not_execute_next_word_before_irq(self):
        result, pins = self.timer(420, sleep=True)
        self.assertGreater(result["states"]["S_SLEEP"], 0)
        self.assertFalse(any(irq for pc, t, irq, data in pins.prefetch))
        self.check_irq(result, 11, 0, 0, 16)

    def test_jump_to_mmio_does_not_read_device(self):
        for address in (0x10000000, 0x11004000):  # UART and mtimecmp
            with self.subTest(address=address):
                code = VECTOR + [lui(1, address), imm(0, 0, 1, 0x67)]  # JALR x0,0(x1)
                result, pins = self.execute(code, READ_TRAP + OFF)
                self.assertEqual(pins.faults, [(address, 0, 0, [0] * 4)])
                self.assertNotIn(address, [beat[0] for beat in pins.prefetch])
                self.assertEqual(result["traps"], [dict(pc=address, cause=1, tval=address)])
                self.assertEqual(result["registers"][6:9], [1, address, address])
                data = [(b["address"], b["write"]) for b in result["trace"] if not b["fetch"]]
                self.assertEqual(data, [(0x11100000, True)])  # only SYSCON poweroff
                self.assertEqual(result["bus"]["fetch"], len(code + READ_TRAP + OFF))
                self.assertEqual(result["retired"], result["bus"]["fetch"])


class PipelinePrefetch(Prefetch):
    pipeline = True


if __name__ == "__main__":
    unittest.main()
