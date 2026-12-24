"""Test clock adaptation without requiring a downloaded kernel or dtc."""

import struct
import unittest
from pathlib import Path

from hc_dtb import retime


def cell(value):
    return struct.pack(">I", value)


def pad(data):
    return data + bytes(-len(data) % 4)


def tree(timer=1000000, baud=1000000, refclk=16777216, suffix=b"", address=b"10000000"):
    names = b"bootargs\0clock-frequency\0timebase-frequency\0note\0"

    def node(name, data):
        return cell(1) + pad(name + b"\0") + data + cell(2)

    def prop(name, data):
        return cell(3) + cell(len(data)) + cell(names.index(name + b"\0")) + pad(data)

    def clock(hz):
        return prop(b"clock-frequency", cell(hz))

    args = b"earlycon=uart8250,mmio,0x10000000," + str(baud).encode() + b"n8"
    args += b" other=1000000 console=ttyS0" + suffix + b"\0"
    chosen = node(b"chosen", prop(b"bootargs", args))
    cpus = node(b"cpus", prop(b"timebase-frequency", cell(timer)))
    unrelated = node(b"serial@10001000", clock(16777216))
    console = node(b"uart@" + address, clock(refclk))
    soc = node(b"soc", unrelated + console + node(b"other", clock(1000000)))
    note = prop(b"note", b"earlycon=uart8250,mmio,0x10000000,1000000\0")
    structure = node(b"", note + chosen + cell(4) + cpus + soc) + cell(9)
    reservations = struct.pack(">QQQQ", 0x80000000, 0x1000, 0, 0)
    offset = 40 + len(reservations)
    names_offset = offset + len(structure)
    header = struct.pack(
        ">10I",
        0xD00DFEED,
        names_offset + len(names),
        offset,
        names_offset,
        40,
        17,
        16,
        0,
        len(names),
        len(structure),
    )
    return header + reservations + structure + names


class DeviceTree(unittest.TestCase):
    def test_only_selected_clocks_and_early_console(self):
        original = bytearray(tree())
        for baud in (125000, 250000, 500000):
            with self.subTest(baud=baud):
                result = retime(original, baud, baud)
                self.assertEqual(result, tree(baud, baud, baud * 16))
                self.assertEqual(retime(result, baud, baud), result)
        self.assertEqual(original, tree())

    def test_property_alignment_and_independent_timebase(self):
        for n in range(4):
            suffix = b" " * n
            raw = tree(suffix=suffix)
            changed = retime(raw, 244, 125000)
            self.assertEqual(changed, tree(244, 125000, 2000000, suffix))
            restored = retime(changed, 1000000, 1000000)
            self.assertEqual(restored, tree(refclk=16000000, suffix=suffix))

    def test_bad_input(self):
        raw = tree()
        for bad in (
            b"",
            raw[:-1],
            b"bad!" + raw[4:],
            raw[:12] + cell(0) + raw[16:],
            raw[:72] + cell(2) + raw[76:],
            tree(address=b"20000000"),
            raw.replace(b"timebase-frequency", b"Ximebase-frequency"),
        ):
            with self.assertRaises(ValueError):
                retime(bad, 250000, 250000)
        for timer, baud in ((0, 1), (1, -1), (1 << 32, 1), (1, 1 << 28), (1.5, 1), (1, True)):
            with self.assertRaises(ValueError):
                retime(raw, timer, baud)

    def test_pinned_tree_if_available(self):
        path = Path(__file__).resolve().parents[1] / "linux" / "sixtyfourmb.dtb"
        if not path.is_file():
            self.skipTest("optional Linux DTB is not installed")
        raw = path.read_bytes()
        changed = retime(raw, 125000, 125000)
        self.assertIn(b"earlycon=uart8250,mmio,0x10000000,125000 console=ttyS0\0", changed)
        self.assertEqual(len(changed), len(raw))
        self.assertEqual(retime(changed, 125000, 125000), changed)
        self.assertEqual(raw, path.read_bytes())


if __name__ == "__main__":
    unittest.main()
