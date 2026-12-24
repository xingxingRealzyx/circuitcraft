"""Physical comparator, registered MMIO and SRAM selects, and timing guard proofs."""

import random
import unittest
from itertools import product
from types import SimpleNamespace

from check74 import Simulator, drive, word
from hc_backplane import _write_strobes
from hc_memory import _timer, _uart_linux, _unsigned_ge
from hc_net import Circuit, G, V
from hc_sta import Screen


class Compare(unittest.TestCase):
    def comparator(self, width):
        c = Circuit()
        left, right = c.bus("LEFT", width), c.bus("RIGHT", width)
        result = _unsigned_ge(c, left, right)
        board = c.finish(left + right, [result])
        adders = [p["pins"] for p in board["chips"] if p["model"] == "74HC283"]
        self.assertEqual(len(adders), width // 4)
        self.assertTrue(all(p["CIN"] == V for p in adders))
        sim = Simulator(board)

        def test(a, b):
            sim.step(**drive("LEFT", a, width), **drive("RIGHT", b, width))
            self.assertEqual(sim.v[result], int(a >= b), (width, a, b))

        return test

    def test_all_nibbles_and_word_boundaries(self):
        test = self.comparator(4)
        for a, b in product(range(16), repeat=2):
            test(a, b)
        rng = random.Random(53)
        for width in (12, 64):
            test = self.comparator(width)
            mask = (1 << width) - 1
            test(0, mask)
            test(mask, 0)
            test(mask, mask)
            for i in range(width):
                test(1 << i, (1 << i) - 1)
                test((1 << i) - 1, 1 << i)
            for _ in range(128):
                a = rng.getrandbits(width)
                test(a, a)
                test(a, rng.getrandbits(width))

    def test_timer_threshold_interrupt_and_reset(self):
        c = Circuit()
        db = c.bus("DB")
        now, compare, irq = _timer(c, db, "HIGH", "WRITE", pipeline=True)
        sim = Simulator(c.finish(db + ["HIGH", "WRITE", "CLK", "RESET_N"], now + compare + [irq]))
        self.assertEqual(sim.v[irq], 0)
        sim.step(RESET_N=1)

        def half(high, value):
            sim.step(**drive("DB", value), HIGH=high)
            sim.step(WRITE=1)
            sim.step(WRITE=0)

        half(0, 17)
        half(1, 0)
        for tick in range(1, 20):
            sim.step(CLK=1)
            self.assertEqual(sim.v[irq], int(tick >= 17))
            sim.step(CLK=0)
        half(1, 1)
        self.assertEqual(sim.v[irq], 0)
        half(1, 0)
        self.assertEqual(sim.v[irq], 1)
        sim.step(RESET_N=0)
        self.assertEqual([sim.v[k] for k in now + compare], [0] * 64 + [1] * 64)
        self.assertEqual(sim.v[irq], 0)

    def test_registered_ram_strobes_and_direct_reset(self):
        c = Circuit()
        lanes = c.bus("LANE", 4)

        def pulse(*states):
            return c.and_(c.not_("CLK"), c.or_(*states))

        mem = {"lanes": lanes, "ram_target": "VALID"}
        gates = _write_strobes(c, mem, pulse, pipeline=True)
        sim = Simulator(
            c.finish(lanes + ["RESET_N", "W0", "W1", "VALID", "CLK", "DMA_WRITE"], gates)
        )
        sim.step(RESET_N=1)

        def mask():
            return word([sim.v[k] for k in gates])

        for beat in ("W0", "W1"):
            for n in range(16):
                sim.step(VALID=1, **drive("LANE", n, 4))
                sim.step(CLK=1)
                sim.step(**{beat: 1}, **drive("LANE", 15 - n, 4))
                self.assertEqual(mask(), 0)
                sim.step(CLK=0)
                self.assertEqual(mask(), n)
                sim.step(**{beat: 0}, VALID=0)
                self.assertEqual(mask(), 0)
        sim.step(CLK=1)
        sim.step(W0=1)
        sim.step(CLK=0)
        self.assertEqual(mask(), 0)
        sim.step(W0=0, DMA_WRITE=1)
        self.assertEqual(mask(), 15)
        sim.step(RESET_N=0)
        self.assertEqual(mask(), 0)

    def test_read_ack_waits_for_registered_selection(self):
        c = Circuit()
        addr, db = c.bus("ADDR"), c.bus("DB")
        _, _, ready, uart = _uart_linux(
            c, addr, db, "RX", "SELECT", "LOAD", G, "SAMPLE", pipeline=True
        )
        sim = Simulator(
            c.finish(
                addr + db + ["CLK", "RESET_N", "LOAD", "SELECT", "SAMPLE", "RX"], uart + [ready]
            )
        )
        sim.step(RESET_N=1, RX=1)
        for bit in [0] + [(0x5A >> i) & 1 for i in range(8)] + [1]:
            sim.step(RX=bit)
            sim.step(CLK=1)
            sim.step(CLK=0)
        self.assertEqual(sim.v[ready], 1)
        sim.step(SELECT=1, LOAD=1)
        sim.step(SAMPLE=1)
        sim.step(SAMPLE=0)
        self.assertEqual(sim.v[ready], 1)
        sim.step(CLK=1)
        sim.step(CLK=0)
        sim.step(SAMPLE=1)
        self.assertEqual(word([sim.v[k] for k in uart[:8]]), 0x5A)
        self.assertEqual(sim.v[ready], 1)
        sim.step(SAMPLE=0)
        self.assertEqual(sim.v[ready], 0)


class StableCones(unittest.TestCase):
    def test_skew_and_bus_uncertainty(self):
        # Both settled modes put A|B high. The A to B transition may dip
        # through zero, so this OR cannot mask a data path. C stays zero.
        s = Screen.__new__(Screen)
        s.pred = {"B": {"A"}}
        s.net = SimpleNamespace(
            states=["A", "B", "C"],
            sources={
                "or": [("74AC32", {"1A": "A", "1B": "B"}, "1")],
                "buf": [("tri", "C", V, 1, G)],
                "not": [("74HC04", {"1A": "buf"}, "1")],
                "fixed_low": [("74AC08", {"1A": "buf", "1B": "CLK"}, "1")],
                "dynamic": [("tri", "C", V, 1, "enable")],
                "shared": [("tri", "C", V, 1, G), ("tri", "B", V, 1, G)],
            },
        )
        s.derived_sides = {wire: (wire, int(wire not in ("or", "not"))) for wire in s.net.sources}
        self.assertEqual(s.stable_cones("B"), ({"C"}, {"buf", "not", "fixed_low"}))
        self.assertEqual(s.stable_cones("A"), (set(), set()))
        s.pred["B"].add("C")
        self.assertEqual(s.stable_cones("B"), (set(), set()))


if __name__ == "__main__":
    unittest.main()
