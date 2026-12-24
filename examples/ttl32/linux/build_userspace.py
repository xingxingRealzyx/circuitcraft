#!/usr/bin/env python3
"""Derive a quick-start Buildroot Image from a verified TTL32 --lean 12 Hz build."""

import argparse
import json
import os
import re
import struct
import subprocess
import tempfile
from pathlib import Path

import build_control as kernel

HERE = Path(__file__).resolve().parent


def records(raw):
    """Read the uncompressed newc archive from the digest-pinned guest only."""
    pos = 0
    while pos + 110 <= len(raw):
        h = raw[pos : pos + 110]
        if h[:6] != b"070701":
            raise ValueError("not a newc entry")
        start = pos + 110
        end = start + int(h[94:102], 16)
        a = (end + 3) & ~3
        b = a + int(h[54:62], 16)
        next_pos = (b + 3) & ~3
        if end <= start or next_pos > len(raw) or raw[end - 1] != 0:
            raise ValueError("invalid newc record")
        name = raw[start : end - 1].decode()
        yield name, pos, a, b, next_pos
        if name == "TRAILER!!!":
            if any(raw[next_pos:]):
                raise ValueError("unexpected archive suffix")
            return
        pos = next_pos
    raise ValueError("missing newc trailer")


def compile_init(hostname):
    """Emit one PC-relative code segment, with constants in the same segment."""
    if not re.fullmatch(rb"[A-Za-z0-9.-]{1,64}\n", hostname):
        raise ValueError("unexpected /etc/hostname")
    prefix = os.environ.get("CROSS_COMPILE", "riscv64-unknown-elf-")
    with tempfile.TemporaryDirectory() as work:

        def run(tool, *args):
            subprocess.run([prefix + tool, *args], cwd=work, check=True)

        run(
            "gcc",
            "-Os",
            "-march=rv32ima",
            "-mabi=ilp32",
            "-mcmodel=medany",
            "-mno-relax",
            "-msmall-data-limit=0",
            "-ffreestanding",
            "-fno-pic",
            "-fno-stack-protector",
            "-fno-jump-tables",
            "-Wall",
            "-Wextra",
            "-Werror",
            '-DHOSTNAME="' + hostname.decode().strip() + '"',
            "-c",
            HERE / "early_init.c",
            "-o",
            "init.o",
        )
        run(
            "ld",
            "-m",
            "elf32lriscv",
            "--no-relax",
            "-T",
            HERE / "early_init.ld",
            "-o",
            "init.elf",
            "init.o",
        )
        run("objcopy", "-O", "binary", "init.elf", "init.bin")
        text = (Path(work) / "init.bin").read_bytes()
    # Big-endian bFLT v4, RAM, no data/BSS/relocations, 16 KiB stack.
    end = 64 + len(text)
    return struct.pack(">4s15I", b"bFLT", 4, 64, end, end, end, 16384, end, 0, 1, *([0] * 6)) + text


def inittab(data):
    """Keep the attribution, getty respawn and both shutdown actions verbatim."""
    lines = data.splitlines(keepends=True)
    if sum(b":sysinit:" in s and not s.startswith(b"#") for s in lines) != 11:
        raise ValueError("unexpected sysinit sequence")
    return b"".join(
        s
        for s in lines
        if s.startswith(b"# Copyright")
        or (s.strip() and not s.startswith(b"#") and b":sysinit:" not in s)
    )


def repack(raw):
    # The kernel input is already SHA-256 pinned. Only rewrite two records.
    entries = list(records(raw))
    files = {name: raw[a:b] for name, _, a, b, _ in entries}
    if len(files) != len(entries) or any(re.match(r"etc/init[.]d/S..", n) for n in files):
        raise ValueError("duplicate name or additional startup services")
    if not {"etc/hostname", "etc/inittab", "init"}.issubset(files):
        raise ValueError("missing startup files")
    replacements = {
        "init": compile_init(files["etc/hostname"]),
        "etc/inittab": inittab(files["etc/inittab"]),
    }
    out = bytearray()
    for name, pos, a, _, stop in entries:
        if name not in replacements:
            out += raw[pos:stop]
            continue
        data = replacements[name]
        # newc c_filesize is eight ASCII hex digits. Keep modes and ownership.
        out += raw[pos : pos + 54] + b"%08X" % len(data) + raw[pos + 62 : a] + data
        out += bytes(-len(data) % 4)
    if len(out) > len(raw):
        raise ValueError("early init exceeds the original initramfs allocation")
    return bytes(out) + bytes(len(raw) - len(out))


def derive(base, output, check):
    kernel.check_output(base, 12, peripherals=True, lean=True)
    image = (base / "Image").read_bytes()
    raw = kernel.guest()
    if image.count(raw) != 1:
        raise ValueError("expected exactly one pinned CPIO")
    archive = repack(raw)
    result = image.replace(raw, archive, 1)
    receipt = {
        "base_sha256": kernel.digest(image),
        "image_sha256": kernel.digest(result),
        "cpio_offset": image.index(raw),
        "cpio_bytes": len(raw),
        "cpio_sha256": kernel.digest(archive),
        "modified_files": ["/init", "/etc/inittab"],
    }
    if check:
        if (output / "Image").read_bytes() != result or json.loads(
            (output / "userspace.json").read_bytes()
        ) != receipt:
            raise ValueError("derived Image or userspace record differs from rebuild")
    else:
        output.mkdir(parents=True, exist_ok=False)
        (output / "Image").write_bytes(result)
        (output / "userspace.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print("Buildroot quick start", receipt["image_sha256"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path, help="original --peripherals --lean --hz 12 directory")
    parser.add_argument("output", type=Path, help="separate output directory")
    parser.add_argument("--check", action="store_true", help="rebuild and compare every byte")
    args = parser.parse_args()
    derive(args.base, args.output, args.check)
