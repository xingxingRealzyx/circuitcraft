"""Pin-level tests for RV32A decode, store data and reservation lifecycle."""

import copy
import random
import unittest

from check74 import MASK, Simulator, X, drive, signed, word
from hc_atomic import build
from hc_net import Circuit


def instruction(op, rs2=0, order=0):
    return (op << 27) | (order << 25) | (rs2 << 20) | (1 << 15) | (2 << 12) | (3 << 7) | 0x2F


def assembly():
    c = Circuit()
    c.section = "atomic"
    ir, addr, rb, old = [c.bus(prefix) for prefix in ("IR", "ADDR", "RB", "OLD")]
    nets = build(c, ir, addr, rb, old, "RESERVE", "INVALIDATE")
    inputs = ir + addr + rb + old + ["RESERVE", "INVALIDATE", "CLK", "RESET_N"]
    outputs = nets["value"] + [nets[k] for k in ("lr", "sc", "valid", "sc_ok")]
    return c.finish(inputs, outputs), nets


class Atomic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.board, cls.nets = assembly()

    def setUp(self):
        self.sim = Simulator(self.board)
        self.sim.step(RESET_N=1)

    def bit(self, name):
        return self.sim.v[self.nets[name]]

    def data(self):
        return word([self.sim.v[n] for n in self.nets["value"]])

    def test_decode(self):
        for op in range(32):
            for order in range(4):
                for rs2 in (0, 1, 2, 4, 8, 16, 31):
                    self.sim.step(**drive("IR", instruction(op, rs2, order)))
                    lr = op == 2 and rs2 == 0
                    valid = lr or op in (0, 1, 3, 4, 8, 12, 16, 20, 24, 28)
                    self.assertEqual(self.bit("valid"), valid, (op, order, rs2))
                    self.assertEqual(self.bit("lr"), lr)
                    self.assertEqual(self.bit("sc"), op == 3)
                    self.assertEqual(self.bit("sc_ok"), 0)
        for op in (0, 1, 2, 3, 28):
            for index in (*range(7), 12, 13, 14):
                self.sim.step(**drive("IR", instruction(op) ^ (1 << index)))
                for flag in ("valid", "lr", "sc", "sc_ok"):
                    self.assertEqual(self.bit(flag), 0)

    def test_amo_data(self):
        rng = random.Random(0xA74)
        edge = (0, 1, MASK, 0x80000000, 0x7FFFFFFF)
        cases = [(a, b) for a in edge for b in edge]
        cases.extend((rng.getrandbits(32), rng.getrandbits(32)) for _ in range(32))
        for a, b in cases:
            self.sim.step(**drive("OLD", a), **drive("RB", b))
            expected = {
                0: (a + b) & MASK,
                1: b,
                3: b,
                4: a ^ b,
                8: a | b,
                12: a & b,
                16: min(a, b, key=signed),
                20: max(a, b, key=signed),
                24: min(a, b),
                28: max(a, b),
            }
            for op, data in expected.items():
                self.sim.step(**drive("IR", instruction(op, 2)))
                self.assertEqual(self.data(), data, (op, a, b))
        # A swap or SC may target uninitialized RAM.
        self.sim.step(**{f"OLD{i}": X for i in range(32)})
        for op in (1, 3):
            self.sim.step(**drive("IR", instruction(op, 2)))
            self.assertEqual(self.data(), b)

    def reserve(self, address):
        self.sim.step(**drive("ADDR", address), **drive("IR", instruction(2)), RESERVE=1)
        self.sim.pulse("CLK")
        self.sim.step(RESERVE=0)

    def store(self, address, success):
        self.sim.step(**drive("ADDR", address), **drive("IR", instruction(3, 2)), INVALIDATE=1)
        self.assertEqual(self.bit("sc_ok"), success)
        self.sim.pulse("CLK")
        self.assertEqual(self.bit("sc_ok"), 0)
        self.sim.step(INVALIDATE=0)

    def test_reservation(self):
        addr = 0x80001004
        self.store(addr, False)
        self.reserve(addr)
        self.sim.step(**drive("ADDR", addr + 4), **drive("IR", 0))
        self.sim.pulse("CLK")
        self.store(addr, True)
        self.store(addr, False)
        for bit in range(2, 32):
            self.reserve(addr)
            self.store(addr ^ (1 << bit), False)
            self.store(addr, False)
        self.reserve(addr)
        self.reserve(addr + 8)
        self.store(addr + 8, True)
        self.reserve(addr)
        self.sim.step(**drive("IR", 0x23), INVALIDATE=1)
        self.sim.pulse("CLK")
        self.sim.step(INVALIDATE=0)
        self.store(addr, False)
        self.reserve(addr)
        self.sim.step(RESET_N=0)
        self.sim.step(RESET_N=1)
        self.store(addr, False)

    def test_stuck_reservation_address(self):
        damaged = copy.deepcopy(self.board)
        bank = next(chip for chip in damaged["chips"] if chip["pins"].get("3Q") == "AT_ADDR2")
        bank["pins"]["3D"] = "GND"
        self.sim = Simulator(damaged)
        self.sim.step(RESET_N=1)
        self.reserve(0x80001004)
        self.store(0x80001004, False)


if __name__ == "__main__":
    unittest.main()
