"""Pin tests for individual asynchronous memory packages, with no CPU attached."""

import base64
import json
import unittest

from check74 import MODELS, X, Z
from hc_storage import STORAGE, storage_function


def bits(value, width=8):
    return tuple((value >> bit) & 1 for bit in range(width))


def pins(addr, ce=0, oe=0, we=1, data=()):
    address = bits(addr, 19) if isinstance(addr, int) else addr
    return address + (ce, oe, we) + data


def ram():
    _, _, evaluate = storage_function({"ref": "U1", "model": "SRAM512K"}, {})
    return lambda addr, ce=0, oe=0, we=1, dq=(Z,) * 8: evaluate(pins(addr, ce, oe, we, dq))


def write(chip, addr, value):
    chip(addr, oe=1, we=0)
    chip(addr, oe=1, we=1, dq=bits(value))


class Storage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.nor = {"ref": "U5", "model": "FLASH512K", "pins": {"/WE": "VCC"}}
        image = bytearray(524288)
        image[0], image[1 << 18], image[-1] = 0x01, 0xA6, 0x80
        cls.board = {"flash": {"U5": base64.b64encode(image).decode("ascii")}}

    def test_package_maps(self):
        parts = json.loads(STORAGE.read_bytes())["models"]
        # The two TSOP variants differ on pins 5, 7 and 11.
        for model, delta in (
            ("SRAM512K", ("/WE", "A15", "A14")),
            ("FLASH512K", ("A14", "/WE", "A15")),
        ):
            physical = parts[model]["pins"]
            self.assertEqual(len(set(physical)), 32)
            self.assertEqual(tuple(physical[i - 1] for i in (5, 7, 11)), delta)
            self.assertEqual(
                [physical[i - 1] for i in (8, 24, 30, 32)], ["VCC", "GND", "/CE", "/OE"]
            )
            ins, outs, _ = storage_function(dict(self.nor, model=model), self.board)
            self.assertEqual(outs, [f"DQ{i}" for i in range(8)])
            self.assertEqual(ins[:19], [f"A{i}" for i in range(19)])
            self.assertEqual(ins[19:22], ["/CE", "/OE", "/WE"])
            self.assertEqual(ins[22:], outs if model == "SRAM512K" else [])
            self.assertEqual(set(physical), set(ins + outs + ["VCC", "GND"]))
        hc245 = json.loads(MODELS.read_bytes())["models"]["74HC245"]
        self.assertEqual(parts["74HCT245"]["pins"], hc245["pins"])

    def test_nor_image_and_output_enable(self):
        _, _, read = storage_function(self.nor, self.board)
        for addr, data in ((0, 1), (1, 0), (1 << 18, 0xA6), (524287, 0x80)):
            self.assertEqual(read(pins(addr)), bits(data))
        for u in (X, Z):
            self.assertEqual(read(pins((u,) * 19)), (X,) * 8)
            self.assertEqual(read(pins(0, ce=1, oe=u)), (Z,) * 8)
            self.assertEqual(read(pins(0, ce=u, oe=1)), (Z,) * 8)
            self.assertEqual(read(pins(0, ce=u)), (X,) * 8)
            self.assertEqual(read(pins(0, oe=u)), (X,) * 8)
        with self.assertRaisesRegex(ValueError, "programming"):
            read(pins(0, we=0))

    def test_no_implicit_programming_or_padding(self):
        for payload in ({}, {"U5": "!"}, {"U5": "AA=="}, {"U6": self.board["flash"]["U5"]}):
            with self.assertRaisesRegex(ValueError, "flash"):
                storage_function(self.nor, {"flash": payload})
        with self.assertRaisesRegex(ValueError, "/WE"):
            storage_function(dict(self.nor, pins={"/WE": "WRITE_N"}), self.board)

    def test_each_chip_starts_unknown(self):
        a, b = ram(), ram()
        self.assertEqual(a(524287), (X,) * 8)
        addresses = [0] + [1 << n for n in range(19)] + [524287]
        for index, addr in enumerate(addresses):
            write(a, addr, index)
        for index, addr in enumerate(addresses):
            self.assertEqual(a(addr), bits(index))
            self.assertEqual(b(addr), (X,) * 8)
        self.assertEqual(a(3), (X,) * 8)

    def test_capture_only_on_first_rising_edge(self):
        for ce, we in ((1, 0), (0, 1), (1, 1)):
            chip = ram()
            self.assertEqual(chip(32, oe=1, we=0, dq=bits(0)), (Z,) * 8)
            self.assertEqual(chip(32, oe=1, we=0, dq=bits(9)), (Z,) * 8)
            self.assertEqual(chip(32, ce, 1, we, bits(0x5A)), (Z,) * 8)
            chip(32, ce=1, oe=1, we=1, dq=bits(7))
            self.assertEqual(chip(32), bits(0x5A))
            chip(32, ce=1, we=0, dq=bits(42))
            self.assertEqual(chip(32), bits(0x5A))

    def test_x_and_z_per_data_pin(self):
        chip = ram()
        chip(0, oe=1, we=0)
        chip(0, oe=1, dq=(Z, X, 1, 0, 0, 1, 0, 1))
        self.assertEqual(chip(0), (X, X, 1, 0, 0, 1, 0, 1))
        self.assertEqual(chip(0, oe=1), (Z,) * 8)
        self.assertEqual(chip(0, ce=1, we=X), (Z,) * 8)
        self.assertEqual(chip(0, oe=Z), (X,) * 8)

    def test_uncertain_write_only_affects_matching_locations(self):
        chip = ram()
        for i in (0, 1, 2, 3, 4, 5, 6):
            write(chip, i, 0x55)
        address = (X, 0, Z) + (0,) * 16
        self.assertEqual(chip(address), (X,) * 8)
        chip(address, oe=1, we=0)
        chip(address, oe=1, dq=bits(0xAA))
        for addr in (0, 1, 4, 5):
            self.assertEqual(chip(addr), (X,) * 8)
        for addr in (2, 3, 6):
            self.assertEqual(chip(addr), bits(0x55))
        chip(2, oe=1, we=X)
        self.assertEqual(chip(2), (X,) * 8)
        self.assertEqual(chip(3), bits(0x55))

    def test_write_cycle_protocol(self):
        chip = ram()
        with self.assertRaisesRegex(ValueError, "/OE high"):
            chip(1, we=0, oe=0)
        chip(1, we=0, oe=1)
        with self.assertRaisesRegex(ValueError, "address changed"):
            chip(2, we=0, oe=1)


if __name__ == "__main__":
    unittest.main()
