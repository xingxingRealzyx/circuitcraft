"""Boot real, independent RV32 byte images using only board connector inputs."""

import copy
import json
import unittest

from check74 import BASE, Simulator
from hc_audit import audit
from hc_bench import run
from hc_cpu import build
from hc_memory import ROM_BASE


def imm(rd, value, src=0, op=0x13, f=0):
    return ((value & 4095) << 20) | (src << 15) | (f << 12) | (rd << 7) | op


def csr(addr, rd, src=0, f=2):
    return imm(rd, addr, src, 0x73, f)


def store(src, addr=1, disp=0, f=2):
    bits = ((disp & 0xFE0) << 20) | (src << 20)
    return bits | (addr << 15) | (f << 12) | ((disp & 31) << 7) | 0x23


def atomic(fun, rd, src):
    return (fun << 27) | (src << 20) | (1 << 15) | 0x202F | (rd << 7)


def binary(program):
    return b"".join(x.to_bytes(4, "little") for x in program)


OFF = [0x11100FB7, 0x00005E37, imm(28, 0x555, 28), store(28, 31)]
MRET = 0x30200073
VECTOR = [0x217, imm(4, 64, 4), csr(0x305, 0, 4, 1)]  # mtvec = base + 64


class BoardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.smoke = build((BASE / "smoke/smoke.bin").read_bytes())

    def execute(self, program, rx=()):
        board = build(binary(program), rx=bool(rx))
        audit(board)
        result = run(board, rx_bits=rx)
        self.assertEqual(result["halt"], "poweroff", result["traps"])
        return result

    def test_power_on_and_unmodified_smoke(self):
        board = json.loads(json.dumps(self.smoke))
        info = audit(board)
        self.assertEqual(info["shared_nets"], 96)
        self.assertFalse(info["warnings"])
        self.assertEqual(len(set(board["datapath_inputs"])), 67)
        self.assertEqual(len(set(board["opcode_outputs"])), 12)
        self.assertEqual(len(info["interface"]), 79)
        self.assertEqual(board["ports"]["inputs"], ["CLK", "RESET_N"])
        self.assertEqual(board["ports"]["inout"], [])
        self.assertEqual(board["rom_bytes"], 110)
        r = run(board)
        self.assertEqual((r["halt"], r["retired"], r["uart"]), ("poweroff", 63, "TTL32_OK\n"))
        self.assertEqual(r["bus"], {"beats": 87, "fetch": 63, "split": 2})
        self.assertEqual([r["registers"][i] for i in (7, 28, 30)], [2368] * 3)
        self.assertEqual([r["trace"][i]["byte_enable"] for i in (7, 8, 10, 11)], [8, 7, 8, 7])
        self.assertEqual(r["clock_edges"]["IR_CLK"], 63)
        self.assertEqual(r["states"]["S_M_TICK"], 32)
        self.assertTrue(all(r["clock_edges"][f"X{i}_CLK"] >= 1 for i in range(1, 32)))
        self.assertFalse(r["traps"])

    def test_reset_and_external_access(self):
        s = Simulator(self.smoke)
        for pin in ["PC_CLK", "WCLK", "RSEL0", "DB2", "IR0", "D15", "S_WB"]:
            with self.assertRaisesRegex(ValueError, "testbench port"):
                s.step(**{pin: 1})
        for target in ("S_M_TICK", "S_W0", "S_FETCH_DATA", "S_WB"):
            s.step(RESET_N=1)
            for i in range(300):
                s.pulse("CLK")
                if s.v[target]:
                    break
            self.assertEqual(s.v[target], 1)
            s.step(RESET_N=0)
            self.assertEqual([n for n in self.smoke["states"] if s.v[n]], ["S_RESET"])
            for name in ("D", "DB", "RB"):
                s.drivers_on(name, 0)
            s.pulse("CLK")
            self.assertTrue(s.v["S_RESET"])

    def test_corrupt_one_memory_pin_changes_execution(self):
        board = copy.deepcopy(self.smoke)
        chip = next(chip for chip in board["chips"] if chip["pins"].get("7Q") == "MEM_RAM_0_3_6")
        chip["pins"]["7D"] = "GND"
        audit(board)  # Still physically connected, but one data bit is lost.
        r = run(board)
        self.assertEqual((r["registers"][7], r["registers"][30]), (0x940, 0x900))
        self.assertEqual((r["halt"], r["uart"]), ("reboot", ""))

    def test_jal_jalr_and_branches(self):
        # JAL +12; return via the odd address x5+1. Skip an invalid opcode.
        prog = [
            0x00C002EF,
            imm(7, -1),
            0x00C0006F,
            imm(6, 1, 5, 0x67),
            0xFFFFFFFF,
            imm(8, 1),
            0x0083C463,
            0xFFFFFFFF,
            0x00746463,
            0xFFFFFFFF,
            imm(0, 123),
        ]
        r = self.execute(prog + OFF)
        self.assertEqual(r["registers"][5:9], [ROM_BASE + 4, ROM_BASE + 16, 0xFFFFFFFF, 1])
        self.assertEqual(r["registers"][0], 0)
        self.assertFalse(r["traps"])

    def test_multiply_divide_dependencies(self):
        prog = [imm(1, -99), imm(2, 8)]
        for f in range(8):
            prog.append(imm(f + 3, 0x22, 1, 0x33, f))
        r = self.execute(prog + OFF)
        self.assertEqual(
            r["registers"][3:11], [x & 0xFFFFFFFF for x in (-792, -1, -1, 7, -12, 536870899, -3, 5)]
        )

    def test_atomic_round_trip(self):
        prog = [
            0x800010B7,
            imm(2, 42),
            store(2),
            imm(3, 8),
            atomic(2, 4, 0),
            atomic(3, 5, 3),
            atomic(3, 6, 2),
            atomic(0, 7, 2),
            atomic(1, 8, 2),
            imm(9, 0, 1, 3, 2),
        ]
        r = self.execute(prog + OFF)
        self.assertEqual(r["registers"][4:10], [42, 0, 1, 8, 50, 42])

    def test_machine_to_user_and_ecall(self):
        # MRET to user space, ECALL to the handler. Read captured cause/PC.
        prog = VECTOR + [0x297, imm(5, 20, 5), csr(0x341, 0, 5, 1), csr(0x300, 0, 0, 1), MRET, 0x73]
        handler = [csr(0x342, 6), csr(0x341, 7), csr(0x300, 8)]
        r = self.execute(prog + [0] * (16 - len(prog)) + handler + OFF)
        self.assertEqual(r["registers"][6:9], [8, ROM_BASE + 32, 0])
        self.assertEqual(r["traps"], [dict(pc=ROM_BASE + 32, tval=0, cause=8)])

    def test_timer_wfi_trap_and_return(self):
        prog = VECTOR + [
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
        handler = [csr(0x342, 6), csr(0x341, 7), csr(0x304, 0, 0, 1), MRET]
        r = self.execute(prog + OFF + handler)
        self.assertEqual(r["registers"][6:8], [0x80000007, ROM_BASE + 44])
        self.assertEqual(r["registers"][9], 17)
        self.assertGreater(r["states"]["S_SLEEP"], 20)
        self.assertEqual(r["traps"], [dict(pc=ROM_BASE + 44, tval=0, cause=0x80000007)])

    def test_serial_receive_and_transmit(self):
        prog = [
            0x100000B7,
            imm(2, 5, 1, 3, 4),
            imm(3, 0, 1, 3, 4),
            store(3, f=0),
            imm(4, 5, 1, 3, 4),
        ]
        rx = [0] + [(0xA5 >> i) & 1 for i in range(8)] + [1]
        r = self.execute(prog + OFF, rx)
        self.assertEqual(r["registers"][2:5], [0x61, 0xA5, 0x60])
        self.assertEqual(r["uart"], "\xa5")

    def test_traps_never_retire(self):
        for program, code, value in [
            ([0xFFFFFFFF], 2, 0xFFFFFFFF),
            ([0x73], 11, 0),
            ([0x100073], 3, ROM_BASE),
            ([0x002002EF], 0, ROM_BASE + 2),
            ([imm(1, 32, 0, 3, 2)], 5, 32),
            ([store(2, 0)], 7, 0),
            ([imm(1, 1), atomic(2, 3, 0)], 4, 1),
            ([imm(1, 3), atomic(0, 3, 2)], 6, 3),
            ([0x100000B7, atomic(0, 3, 2)], 7, 0x10000000),
            ([0x800000B7, atomic(2, 3, 0)], 5, ROM_BASE),
            ([0x100000B7, atomic(3, 3, 2)], 7, 0x10000000),
        ]:
            with self.subTest(program=program):
                r = run(build(binary(program)), 300)
                self.assertEqual(r["halt"], "unhandled_trap")
                self.assertEqual(r["retired"], len(program) - 1)
                self.assertEqual(
                    r["traps"], [dict(pc=ROM_BASE + 4 * (len(program) - 1), cause=code, tval=value)]
                )


if __name__ == "__main__":
    unittest.main()
