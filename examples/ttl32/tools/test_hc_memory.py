"""Exercise the actual 245/574 data path and serial pin with external strobes."""

import copy
import unittest

from check74 import MASK, Simulator, X, drive, word
from hc_memory import (
    MSIP,
    MTIME,
    MTIMECMP,
    RAM_BASE,
    RAM_BYTES,
    ROM_BASE,
    SYSCON,
    UART_BASE,
    build,
)
from hc_net import Circuit


def assembly(image, source="RB", rx="VCC", *, linux=False):
    c = Circuit()
    c.section = "memory"
    c.passives()  # Board pulls only. Circuit.finish adds each IC's bypass cap.
    control = ["FETCH", "READ", "WRITE", "SECOND", "SAMPLE", "CLK", "RESET_N"]
    operand = None if source == "RB" else c.bus(source)
    fn = c.bus("FN", 3)
    ports = build(c, image, *control[:5], fn, store_data=operand, rx=rx, linux=linux)
    # Stand in for the base board's D-to-DB 245s on writes.
    oe_n = [c.not_(c.and_("WRITE", bit)) for bit in ports["lanes"]]
    c.transceiver(c.bus("D"), c.bus("DB"), oe_n)
    pins = control + fn + c.bus("ADDR") + c.bus(source)
    if linux:
        pins.extend(c.bus("DRAM_Q"))
    if rx != "VCC":
        pins.append(rx)
    return c.finish(pins, c.bus("DB") + ports["load_result"]), ports


