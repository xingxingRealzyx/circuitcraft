"""Pin-level I²C command/sense and PS/2 receive tests, including asynchronous edges."""

import unittest

from check74 import Simulator, Z, drive, word
from hc_fast import install
from hc_net import Circuit
import hc_i2c
import hc_ps2


def assemble(module):
    c = Circuit()
    db = c.bus("DB")
    wr = c.bus("WR", 4)
    rd = c.bus("RD", 4)
    reads, inputs, outputs = module.build(c, db, wr, rd)
    install(c, overlap=True)
    board = c.finish(["RESET_N", "CLK"] + inputs + db + rd + wr, outputs)
    sim = Simulator(board)
    sim.step(**{i: 1 for i in inputs})
    sim.step(RESET_N=1)
    return sim, lambda reg: word([sim.v[bit] for bit in reads[reg]])


class OpenDrain(unittest.TestCase):
    def setUp(self):
        self.s, self.read = assemble(hc_i2c)

    def pins(self, command, stretch=False, slave_low=False):
        self.s.step(**drive("DB", command))
        self.s.pulse("WR0")
        scl, sda = (self.s.v[name] for name in ("I2C_SCL_OD", "I2C_SDA_OD"))
        self.assertEqual((scl, sda), (Z if command & 1 else 0, Z if command & 2 else 0))
        self.assertEqual(self.read(0), command & 3)
        # External jumpers and pull-ups. A peer may pull either wire low
        # but never drive a one in contention with the board.
        self.s.step(
            I2C_SCL_IN=int(scl == Z and not stretch), I2C_SDA_IN=int(sda == Z and not slave_low)
        )
        self.s.pulse("CLK")
        self.s.pulse("CLK")
        return self.read(1)

    def test_reset_and_pin_isolation(self):
        self.assertEqual(self.read(0), 3)
        self.assertEqual(self.read(1), 3)
        for command in (3, 1, 0, 2, 0xFFFFFFFF, 0):
            self.assertEqual(self.pins(command), command & 3)
        self.s.step(RESET_N=0)
        self.assertEqual(self.s.v["I2C_SCL_OD"], Z)
        self.assertEqual(self.s.v["I2C_SDA_OD"], Z)
        self.assertEqual(self.read(0), 3)

    def test_ack_stretch_restart_and_slave_data(self):
        self.assertEqual(self.pins(3), 3)
        self.assertEqual(self.pins(1), 1)  # start
        self.assertEqual(self.pins(0), 0)
        for bit in range(7, -1, -1):
            setup = ((0xA0 >> bit) & 1) << 1
            self.assertEqual(self.pins(setup), setup)
            self.assertEqual(self.pins(setup | 1), setup | 1)
            self.assertEqual(self.pins(setup), setup)
        self.assertEqual(self.pins(2, slave_low=True), 0)
        self.assertEqual(self.pins(3, stretch=True, slave_low=True), 0)
        # No further writes while the slave stretches SCL.
        self.s.step(I2C_SCL_IN=1)
        self.s.pulse("CLK")
        self.assertEqual(self.read(1), 0)
        self.s.pulse("CLK")
        self.assertEqual(self.read(1), 1)  # ACK
        self.assertEqual(self.pins(2), 2)
        self.assertEqual(self.pins(3), 3)
        self.assertEqual(self.pins(1), 1)  # repeated start
        self.pins(0)
        for bit in range(7, -1, -1):
            setup = ((0xA1 >> bit) & 1) << 1
            self.pins(setup)
            self.pins(setup | 1)
            self.pins(setup)
        self.pins(2, slave_low=True)
        self.assertEqual(self.pins(3, slave_low=True), 1)
        self.pins(2, slave_low=True)
        received = 0
        for level in (1, 0, 1, 1, 0, 1, 0, 0):
            self.pins(2, slave_low=not level)
            received = (received << 1) | (self.pins(3, slave_low=not level) >> 1)
            self.pins(2, slave_low=not level)
        self.assertEqual(received, 0xB4)
        self.pins(2)
        self.assertEqual(self.pins(3), 3)  # no ACK after the last received byte
        self.pins(2)
        self.pins(0)
        self.pins(1)
        self.assertEqual(self.pins(3), 3)  # stop


def frame(byte, start=0, parity_error=0, stop=1):
    data = [(byte >> i) & 1 for i in range(8)]
    return [start, *data, 1 ^ (sum(data) & 1) ^ parity_error, stop]


