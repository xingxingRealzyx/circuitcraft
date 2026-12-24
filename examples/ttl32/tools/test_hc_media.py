"""Black-box checks for the TTL32 FAT16 source and post-boot verification."""

import struct
import tempfile
import unittest
from pathlib import Path

import hc_media


class FAT16(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.image = Path(directory.name) / "card.img"
        hc_media.create(self.image)

    def test_exclusive_creation_and_blank_check(self):
        self.assertEqual(self.image.stat().st_size, 16 << 20)
        with self.image.open("r+b") as disk:
            self.assertEqual(disk.read(512)[510:], b"\x55\xaa")
            disk.seek(97 * 512)
            disk.write(b"TTL32SD")
        with self.assertRaises(FileExistsError):
            hc_media.create(self.image)
        with self.assertRaisesRegex(ValueError, "no live"):
            hc_media.check(self.image)
        with self.image.open("rb") as disk:
            disk.seek(97 * 512)
            self.assertEqual(disk.read(7), b"TTL32SD")

    def test_fragmented_file_and_invalid_chains(self):
        entry = 65 * 512 + 32
        data = 97 * 512
        with self.image.open("r+b") as disk:
            disk.seek(entry)
            disk.write(b"CARD    TXT\x20")
            disk.seek(entry + 26)
            disk.write(struct.pack("<HI", 2, 2052))
            for fat in (512, 33 * 512):
                disk.seek(fat + 4)
                disk.write(struct.pack("<HHHH", 5, 0, 0, 0xFFFF))
            disk.seek(data + 2048 - 4)
            disk.write(b"TTL3")
            disk.seek(data + 3 * 2048)
            disk.write(b"2SD\n")
        self.assertEqual(hc_media.check(self.image), 2052)
        with self.image.open("r+b") as disk:
            disk.seek(entry + 28)
            disk.write(struct.pack("<I", 2050))
        with self.assertRaisesRegex(ValueError, "does not contain"):
            hc_media.check(self.image)
        for fat, error in ((512, "mismatched"), (33 * 512, "cyclic")):
            with self.image.open("r+b") as disk:
                disk.seek(fat + 4)
                disk.write(struct.pack("<H", 2))
            with self.assertRaisesRegex(ValueError, error):
                hc_media.check(self.image)


if __name__ == "__main__":
    unittest.main()
