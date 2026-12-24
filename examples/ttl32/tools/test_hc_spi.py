"""MMIO drivers and a removable, external SD fixture share only four SPI wires."""

import ctypes as ct
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from check74 import Simulator, drive, word
from hc_net import Circuit
from hc_spi import build


class Host:
    def __init__(self, card=None):
        c = Circuit()
        db, self.wr, rd = c.bus("DB"), c.bus("WR", 4), c.bus("RD", 4)
        self.words, inputs, outputs = build(c, db, self.wr, rd)
        self.s = Simulator(
            c.finish(
                db + self.wr + rd + inputs + ["CLK", "RESET_N"],
                outputs + self.words[0][:8] + self.words[1][:1],
            )
        )
        self.s.step(SPI_MISO=1, RESET_N=1)
        self.card = card
        self.clocks = 0

    def value(self, index):
        return word([self.s.v[n] for n in self.words[index]])

    def clock(self, miso=None):
        self.s.step(CLK=1)
        v = self.s.v
        if self.card:
            miso = self.card(v["SD_CS_N"], v["SPI_SCK"], v["SPI_MOSI"])
        if miso is not None:
            self.s.step(SPI_MISO=miso)
        self.s.step(CLK=0)
        self.clocks += 1

    def store(self, index, value):
        self.s.step(**drive("DB", value))
        self.s.step(**{self.wr[index]: 1})
        self.s.step(**{self.wr[index]: 0})


class ModeZero(unittest.TestCase):
    def test_edges_and_busy_writes(self):
        b = Host()
        v = b.s.v
        self.assertEqual(
            (b.value(0), b.value(1), b.value(2), v["SPI_SCK"], v["SPI_MOSI"]), (0, 0, 1, 0, 1)
        )
        b.store(2, 0)
        for tx, rx in ((0xB2, 0xE4), (0x2C, 0x19), (0xFF, 0), (0, 0xFF)):
            before = b.value(0)
            b.store(0, tx)
            self.assertEqual(b.value(1), 1)
            b.clock((rx >> 7) & 1)
            self.assertEqual(v["SPI_SCK"], 0)
            for bit in reversed(range(8)):
                if bit == 5:
                    b.store(2, 1)
                    b.store(0, tx ^ 255)
                self.assertEqual((b.value(0), b.value(1), b.value(2)), (before, 1, 0))
                self.assertEqual(v["SPI_MOSI"], (tx >> bit) & 1)
                b.clock()
                self.assertEqual((v["SPI_SCK"], v["SPI_MOSI"]), (1, (tx >> bit) & 1))
                b.clock((rx >> (bit - 1)) & 1 if bit else 1)
                self.assertEqual(v["SPI_SCK"], 0)
            self.assertEqual((b.value(1), b.value(0), v["SPI_MOSI"]), (0, rx, 1))
        b.store(2, 1)
        self.assertEqual(v["SD_CS_N"], 1)

    def test_reset_aborts_partial_byte(self):
        b = Host()
        b.store(2, 0)
        b.store(0, 0)
        b.clock()
        b.clock()
        self.assertEqual(b.s.v["SPI_SCK"], 1)
        b.s.step(RESET_N=0)
        self.assertEqual([b.s.v[n] for n in ("SPI_SCK", "SPI_MOSI", "SD_CS_N")], [0, 1, 1])
        b.s.step(RESET_N=1)
        for _ in range(20):
            b.clock()
        self.assertEqual((b.value(0), b.value(1), b.value(2)), (0, 0, 1))


# C runs only the MMIO driver here. Even in this test the shifter, SCK,
# CS_N, all byte boundaries and capture strobes come from real package pins.
BRIDGE = r"""
#include "hc_sd_card.hpp"
static SDCard* media;
extern "C" {
int mount_image(const char *path, int write) {
    delete media;
    media = new SDCard;
    return !path || media->mount(path, write);
}
void unmount_image() { delete media; media = nullptr; }
int edge(int cs, int clock, int data) {
    media->tick(cs,clock,data);
    return media->miso;
}
static unsigned (*read_bus)(unsigned);
static void (*write_bus)(unsigned, unsigned);
void attach(unsigned (*read)(unsigned), void (*write)(unsigned, unsigned)) {
    read_bus = read;
    write_bus = write;
}
#define HC_SD_IN(off) read_bus(off)
#define HC_SD_OUT(off,v) write_bus(off,v)
#include "hc_sd.h"
int init_sd() { return hc_sd_init(); }
int capacity(unsigned *n) { return hc_sd_capacity(n); }
int load_sd(unsigned sector, unsigned char* buf) { return hc_sd_read(sector,buf); }
int save_sd(unsigned sector, const unsigned char* buf) { return hc_sd_write(sector,buf); }
}
"""