class Keyboard(unittest.TestCase):
    def setUp(self):
        self.s, self.read = assemble(hc_ps2)

    def ticks(self, n):
        for _ in range(n):
            self.s.pulse("CLK")

    def send(self, bits, half=15):
        for value in bits:
            self.s.step(PS2_DATA=value)
            self.ticks(half // 2)
            self.s.step(PS2_CLK=0)
            self.ticks(half)
            self.s.step(PS2_CLK=1)
            self.ticks(half - half // 2)
        self.s.step(PS2_DATA=1)

    def pop(self):
        value = self.read(0)
        self.s.pulse("RD0")
        self.assertEqual(self.read(0), value)
        self.ticks(1)
        return value

    def clear(self):
        self.s.pulse("WR2")
        self.ticks(1)

    def test_make_break_and_empty(self):
        self.assertEqual((self.read(1), self.pop()), (0, 0))
        for byte in (0xE0, 0x75, 0xE0, 0xF0, 0x75):
            self.send(frame(byte), half=25)
        for byte in (0xE0, 0x75, 0xE0, 0xF0, 0x75):
            self.assertEqual(self.read(1), 1)
            self.assertEqual(self.pop(), byte)
        self.assertEqual((self.read(1), self.pop()), (0, 0))

    def test_noise_parity_timeout_and_reset(self):
        for args in (dict(start=1), dict(stop=0), dict(parity_error=1)):
            self.send(frame(0x42, **args))
            self.assertEqual(self.read(1), 2)
            self.clear()
            self.assertEqual(self.read(1), 0)
        self.send([0, 1, 1])
        self.ticks(260)
        self.assertEqual(self.read(1), 2)
        self.send(frame(0xA5))
        self.assertEqual(self.read(1), 3)
        self.clear()
        self.assertEqual(self.pop(), 0xA5)
        self.send(frame(0x00))
        self.assertEqual(self.read(1), 1)
        self.s.step(RESET_N=0)
        self.assertEqual(self.read(1), 0)
        self.assertEqual(self.read(0), 0)

    def test_fifo_full_and_same_edge_replace(self):
        for byte in range(9):
            self.send(frame(byte))
        self.assertEqual(self.read(1), 5)
        self.clear()
        self.assertEqual(self.read(1), 1)
        self.send(frame(0xFE)[:-1])
        self.s.step(PS2_CLK=0, PS2_DATA=1)
        self.ticks(2)
        self.assertEqual(self.pop(), 0)  # remove head as the stop bit arrives
        self.assertEqual(self.read(1), 1)
        self.assertEqual([self.pop() for _ in range(8)], [1, 2, 3, 4, 5, 6, 7, 0xFE])
        self.assertEqual(self.read(1), 0)


class InputsOnBoard(unittest.TestCase):
    def test_mmio_through_real_registers(self):
        from hc_cpu import build
        from hc_bench import run
        from hc_cross import br
        from test_hc_cpu import OFF, binary, imm, store
        from test_hc_backplane import TREE, lui, lw

        # Write/read both I2C registers, then poll for one good PS/2 word
        # and a second (intentionally malformed) frame, clearing the error.
        code = [
            lui(1, 0x12000000),
            imm(2, 1),
            store(2, 1, 0x200),
            lw(3, 1, 0x200),
            lw(4, 1, 0x204),
            imm(2, 3),
            store(2, 1, 0x200),
            lw(5, 1, 0x200),
            lw(6, 1, 0x204),
            lw(7, 1, 0x304),
            br(7, 0, 0, -4),
            lw(8, 1, 0x300),
            lw(9, 1, 0x304),
            lw(10, 1, 0x304),
            br(10, 0, 0, -4),
            store(0, 1, 0x308),
            lw(11, 1, 0x304),
        ]
        b = build(
            binary(code + OFF),
            rx=True,
            fast=True,
            divider=8,
            dtb=TREE,
            pipeline=True,
            expansion=True,
            scrub=False,
        )

        class Pins:
            stream = frame(0x5A) + frame(0x42, parity_error=1)

            def observe(self, tick, s):
                if tick % 2 == 0:
                    return
                # 15.625 kHz wire clock, 32 CPU clocks per PS/2 bit.
                pos, phase = divmod(tick // 2, 32)
                clk = 1 if pos >= len(self.stream) else int(not (8 <= phase < 24))
                data = self.stream[pos] if pos < len(self.stream) else 1
                # A peer holds SCL low even while the board releases it.
                s.step(
                    PS2_CLK=clk, PS2_DATA=data, I2C_SCL_IN=0, I2C_SDA_IN=int(s.v["I2C_SDA_OD"] == Z)
                )

        r = run(b, limit=1000, wave=Pins())
        self.assertEqual(r["halt"], "poweroff")
        self.assertFalse(r["traps"])
        self.assertEqual(r["registers"][3:12], [1, 0, 3, 2, 1, 0x5A, 0, 2, 0])


if __name__ == "__main__":
    unittest.main()
