"""Exercise the populated dual-read data path from its external pins."""

import random
import unittest
from collections import Counter

from check74 import Simulator, X, capture_address, drive, pins, read_bus, release
from hc_dual import install
from hc_fast import install as populate
from hc_load import loads
from hc_net import Circuit
from wave74 import joined_board


class DualRead(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base, _ = joined_board()
        c = Circuit(base)
        rs2 = c.bus("RSEL_B_", 5)
        second = install(c, c.bus("RSEL", 5), rs2)
        c.reg("STORE_SRC", second, "B_CLK")
        populate(c, overlap=True)
        ports = base["ports"]
        cls.board = c.finish(ports["inputs"] + rs2, ports["outputs"])
        cls.board["ports"]["inout"] = ports["inout"]

    def test_distribution_loads(self):
        pf = loads(self.board)["net_pf"]
        for prefix in ("RF_", "RFA_", "RFB_", "RB", "ROW2_", "X2_", "AF_"):
            group = {n: value for n, value in pf.items() if n.startswith(prefix)}
            self.assertTrue(group, prefix)
            self.assertLessEqual(max(group.values()), 50, max(group, key=group.get))
        # Neither set of 31 register inputs should hang directly off D.
        self.assertLessEqual(max(pf[n] for n in pins("D")), 150)

    def test_all_row_pairs(self):
        s = Simulator(self.board)
        s.step(**drive("RSEL", 7, 5), **drive("RSEL_B_", 20, 5))
        s.step(READ_EN=1)
        for bus in ("RB", "RB2_"):
            self.assertTrue(all(s.v[n] == X for n in pins(bus)))
        s.step(READ_EN=0)

        rng = random.Random(0x3202)
        words = [0] + [rng.getrandbits(32) for _ in range(31)]
        for i in range(32):
            for enable in (1, 0):
                capture_address(s, i, enable)
                read_bus(s, words[i] if i and enable else ~words[i] & 0xFFFFFFFF)
                before = s.clock_edges.copy()
                s.step(WCLK=1)
                # Raw pins can move, but the captured row and enable must not.
                s.step(WRITE_EN=1 - enable, **drive("WSEL", 31 - i, 5))
                s.step(WCLK=0)
                expected = Counter()
                if i and enable:
                    expected.update((f"X{i}_CLK", f"X2_{i}_CLK"))
                self.assertEqual(s.clock_edges - before, expected, (i, enable))
                release(s)

        for left in range(32):
            for right in range(32):
                s.step(**drive("RSEL", left, 5), **drive("RSEL_B_", right, 5))
                s.step(READ_EN=1)
                s.drivers_on("RB", 15)
                s.drivers_on("RB2_", 15)
                self.assertEqual(s.bus("RB"), words[left], (left, right))
                self.assertEqual(s.bus("RB2_"), words[right], (left, right))
                s.step(A_CLK=1, B_CLK=1)
                s.step(A_CLK=0, B_CLK=0)
                s.step(READ_EN=0)
                s.drivers_on("RB", 0)
                s.drivers_on("RB2_", 0)
                self.assertEqual(s.bus("A"), words[left], (left, right))
                self.assertEqual(s.bus("B"), words[right], (left, right))
                self.assertEqual(s.bus("STORE_SRC"), words[right], (left, right))

        # A store captures rs2 even while the B mux selects its displacement.
        s.step(**drive("RSEL", 9, 5), **drive("RSEL_B_", 17, 5))
        s.step(BSRC_IMM=1, **drive("IMM", 0xFFFFFFFC))
        s.step(READ_EN=1)
        s.pulse("B_CLK")
        s.step(READ_EN=0)
        self.assertEqual(s.bus("B"), 0xFFFFFFFC)
        self.assertEqual(s.bus("STORE_SRC"), words[17])


if __name__ == "__main__":
    unittest.main()