@unittest.skipUnless(shutil.which(os.environ.get("CXX", "c++")), "C++17 compiler unavailable")
class Medium(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        d = tempfile.TemporaryDirectory()
        cls.addClassCleanup(d.cleanup)
        path = Path(d.name)
        (path / "bridge.cpp").write_text(BRIDGE)
        lib = path / "bridge.so"
        subprocess.run(
            [
                os.environ.get("CXX", "c++"),
                "-std=c++17",
                "-shared",
                "-fPIC",
                "-I",
                str(Path(__file__).resolve().parent),
                str(path / "bridge.cpp"),
                "-o",
                str(lib),
            ],
            check=True,
        )
        cls.api = ct.CDLL(str(lib))
        cls.api.capacity.argtypes = [ct.POINTER(ct.c_uint)]
        cls.api.mount_image.argtypes = [ct.c_char_p, ct.c_int]
        cls.api.edge.argtypes = [ct.c_int] * 3
        cls.api.attach.argtypes = [
            ct.CFUNCTYPE(ct.c_uint, ct.c_uint),
            ct.CFUNCTYPE(None, ct.c_uint, ct.c_uint),
        ]
        cls.api.attach.restype = cls.api.unmount_image.restype = None
        for fn in (cls.api.load_sd, cls.api.save_sd):
            fn.argtypes = [ct.c_uint, ct.POINTER(ct.c_ubyte)]

    def setUp(self):
        self.addCleanup(self.api.unmount_image)
        self.host = Host(self.api.edge)
        self.errors = []

        def read(offset):
            try:
                self.host.clock()
                return self.host.value(offset // 4)
            except Exception as error:
                self.errors.append(error)
                return 1

        def write(offset, value):
            try:
                self.host.store(offset // 4, value)
                self.host.clock()
            except Exception as error:
                self.errors.append(error)

        self.reader = self.api.attach.argtypes[0](read)
        self.writer = self.api.attach.argtypes[1](write)
        self.api.attach(self.reader, self.writer)

    def tearDown(self):
        if self.errors:
            raise self.errors[0]

    def test_no_card_timeout_and_invalid_size(self):
        self.assertTrue(self.api.mount_image(None, 0))
        self.assertEqual(self.api.init_sd(), -1)
        self.assertEqual(self.host.value(2), 1)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.img"
            path.write_bytes(bytes(513))
            self.assertFalse(self.api.mount_image(os.fsencode(path), 1))
            self.assertFalse(self.api.mount_image(os.fsencode(directory), 1))

    def test_csd_v2_capacity_never_rounds_up(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sparse.img"
            for sectors, expected in ((127, 0), (1024, 1024), (32768 + 511, 32768)):
                with path.open("wb") as fp:
                    fp.truncate(sectors * 512)
                self.assertTrue(self.api.mount_image(os.fsencode(path), 0))
                self.assertEqual(self.api.init_sd(), 0)
                result = ct.c_uint(123)
                self.assertEqual(self.api.capacity(ct.byref(result)), 0 if expected else -2)
                self.assertEqual(result.value, expected)
                self.assertEqual(self.host.value(2), 1)

    def test_wire_error_rejects_data_without_changing_media(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "media.img"
            with path.open("wb") as f:
                f.truncate(1024 * 512)
            self.assertTrue(self.api.mount_image(os.fsencode(path), 1))
            self.assertEqual(self.api.init_sd(), 0)
            # Both frames are in their payload at byte 16. Invert one
            # physical sample without touching the CRC or the MMIO driver.
            samples = 0

            def damaged(cs, sck, mosi):
                nonlocal samples
                if cs:
                    samples = 0
                error = samples == 16 * 8
                if sck:
                    samples += 1
                return self.api.edge(cs, sck, mosi ^ (writing and error)) ^ (not writing and error)

            self.host.card = damaged
            writing = False
            count = ct.c_uint(1)
            self.assertEqual(self.api.capacity(ct.byref(count)), -3)
            self.assertEqual(count.value, 0)
            writing = True
            data = (ct.c_ubyte * 512).from_buffer_copy(bytes([0xAB]) * 512)
            self.assertEqual(self.api.save_sd(0, data), -3)
            self.assertEqual(path.read_bytes(), bytes(512 * 1024))
            self.assertEqual(self.host.value(2), 1)

    def test_command_roundtrip_and_reinsert(self):
        initial = bytes(1024) + bytes([0xAB]) * 512
        payload = bytes((i * 73 + (i >> 2)) & 255 for i in range(512))
        sector = ct.c_ubyte * 512
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "media.img"
            path.write_bytes(initial)
            self.assertTrue(self.api.mount_image(os.fsencode(path), 1))
            self.assertEqual(self.api.init_sd(), 0)
            self.assertEqual(self.api.save_sd(1, sector.from_buffer_copy(payload)), 0)
            self.assertEqual(self.api.save_sd(3, sector()), -2)
            self.assertEqual(self.host.value(2), 1)
            self.assertEqual(path.read_bytes(), initial[:512] + payload + initial[1024:])
            self.assertTrue(self.api.mount_image(os.fsencode(path), 0))
            self.assertEqual(self.api.init_sd(), 0)
            readback = sector()
            self.assertEqual(self.api.load_sd(1, readback), 0)
            self.assertEqual(bytes(readback), payload)
            self.assertEqual(self.api.load_sd(3, readback), -2)
            self.assertEqual(self.api.save_sd(1, sector()), -2)
            self.assertEqual(path.read_bytes(), initial[:512] + payload + initial[1024:])
            self.assertEqual(self.host.value(2), 1)


if __name__ == "__main__":
    unittest.main()