class Memory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.image = bytes((i * 67 + 43) & 255 for i in range(205))
        cls.board, cls.ports = assembly(cls.image)

    def setUp(self):
        self.sim = Simulator(self.board)
        self.sim.step(RESET_N=1)

    def bit(self, name):
        return self.sim.v[self.ports[name]]

    def value(self, name):
        return word([self.sim.v[pin] for pin in self.ports[name]])

    def beat(self, op, addr, fn, mask, data=0, second=0, fault=0, db=None, sram=False):
        sim = self.sim
        sim.step(**drive("ADDR", addr), **drive("FN", fn, 3), **drive("RB", data), SECOND=second)
        sim.step(**{op: 1})
        self.assertEqual(self.bit("fault"), fault)
        self.assertEqual(self.value("address"), ((addr & ~3) + second * 4) & MASK)
        self.assertEqual(self.value("lanes"), mask)
        self.assertEqual(self.bit("ram_read"), int(sram and op != "WRITE"))
        self.assertEqual(self.bit("ram_write"), 0)
        sim.drivers_on("DB", mask)
        sim.drivers_on("D", 15 if op == "WRITE" and mask else 0)
        if db is not None:
            self.assertEqual(sim.bus("DB"), db)
        if op != "FETCH":
            sim.step(SAMPLE=1)
            self.assertEqual(self.bit("ram_write"), int(sram and op == "WRITE"))
            sim.step(SAMPLE=0)
            self.assertEqual(self.bit("ram_write"), 0)
        sim.step(**{op: 0})
        self.assertEqual(self.bit("fault"), 0)
        self.assertEqual(self.bit("ram_read"), 0)
        sim.drivers_on("DB", 0)
        sim.drivers_on("D", 0)

    def linux_board(self):
        # Directly stimulate the memory chip pins. There is no RAM model here.
        board, self.ports = assembly(b"", rx="RX", linux=True)
        self.sim = Simulator(board)
        self.sim.step(RX=1, RESET_N=1)

    def test_linux_sram(self):
        self.linux_board()
        self.sim.step(**drive("DRAM_Q", 0x71D15CC2))
        end = 0x84000000
        for addr in (0x80000000, 0x80001000, 0x81FFFFFC, 0x82000000, end - 4):
            self.beat("FETCH", addr, 7, 15, db=0x71D15CC2, sram=True)
            self.assertEqual(self.bit("ram"), 1)
            self.beat("WRITE", addr, 2, 15, data=0xDEADBEEF, db=0xDEADBEEF, sram=True)
        self.beat("WRITE", end - 1, 0, 8, data=0xA5, db=0xA5000000, sram=True)
        self.beat("READ", end - 1, 4, 8, db=0x71000000, sram=True)
        self.assertEqual(self.value("load_result"), 0x71)
        # Decode a split word across the middle of RAM, including the carry.
        addr = 0x81FFFFFF
        data = 0xD8C3B271
        self.beat("WRITE", addr, 2, 8, data=data, db=0x71000000, sram=True)
        self.beat("WRITE", addr, 2, 7, data=data, db=0xD8C3B2, second=1, sram=True)
        self.beat("READ", addr, 2, 8, db=0x71000000, sram=True)
        self.sim.step(**drive("DRAM_Q", 0x66D8C3B2))
        self.beat("READ", addr, 2, 7, db=0xD8C3B2, second=1, sram=True)
        self.assertEqual(self.value("load_result"), data)
        for addr in (0x7FFFFFFC, end, 0xC0000000):
            self.beat("FETCH", addr, 0, 0, fault=1)
            self.beat("READ", addr, 2, 0, fault=1)
            self.beat("WRITE", addr, 2, 0, fault=1)
            self.assertEqual(self.bit("ram"), 0)
        for phase in (0, 1):
            self.beat("WRITE", end - 3, 2, 0, second=phase, fault=1)
            self.beat("READ", end - 1, 1, 0, second=phase, fault=1)
            self.assertEqual(self.bit("ram"), 0)

    def test_linux_timer_and_system(self):
        self.linux_board()
        self.beat("READ", MSIP, 2, 15, db=0)
        self.beat("WRITE", MSIP, 2, 15, data=0)
        self.beat("WRITE", MSIP, 2, 15, data=1, fault=1)
        self.beat("WRITE", MTIMECMP, 2, 15, data=1)
        self.beat("WRITE", MTIMECMP + 4, 2, 15, data=0)
        for _ in range(511):
            self.sim.pulse("CLK")
        self.beat("READ", MTIME, 2, 15, db=0)
        self.assertEqual(self.bit("timer_irq"), 0)
        self.sim.pulse("CLK")
        self.beat("READ", MTIME, 2, 15, db=1)
        self.assertEqual(self.bit("timer_irq"), 1)
        self.beat("WRITE", MTIMECMP + 4, 2, 15, data=MASK)
        self.assertEqual(self.bit("timer_irq"), 0)
        self.beat("READ", SYSCON, 2, 15, db=0)
        self.beat("WRITE", SYSCON, 2, 15, data=0x5555)
        self.assertEqual(self.bit("poweroff"), 1)

    def test_linux_uart(self):
        self.linux_board()

        def read(offset, value):
            mask = 1 << (offset % 4)
            self.beat("READ", UART_BASE + offset, 4, mask, db=value << (8 * (offset % 4)))
            self.assertEqual(self.value("load_result"), value)

        def write(offset, value):
            self.beat("WRITE", UART_BASE + offset, 0, 1 << (offset % 4), data=value)

        for offset, value in enumerate((0, 0, 1, 0, 0, 0x60, 0, 0)):
            read(offset, value)
        for offset, value in [(1, 1), (4, 0x1A), (7, 0xC9), (3, 0x83), (0, 42), (1, 3)]:
            write(offset, value)
            read(offset, value)
        self.assertEqual(self.bit("busy"), 0)
        for bit in [0] + [(0x5E >> i) & 1 for i in range(8)] + [1]:
            self.sim.step(RX=bit)
            self.sim.pulse("CLK")
        read(5, 0x61)
        read(2, 4)
        read(0, 42)  # DLAB read must preserve pending RX.
        write(3, 3)
        read(1, 1)
        read(0, 0x5E)
        read(2, 1)
        read(5, 0x60)
        for offset in (6, 8, 255):
            write(offset, 0xAA)
            read(offset, 0)
        self.beat("READ", UART_BASE + 256, 4, 0, fault=1)
        self.beat("WRITE", UART_BASE, 1, 0, fault=1)
        write(0, 0xA6)
        self.assertEqual(self.bit("busy"), 1)
        for bit in [0] + [(0xA6 >> i) & 1 for i in range(8)] + [1]:
            self.sim.pulse("CLK")
            self.assertEqual(self.bit("tx"), bit)
        self.sim.pulse("CLK")
        read(5, 0x60)

    def test_rom(self):
        padded = self.image.ljust(256, bytes(1))
        for i in range(0, 256, 4):
            self.beat("FETCH", ROM_BASE + i, 7, 15, db=int.from_bytes(padded[i : i + 4], "little"))
        self.beat("READ", ROM_BASE + 3, 2, 8)
        self.beat("READ", ROM_BASE + 3, 2, 7, second=1)
        self.assertEqual(self.value("load_result"), int.from_bytes(self.image[3:7], "little"))
        with self.assertRaises(ValueError):
            assembly(bytes(4097))

    def test_unknown_bytes_and_hold(self):
        self.beat("READ", RAM_BASE, 2, 15)
        self.assertEqual([self.sim.v[k] for k in self.ports["load_result"]], [X] * 32)
        self.beat("WRITE", RAM_BASE + 2, 0, 4, data=0xF9)
        self.beat("READ", RAM_BASE + 2, 0, 4, db=0x00F90000)
        self.assertEqual(self.value("load_result"), 0xFFFFFFF9)
        self.beat("FETCH", ROM_BASE, 2, 15)
        self.beat("WRITE", RAM_BASE + 7, 0, 8, data=0xA3)
        self.assertEqual(self.value("load_result"), 0xFFFFFFF9)
        self.beat("READ", RAM_BASE + 2, 4, 4)
        self.assertEqual(self.value("load_result"), 0xF9)
        self.beat("READ", RAM_BASE + 1, 4, 2)
        self.assertEqual([self.sim.v[k] for k in self.ports["load_result"]], [X] * 8 + [0] * 24)

    def test_every_alignment_and_width(self):
        for fn in range(3):
            for offset in range(4):
                with self.subTest(fn=fn, offset=offset):
                    n = 1 << fn
                    mask = ((1 << n) - 1) << offset
                    addr = RAM_BASE + offset
                    payload = bytes([0x82, 0x91, 0xCE, 0xBF])[:n]
                    data = int.from_bytes(payload, "little")
                    for i in (0, 4):
                        self.beat("WRITE", RAM_BASE + i, 2, 15, data=MASK)
                    for op, code in [
                        ("WRITE", fn),
                        ("READ", fn),
                        ("READ", fn + 4 if fn < 2 else 2),
                    ]:
                        for phase in range(1 + bool(mask >> 4)):
                            lanes = (mask >> (4 * phase)) & 15
                            bus = ((data << (offset * 8)) >> (32 * phase)) & MASK
                            self.beat(op, addr, code, lanes, data, phase, db=bus)
                            self.assertEqual(self.bit("split"), int(mask > 15))
                        if op == "READ":
                            expected = int.from_bytes(payload, "little", signed=code < 4)
                            self.assertEqual(self.value("load_result"), expected & MASK)
                    expected = bytes([255]) * offset + payload + bytes([255]) * (8 - offset - n)
                    for i in (0, 4):
                        self.beat(
                            "FETCH",
                            RAM_BASE + i,
                            7,
                            15,
                            db=int.from_bytes(expected[i : i + 4], "little"),
                        )

    def test_faults_do_not_partially_store(self):
        end = RAM_BASE + RAM_BYTES
        self.beat("WRITE", end - 4, 2, 15, data=0xCAFEBABE)
        for second in (0, 1):
            self.beat("WRITE", end - 3, 2, 0, data=MASK, second=second, fault=1)
            self.beat("READ", end - 1, 1, 0, second=second, fault=1)
        self.beat("FETCH", end - 4, 0, 15, db=0xCAFEBABE)
        self.beat("FETCH", ROM_BASE + 2, 0, 0, fault=1)
        self.beat("FETCH", ROM_BASE + 256, 0, 0, fault=1)
        self.beat("READ", 0x00001000, 2, 0, fault=1)
        self.beat("WRITE", ROM_BASE, 2, 0, fault=1)
        self.beat("WRITE", RAM_BASE, 4, 0, fault=1)
        self.beat("READ", RAM_BASE, 6, 0, fault=1)
        self.beat("WRITE", UART_BASE, 2, 0, fault=1)
        self.beat("WRITE", SYSCON, 2, 15, data=0xDEAD5555, fault=1)
        self.assertEqual(self.bit("poweroff"), 0)
        self.assertEqual(self.bit("busy"), 0)

    def test_split_store_uses_both_banks(self):
        # Ground one data input in either half of the split write. Neither
        # a cached write value nor a host memory copy can mask this fault.
        for pin, expected in [("MEM_RAM_0_3_6", 0x900), ("MEM_RAM_1_0_3", 0x140)]:
            board = copy.deepcopy(self.board)
            data = int(pin[-1]) + 1
            bank = next(chip for chip in board["chips"] if chip["pins"].get(f"{data}Q") == pin)
            bank["pins"][f"{data}D"] = "GND"
            self.sim = Simulator(board)
            self.sim.step(RESET_N=1)
            self.beat("WRITE", RAM_BASE + 3, 2, 8, data=0x940, db=0x40000000)
            self.beat("WRITE", RAM_BASE + 3, 2, 7, data=0x940, second=1, db=9)
            self.beat("READ", RAM_BASE + 3, 2, 8)
            self.beat("READ", RAM_BASE + 3, 2, 7, second=1)
            self.assertEqual(self.value("load_result"), expected)

    def test_serial_pin(self):
        for data in (0x00, 0x95, 0xFF):
            self.assertEqual(self.bit("tx"), 1)
            self.beat("READ", UART_BASE + 5, 4, 2, db=0x6000)
            self.sim.step(**drive("ADDR", UART_BASE), **drive("FN", 0, 3), **drive("RB", data))
            self.sim.step(WRITE=1)
            self.sim.step(SAMPLE=1)
            self.assertEqual((self.bit("busy"), self.bit("tx")), (1, 1))
            self.sim.step(CLK=1)
            self.sim.step(SAMPLE=0)
            self.sim.step(WRITE=0, CLK=0)
            self.assertEqual((self.bit("busy"), self.bit("tx")), (1, 0))
            self.beat("READ", UART_BASE + 5, 4, 2, db=0)
            for bit in [(data >> i) & 1 for i in range(8)] + [1]:
                self.sim.pulse("CLK")
                self.assertEqual((self.bit("busy"), self.bit("tx")), (1, bit))
            self.sim.pulse("CLK")
            self.assertEqual((self.bit("busy"), self.bit("tx")), (0, 1))

    def test_timer_compare_and_reset(self):
        self.assertEqual((self.value("time"), self.bit("timer_irq")), (0, 0))
        for half in (0, 4):
            self.beat("READ", MTIMECMP + half, 2, 15, db=MASK)
            self.beat("READ", MTIME + half, 2, 15, db=0)
        self.beat("WRITE", MTIMECMP, 2, 15, data=3)
        self.beat("READ", MTIMECMP + 4, 2, 15, db=MASK)
        self.beat("WRITE", MTIMECMP + 4, 2, 15, data=0)
        self.beat("READ", MTIMECMP, 2, 15, db=3)
        for tick in range(1, 5):
            self.sim.pulse("CLK")
            self.assertEqual((self.value("time"), self.bit("timer_irq")), (tick, int(tick >= 3)))
            self.beat("READ", MTIME, 2, 15, db=tick)
        self.beat("WRITE", MTIMECMP + 4, 2, 15, data=1)
        self.assertEqual(self.bit("timer_irq"), 0)
        self.beat("WRITE", MTIMECMP + 4, 2, 15, data=0)
        self.assertEqual(self.bit("timer_irq"), 1)
        self.sim.step(RESET_N=0)
        self.sim.pulse("CLK")
        self.assertEqual((self.value("time"), self.bit("timer_irq")), (0, 0))
        self.sim.step(RESET_N=1)
        for half in (0, 4):
            self.beat("READ", MTIMECMP + half, 2, 15, db=MASK)
        self.beat("WRITE", MTIME, 2, 0, data=123, fault=1)
        self.beat("WRITE", MTIMECMP + 2, 2, 0, data=456, fault=1)
        self.beat("WRITE", MTIMECMP, 1, 0, data=789, fault=1)
        self.beat("READ", MTIME + 1, 0, 0, fault=1)
        self.beat("READ", MTIME + 8, 2, 0, fault=1)
        self.beat("READ", MTIMECMP, 2, 15, db=MASK)

    def test_timer_carry_and_sample(self):
        # Exercise a 32/64-bit carry without advancing billions of clocks.
        # Rewire the test board's async reset inputs to preset the low bits.
        for n in (32, 64):
            board = copy.deepcopy(self.board)
            preset = set(self.ports["time"][:n])
            for chip in board["chips"]:
                if chip["model"] == "74HC74":
                    pins = chip["pins"]
                    for index in ("1", "2"):
                        if pins[index + "Q"] in preset:
                            pins[f"/{index}PRE"] = "RESET_N"
                            pins[f"/{index}CLR"] = "VCC"
            self.sim = Simulator(board)
            self.sim.step(RESET_N=1)
            self.assertEqual(self.value("time"), (1 << n) - 1)
            self.assertEqual(self.bit("timer_irq"), int(n == 64))
            self.sim.step(**drive("ADDR", MTIME), **drive("FN", 2, 3), READ=1)
            self.sim.step(SAMPLE=1)
            self.sim.step(CLK=1)
            self.sim.step(SAMPLE=0)
            self.sim.step(READ=0, CLK=0)
            self.assertEqual(self.value("load_result"), MASK)
            self.assertEqual(self.bit("timer_irq"), 0)
            self.beat("READ", MTIME, 2, 15, db=0)
            self.beat("READ", MTIME + 4, 2, 15, db=int(n == 32))

    def test_serial_input(self):
        board, self.ports = assembly(self.image, rx="RX")
        self.sim = Simulator(board)
        self.sim.step(RX=1, RESET_N=1)

        def send(data, stop=1):
            for bit in [0] + [(data >> i) & 1 for i in range(8)] + [stop]:
                self.sim.step(RX=bit)
                self.sim.pulse("CLK")

        self.beat("READ", UART_BASE, 4, 1, db=0)
        send(0xA7)
        self.assertEqual(self.bit("rx_ready"), 1)
        self.beat("READ", UART_BASE + 5, 4, 2, db=0x6100)
        send(0x11)  # Overrun preserves the original unread byte.
        self.beat("READ", UART_BASE, 0, 1, db=0xA7)
        self.assertEqual(self.value("load_result"), 0xFFFFFFA7)
        self.assertEqual(self.bit("rx_ready"), 0)
        self.beat("READ", UART_BASE + 5, 4, 2, db=0x6000)
        send(0, stop=0)
        self.assertEqual(self.bit("rx_ready"), 0)
        self.sim.step(RX=1)
        self.sim.pulse("CLK")
        for value in (0x00, 0xFF, 0x45):
            send(value)
            self.assertEqual(self.bit("rx_ready"), 1)
            self.beat("READ", UART_BASE, 4, 1, db=value)
            self.assertEqual(self.value("load_result"), value)
            self.assertEqual(self.bit("rx_ready"), 0)

        # An incoming stop bit at the end of a read must remain pending.
        send(0x21)
        for bit in [0] + [(0x4A >> i) & 1 for i in range(8)]:
            self.sim.step(RX=bit)
            self.sim.pulse("CLK")
        self.sim.step(RX=1, READ=1)
        self.sim.step(SAMPLE=1)
        self.assertEqual(self.sim.bus("DB"), 0x21)
        self.sim.step(CLK=1)
        self.sim.step(SAMPLE=0)
        self.sim.step(CLK=0, READ=0)
        self.assertEqual(self.value("load_result"), 0x21)
        self.assertEqual(self.bit("rx_ready"), 1)
        self.beat("READ", UART_BASE, 4, 1, db=0x4A)
        send(0x42)
        self.sim.step(RESET_N=0)
        self.assertEqual(self.bit("rx_ready"), 0)

    def test_system_latches(self):
        for data, action in [(0x5555, "poweroff"), (0x7777, "reboot")]:
            self.beat("WRITE", SYSCON, 2, 15, data=data)
            self.beat("READ", SYSCON, 2, 15, db=0)
            self.assertEqual(self.bit(action), 1)
            self.sim.step(RESET_N=0)
            self.assertEqual((self.bit("reboot"), self.bit("poweroff")), (0, 0))
            self.sim.step(RESET_N=1)

    def test_external_write_operand(self):
        board, ports = assembly(b"\x13", "AMO")
        sim = Simulator(board)
        sim.step(
            RESET_N=1, **drive("ADDR", RAM_BASE), **drive("AMO", 0x12345678), **drive("FN", 2, 3)
        )
        sim.step(WRITE=1)
        sim.pulse("SAMPLE")
        sim.step(WRITE=0)
        sim.step(READ=1)
        sim.pulse("SAMPLE")
        self.assertEqual(word([sim.v[n] for n in ports["load_result"]]), 0x12345678)


if __name__ == "__main__":
    unittest.main()
