"""Test the early-init overlay without Linux downloads or a cross-compiler."""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "linux"), *sys.path]):
    import build_userspace as boot


def record(name, data):
    filename = name.encode() + b"\x00"
    values = (1, 0o100755, 0, 0, 1, 123, len(data), 0, 0, 0, 0, len(filename), 0)
    head = b"070701" + b"".join(b"%08X" % x for x in values) + filename
    return head + bytes(-len(head) % 4) + data + bytes(-len(data) % 4)


def archive(extra=b""):
    return b"".join(
        [
            record("bin/busybox", b"binary"),
            record("etc/hostname", b"buildroot\n"),
            record(
                "etc/inittab",
                b"# Copyright\n# Note\n"
                + b"::sysinit:/bin/mount\n" * 11
                + b"console::respawn:/sbin/getty\n::shutdown:/etc/init.d/rcK\n",
            ),
            record("etc/profile", b"profile"),
            record("init", b"#!/bin/sh\n"),
            extra,
            record("TRAILER!!!", b""),
        ]
    )


class EarlyInit(unittest.TestCase):
    @patch.object(boot, "compile_init", return_value=b"bFLT" + bytes(72))
    def test_overlay_preserves_metadata_apps_and_login(self, compile_init):
        raw = archive()
        packed = boot.repack(raw)
        compile_init.assert_called_once_with(b"buildroot\n")
        self.assertEqual(len(packed), len(raw))
        original = {name: raw[pos:end] for name, pos, _, _, end in boot.records(raw)}
        updated = list(boot.records(packed))
        self.assertEqual(list(original), [name for name, *_ in updated])
        for name, pos, a, b, end in updated:
            self.assertEqual(original[name][:54], packed[pos : pos + 54])
            if name == "init":
                self.assertEqual(packed[a:b], compile_init.return_value)
            elif name == "etc/inittab":
                self.assertEqual(
                    packed[a:b],
                    b"# Copyright\nconsole::respawn:/sbin/getty\n::shutdown:/etc/init.d/rcK\n",
                )
            else:
                self.assertEqual(original[name], packed[pos:end])

    def test_reject_changed_services_and_bad_archives(self):
        for raw in (
            archive(record("etc/init.d/S10syslog", b"start")),
            archive(record("init", b"duplicate")),
            archive()[:-20],
            archive() + b"x",
        ):
            with self.assertRaises(ValueError):
                boot.repack(raw)
        with self.assertRaisesRegex(ValueError, "sysinit"):
            boot.inittab(b"::sysinit:/custom\n")
        with patch.object(boot, "compile_init", return_value=bytes(2048)):
            with self.assertRaisesRegex(ValueError, "allocation"):
                boot.repack(archive())

    def test_rebuild_catches_any_image_change(self):
        raw = archive()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(boot.kernel, "check_output"),
            patch.object(boot.kernel, "guest", return_value=raw),
            patch.object(boot, "compile_init", return_value=b"binary"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            base = Path(tmp)
            output = base / "copy"
            image = b"kernel" + raw + b"suffix"
            (base / "Image").write_bytes(image)
            boot.derive(base, output, False)
            boot.derive(base, output, True)
            self.assertEqual((base / "Image").read_bytes(), image)
            result = output / "Image"
            expected = b"kernel" + boot.repack(raw) + b"suffix"
            self.assertEqual(result.read_bytes(), expected)
            for index in (1, len(image) // 2, len(image) - 1):
                corrupted = bytearray(expected)
                corrupted[index] ^= 1
                result.write_bytes(corrupted)
                with self.assertRaisesRegex(ValueError, "rebuild"):
                    boot.derive(base, output, True)
