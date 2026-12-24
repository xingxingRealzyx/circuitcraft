#!/usr/bin/env python3
"""Verify or acquire the two pinned Linux boot inputs for TTL32."""
import argparse
import hashlib
import io
from pathlib import Path
from urllib.request import urlopen
import zipfile

HERE = Path(__file__).resolve().parent
IMAGE = "Image"
DTB = "sixtyfourmb.dtb"
URLS = {
    IMAGE: (
        "https://raw.githubusercontent.com/cnlohr/mini-rv32ima-images/"
        "7da8c6e486b7d510426b5c2283cd338abcf04eb7/images/linux-6.1.14-rv32nommu-cnl-1.zip"
    ),
    DTB: (
        "https://raw.githubusercontent.com/cnlohr/mini-rv32ima/"
        "84858f58cb41899705e2ff2d6ee3b2d5c0795bfe/mini-rv32ima/sixtyfourmb.dtb"
    ),
}
ZIP_SHA256 = "add651195348b538c309becb39c5f8ef4f9d15ec275a2954b02016fc38091393"
LIMIT = 4 * 1024 * 1024


def verify(name, data, expected):
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"SHA-256 mismatch for {name}")
    return data


def download(name):
    with urlopen(URLS[name], timeout=60) as response:
        data = response.read(LIMIT + 1)
    if name == IMAGE:
        verify("upstream ZIP", data, ZIP_SHA256)
        with zipfile.ZipFile(io.BytesIO(data)) as archive, archive.open(IMAGE) as stream:
            return stream.read(LIMIT + 1)
    return data


def acquire(source, check_only):
    hashes = {}
    for line in (HERE / "SHA256SUMS").read_text(encoding="ascii").splitlines():
        digest, name = line.split()
        hashes[name] = digest
    if hashes.keys() != URLS.keys():
        raise ValueError("Expected Image and sixtyfourmb.dtb in SHA256SUMS")

    pending = {}
    for name, digest in hashes.items():
        path = HERE / name
        if path.is_file() or check_only:
            with path.open("rb") as stream:
                verify(name, stream.read(LIMIT + 1), digest)
        else:
            pending[name] = digest

    # Verify all new inputs before creating any cache file. Never replace an
    # existing file or extract ZIP paths supplied by an archive.
    ready = {}
    for name, digest in pending.items():
        if source is None:
            data = download(name)
        else:
            with (source / name).open("rb") as stream:
                data = stream.read(LIMIT + 1)
        ready[name] = verify(name, data, digest)
    for name, data in ready.items():
        with (HERE / name).open("xb") as stream:
            stream.write(data)
    for name in hashes:
        print("SHA-256 OK", name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    opts = parser.add_mutually_exclusive_group()
    opts.add_argument(
        "--from-dir", type=Path, help="copy missing inputs from this directory offline"
    )
    opts.add_argument("--check", action="store_true", help="only verify the local cache offline")
    args = parser.parse_args()
    try:
        acquire(args.from_dir, args.check)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"TTL32 Linux inputs: {exc}\n")


if __name__ == "__main__":
    main()
