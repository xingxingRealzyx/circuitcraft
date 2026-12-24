"""Independent pin-level regression for the RV32M subassembly."""

import copy
import random
import unittest

from check74 import MASK, Simulator, drive, signed, word
from hc_muldiv import build
from hc_net import Circuit


def reference(a, b, op):
    """Architectural oracle for tests only. Signed division truncates toward zero."""
    if op < 4:
        lhs = signed(a) if op in (1, 2) else a
        rhs = signed(b) if op == 1 else b
        return ((lhs * rhs) >> (32 if op else 0)) & MASK
    if not b:
        return a if op & 2 else MASK
    lhs, rhs = (a, b) if op & 1 else (signed(a), signed(b))
    q = abs(lhs) // abs(rhs)
    if (lhs < 0) != (rhs < 0):
        q = -q
    return (lhs - rhs * q if op & 2 else q) & MASK


def assembly():
    c = Circuit()
    c.section = "muldiv"
    a, b, f = c.bus("A"), c.bus("B"), c.bus("F", 3)
    control = ["START", "TICK", "LOAD"]
    result, done = build(c, a, b, f, *control)
    return c.finish(a + b + f + control, result + [done]), result, done


def load(sim, a, b, op):
    sim.step(**drive("A", a), **drive("B", b), **drive("F", op, 3), LOAD=1)
    sim.pulse("START")
    sim.step(LOAD=0)


def stuck_low(board, net):
    """Short a real 574 D input to ground, leaving its output and probes alone."""
    corrupt = copy.deepcopy(board)
    for chip in corrupt["chips"]:
        if chip["model"] != "74HC574":
            continue
        pins = chip["pins"]
        for index in range(1, 9):
            if pins[f"{index}Q"] == net:
                pins[f"{index}D"] = "GND"
                return corrupt
    raise AssertionError(f"no output driving {net}")


class MultiplyDivide(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.board, cls.result, cls.done = assembly()

    def execute(self, sim, a, b, op):
        load(sim, a, b, op)
        for _ in range(32):
            self.assertEqual(sim.v[self.done], 0)
            sim.pulse("TICK")
        self.assertEqual(sim.v[self.done], 1)
        self.assertEqual(word([sim.v[n] for n in self.result]), reference(a, b, op))

    def test_all_functions(self):
        sim = Simulator(self.board)
        # Include zero low products with a nonzero signed high half, as well
        # as negative divisors and the RV32M exceptional divide cases.
        pairs = [
            (74, 32),
            (0, 0),
            (0, MASK),
            (MASK, 0),
            (1, 0),
            (MASK, MASK),
            (1 << 31, MASK),
            (1 << 31, 2),
            (1 << 31, 1 << 31),
            (MASK, 1 << 31),
            (0xFFFF0000, 0x10000),
            (17, MASK - 2),
            (MASK - 16, 3),
            (MASK - 16, MASK - 2),
        ]
        rng = random.Random(0x74C0)
        pairs.extend((rng.getrandbits(32), rng.getrandbits(32)) for _ in range(8))
        for a, b in pairs:
            for op in range(8):
                with self.subTest(a=a, b=b, funct3=op):
                    self.execute(sim, a, b, op)

    def test_restart_and_hold(self):
        sim = Simulator(self.board)
        load(sim, MASK, 15, 7)
        for _ in range(11):
            sim.pulse("TICK")
        self.execute(sim, 74, 32, 0)
        for _ in range(3):
            sim.pulse("TICK")
            self.assertEqual(sim.v[self.done], 1)
            self.assertEqual(word([sim.v[n] for n in self.result]), 2368)

    def test_physical_faults(self):
        for wire in ("MD_LO6", "MD_COUNT5"):
            with self.subTest(wire=wire):
                sim = Simulator(stuck_low(self.board, wire))
                with self.assertRaises(AssertionError):
                    self.execute(sim, 74, 32, 0)


if __name__ == "__main__":
    unittest.main()
