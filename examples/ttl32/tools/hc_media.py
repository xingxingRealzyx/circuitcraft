#!/usr/bin/env python3
"""Create a blank 16 MiB FAT16 superfloppy or verify its guest-written CARD.TXT.

The media is a raw file with its boot sector at LBA zero. It contains no
partition wrapper. Verification is read-only and never mounts the image.
"""

import argparse
import stat
import struct
from pathlib import Path

SECTOR = 512
SECTORS = 32768
SPC = 4
RESERVED = 1
FATS = 2
FAT_SECTORS = 32
ROOT_ENTRIES = 512
LABEL = b"TTL32TEST  "
NAME = b"CARD    TXT"
MARKER = b"TTL32SD"
BPB = struct.Struct("<HBHBHHBHHHII")


def create(path):
    """Exclusive creation only. The two FATs start empty except reserved entries."""
    path = Path(path)
    boot = bytearray(SECTOR)
    boot[:11] = b"\xeb\x3c\x90TTL32   "
    BPB.pack_into(
        boot, 11, SECTOR, SPC, RESERVED, FATS, ROOT_ENTRIES, SECTORS, 0xF8, FAT_SECTORS, 32, 2, 0, 0
    )
    struct.pack_into("<BBB I 11s 8s", boot, 36, 0x80, 0, 0x29, 0x3254544C, LABEL, b"FAT16   ")
    boot[510:] = b"\x55\xaa"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as disk:
        disk.write(boot)
        disk.truncate(SECTORS * SECTOR)
        for index in range(FATS):
            disk.seek((RESERVED + FAT_SECTORS * index) * SECTOR)
            disk.write(b"\xf8\xff\xff\xff")
        disk.seek((RESERVED + FAT_SECTORS * FATS) * SECTOR)
        disk.write(LABEL + b"\x08")


def check(path):
    """Walk the live 8.3 entry and FAT chain. Ignore free space and sector slack."""
    path = Path(path)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != SECTOR * SECTORS:
        raise ValueError("expected a 16 MiB raw image")
    image = path.read_bytes()
    bps, spc, reserved, copies, entries, total, media, fat_len, _, _, hidden, large = (
        BPB.unpack_from(image, 11)
    )
    if (
        image[510:512] != b"\x55\xaa"
        or bps != SECTOR
        or (total or large) != SECTORS
        or hidden
        or spc not in (1, 2, 4, 8, 16, 32, 64, 128)
        or not reserved
        or copies != 2
        or not entries
        or (entries * 32) % bps
        or not fat_len
    ):
        raise ValueError("invalid FAT16 BPB")
    root = (reserved + copies * fat_len) * bps
    data = root + entries * 32
    stride = spc * bps
    clusters = (len(image) - data) // stride
    if not 4085 <= clusters < 65525 or fat_len * bps < (clusters + 2) * 2:
        raise ValueError("invalid FAT16 cluster count or table size")
    fat = image[reserved * bps : (reserved + fat_len) * bps]
    if fat != image[root - fat_len * bps : root] or fat[:2] != bytes([media, 255]):
        raise ValueError("invalid or mismatched FAT copies")
    record = None
    for pos in range(root, data, 32):
        entry = image[pos : pos + 32]
        if not entry[0]:
            break
        if entry[0] == 0xE5 or entry[11] & 0x18 or entry[:11] != NAME:
            continue
        if record is not None:
            raise ValueError("duplicate CARD.TXT entries")
        record = struct.unpack_from("<HI", entry, 26)
    if record is None:
        raise ValueError("no live CARD.TXT in the root directory")
    cluster, size = record
    contents = bytearray()
    visited = set()
    while len(contents) < size:
        if cluster in visited or not 2 <= cluster <= clusters + 1:
            raise ValueError("invalid or cyclic CARD.TXT cluster chain")
        visited.add(cluster)
        offset = data + (cluster - 2) * stride
        contents.extend(image[offset : offset + min(stride, size - len(contents))])
        cluster = struct.unpack_from("<H", fat, cluster * 2)[0]
    if size and cluster < 0xFFF8:
        raise ValueError("invalid CARD.TXT end of chain")
    if MARKER not in contents:
        raise ValueError("CARD.TXT does not contain TTL32SD")
    return size


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create", "check"))
    parser.add_argument("image", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "create":
            create(args.image)
            print(f"Created blank FAT16 image {args.image} (32768 sectors)")
        else:
            size = check(args.image)
            print(f"Verified CARD.TXT ({size} bytes) contains TTL32SD")
    except (ValueError, OSError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
