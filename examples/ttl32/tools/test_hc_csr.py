"""Exercise M/U CSR instructions and trap state at their package pins."""

import copy
import unittest

from check74 import MASK, Simulator, drive, word
from hc_csr import build
from hc_net import Circuit


def assembly():
    c = Circuit()
    c.section = "exceptions"
    ir, pc, rs1, cause, tval = (c.bus(p) for p in ("IR", "PC", "RS1_", "CAUSE", "TVAL"))
    ticks = c.bus("TIME", 64)
    nets = build(c, ir, pc, rs1, "WRITE", "TRAP", cause, tval, "MRET", timer_irq="MTIP", time=ticks)
    ins = ir + pc + rs1 + cause + tval + ticks + ["WRITE", "TRAP", "MRET", "RESET_N", "MTIP"]
    flags = [nets[k] for k in ("valid", "machine", "irq", "wake")]
    outputs = flags + nets["value"] + nets["vector"] + nets["epc"]
    return c.finish(ins, outputs), nets


def instruction(csr, f3, operand, rd=7):
    return csr << 20 | operand << 15 | f3 << 12 | rd << 7 | 0x73


class Csr(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.board, cls.nets = assembly()

    def setUp(self):
        self.sim = Simulator(self.board)
        self.sim.step(RESET_N=1)

    def value(self, port="value"):
        return word([self.sim.v[n] for n in self.nets[port]])

    def bit(self, port):
        return self.sim.v[self.nets[port]]

    def issue(self, csr, f3=2, field=0, src=0, rd=7):
        self.sim.step(**drive("IR", instruction(csr, f3, field, rd)), **drive("RS1_", src))
        self.assertEqual(self.sim.v[self.nets["valid"]], 1)
        old = self.value()
        self.sim.pulse("WRITE")
        return old

    def test_reset(self):
        initial = {
            0x300: 0x1800,
            0x304: 0,
            0x305: 0,
            0x306: 0,
            0x340: 0,
            0x341: 0,
            0x342: 0,
            0x343: 0,
        }
        for csr, value in initial.items():
            self.assertEqual(self.issue(csr, 1, 3, MASK), value)
        self.assertEqual(self.value("vector"), MASK - 3)
        self.assertEqual(self.value("epc"), MASK - 3)
        self.sim.pulse("TRAP")
        self.sim.step(RESET_N=0)
        self.assertEqual(self.value("vector"), 0)
        self.assertEqual(self.value("epc"), 0)
        self.sim.step(RESET_N=1)
        for csr, value in initial.items():
            self.assertEqual(self.issue(csr), value)

    def test_decode(self):
        valid = self.nets["valid"]
        for csr in (
            0x300,
            0x304,
            0x305,
            0x340,
            0x341,
            0x342,
            0x343,
            0x344,
            0xF14,
            0x3A0,
            0x3B0,
            0xFFF,
        ):
            for f3 in range(8):
                for field in (0, 1, 31):
                    self.sim.step(**drive("IR", instruction(csr, f3, field)))
                    ok = f3 in (1, 2, 3, 5, 6, 7) and csr not in (0x3A0, 0x3B0, 0xFFF)
                    if csr == 0xF14:
                        ok = f3 in (2, 3, 6, 7) and not field
                    self.assertEqual(self.sim.v[valid], ok, (csr, f3, field))
        for ir in (0x73, 0x00100073, 0x30200073, instruction(0x340, 1, 2) ^ 0x40):
            self.sim.step(**drive("IR", ir), **drive("RS1_", MASK))
            self.assertEqual(self.sim.v[valid], 0)
            self.sim.pulse("WRITE")
        self.assertEqual(self.issue(0x340), 0)
        self.assertEqual(self.issue(0xF14), 0)

    def test_read_modify_write(self):
        csr = 0x340
        self.assertEqual(self.issue(csr, 1, 1, 0xA50F), 0)
        self.assertEqual(self.issue(csr, 2, 3, 0x1010), 0xA50F)
        self.assertEqual(self.issue(csr, 3, 3, 0xF00F), 0xB51F)
        self.assertEqual(self.issue(csr, 5, 31, MASK), 0x510)
        self.assertEqual(self.issue(csr, 7, 11, MASK), 31)
        self.assertEqual(self.issue(csr, 6, 3, MASK), 20)
        # Zero fields suppress set/clear, regardless of the rs1 bus.
        for f3 in (2, 3, 6, 7):
            self.assertEqual(self.issue(csr, f3, 0, MASK), 23)
        self.assertEqual(self.issue(csr, 5, 0, MASK, rd=0), 23)
        self.assertEqual(self.issue(csr), 0)
        self.issue(0x304, 1, 1, MASK)
        self.assertEqual(self.issue(0x304), 0x80)
        self.issue(0x344, 1, 1, MASK)
        self.assertEqual(self.issue(0x344), 0)

    def trap(self, pc, cause, tval):
        self.sim.step(**drive("PC", pc), **drive("CAUSE", cause), **drive("TVAL", tval))
        self.sim.pulse("TRAP")

    def test_trap_return(self):
        self.issue(0x305, 1, 1, 0x80000103)
        self.issue(0x300, 1, 1, 8)
        for cause in (11, 3, 2, 0, 1, 4, 5, 6, 7):
            pc = 0x80000000 + cause * 4
            fault = 0 if cause == 11 else 0xF012ABCD
            self.trap(pc, cause, fault)
            self.assertEqual(self.value("vector"), 0x80000100)
            self.assertEqual(self.value("epc"), pc)
            self.assertEqual(self.issue(0x300), 0x1880)
            self.assertEqual(self.issue(0x342), cause)
            self.assertEqual(self.issue(0x343), fault)
            self.assertEqual(self.issue(0x341, 1, 1, pc + 7), pc)
            self.assertEqual(self.value("epc"), pc + 4)
            self.sim.pulse("MRET")
            self.assertEqual(self.issue(0x300), 0x88)
        self.trap(0x80000000, 2, MASK)
        self.trap(0x80000120, 7, 0x1000)
        self.assertEqual(self.issue(0x300), 0x1800)
        self.assertEqual(self.issue(0x342, 3, 1, 5), 7)
        self.assertEqual(self.issue(0x342), 2)
        self.assertEqual(self.issue(0x343, 2, 1, 3), 0x1000)
        self.assertEqual(self.issue(0x343), 0x1003)
        self.sim.pulse("MRET")
        self.assertEqual(self.issue(0x300), 0x80)

    def test_user_access_and_time(self):
        self.sim.step(**drive("TIME", 0x01234567A1B2C3D4, 64))
        self.assertEqual(self.bit("machine"), 1)
        self.assertEqual(self.issue(0xC01), 0xA1B2C3D4)
        self.assertEqual(self.issue(0xC81), 0x01234567)
        for csr in (0xC01, 0xC81):
            for f3, field in ((1, 0), (5, 0), (2, 1), (3, 1), (6, 1), (7, 1)):
                self.sim.step(**drive("IR", instruction(csr, f3, field)))
                self.assertEqual(self.bit("valid"), 0)
        self.issue(0x340, 1, 1, 0xABCD)
        self.issue(0x300, 1, 1, 0)
        self.sim.pulse("MRET")
        self.assertEqual(self.bit("machine"), 0)
        for csr in (
            0x300,
            0x304,
            0x305,
            0x306,
            0x340,
            0x341,
            0x342,
            0x343,
            0x344,
            0xF14,
            0xC01,
            0xC81,
        ):
            for f3, field in ((2, 0), (1, 1)):
                self.sim.step(**drive("IR", instruction(csr, f3, field)), **drive("RS1_", MASK))
                self.assertEqual(self.bit("valid"), 0)
                self.sim.pulse("WRITE")
        self.trap(0x80000044, 8, 0)
        self.assertEqual(self.bit("machine"), 1)
        self.assertEqual(self.issue(0x340), 0xABCD)
        self.assertEqual(self.issue(0x300), 0)
        self.assertEqual(self.issue(0x342), 8)
        self.issue(0x306, 1, 1, MASK)
        self.assertEqual(self.issue(0x306), 2)
        self.sim.pulse("MRET")
        self.assertEqual(self.bit("machine"), 0)
        self.assertEqual(self.issue(0xC01), 0xA1B2C3D4)
        self.assertEqual(self.issue(0xC81), 0x01234567)
        self.sim.step(RESET_N=0)
        self.assertEqual(self.bit("machine"), 1)

    def test_timer_wake_and_interrupt(self):
        self.sim.step(MTIP=1)
        self.assertEqual(self.issue(0x344, 1, 1, 0), 0x80)
        self.assertEqual(self.issue(0x344), 0x80)
        self.assertEqual((self.bit("wake"), self.bit("irq")), (0, 0))
        self.issue(0x304, 1, 1, 0x80)
        self.assertEqual((self.bit("wake"), self.bit("irq")), (1, 0))
        self.issue(0x300, 6, 8)
        self.assertEqual((self.bit("wake"), self.bit("irq")), (1, 1))
        self.trap(0x8000000C, 0x80000007, 0)
        self.assertEqual((self.bit("wake"), self.bit("irq")), (1, 0))
        self.assertEqual(self.issue(0x342), 0x80000007)
        self.assertEqual(self.issue(0x300), 0x1880)
        self.sim.pulse("MRET")
        self.assertEqual((self.bit("machine"), self.bit("irq")), (1, 1))
        self.issue(0x300, 1, 1, 0)
        self.assertEqual(self.bit("irq"), 0)
        self.sim.pulse("MRET")
        # Machine interrupts are globally enabled in U mode regardless of MIE.
        self.assertEqual((self.bit("machine"), self.bit("irq")), (0, 1))
        self.trap(0x80000010, 0x80000007, 0)
        self.assertEqual(self.issue(0x300), 0)
        self.sim.step(MTIP=0)
        self.assertEqual((self.bit("wake"), self.bit("irq")), (0, 0))
        self.assertEqual(self.issue(0x344), 0)

    def test_vector_pin_fault(self):
        damaged = copy.deepcopy(self.board)
        bank = next(chip for chip in damaged["chips"] if chip["pins"].get("1Q") == "CSR_VEC_WR0")
        bank["pins"]["1D"] = "GND"
        self.sim = Simulator(damaged)
        self.sim.step(RESET_N=1)
        self.issue(0x305, 1, 1, 0x80000004)
        self.assertEqual(self.value("vector"), 0x80000000)


if __name__ == "__main__":
    unittest.main()
