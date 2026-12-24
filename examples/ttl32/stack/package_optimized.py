#!/usr/bin/env python3
"""Package a verified PCBCraft storage migration without modifying its reference ZIP."""

import argparse
import hashlib
import json
import re
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1] / "results/idc4"
BASE = "TTL32-IDC-4L"
NAME = BASE + "-optimized"
BOARDS = tuple(f"B{i:02}" for i in range(1, 139))
DOCUMENTS = {f"{bid}/{bid}.{kind}Doc" for bid in BOARDS for kind in ("Pcb", "Sch")}
GUIDES = ("README.md", "final/ROUTED.md")
AUDIT = "final/storage-audit.json"
HEX = re.compile(r"[0-9a-f]{64}")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(path):
    with path.open("rb") as stream:
        h = hashlib.sha256()
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def local(root, member, *, optional=False):
    """Only access plain local members, including when restoring the supplemental files."""
    require(root.is_dir() and not root.is_symlink(), f"Invalid root {root}")
    path = root
    for part in member.split("/"):
        require(
            part not in ("", ".", "..") and not set("\\:\r\n").intersection(part),
            f"Invalid member {member}",
        )
        path = path / part
        require(not path.is_symlink(), f"Symbolic link {path}")
    require(path.is_file() or (optional and not path.exists()), f"Expected regular file {path}")
    return path


def reference(root):
    """Trust the verified ZIP only when its entire digest and inventory still match."""
    source = local(root, BASE + ".zip")
    checksum = digest(source)
    require(
        local(root, source.name + ".sha256").read_text().split() == [checksum, source.name],
        "Reference ZIP checksum mismatch",
    )
    files, hashes = {}, {}
    with ZipFile(source) as archive:
        prefix = BASE + "/"
        manifest = archive.read(prefix + "SHA256SUMS").decode().splitlines()
        for line in manifest:
            value, sep, name = line.partition("  ")
            require(
                HEX.fullmatch(value) and sep and name not in hashes and name != "SHA256SUMS",
                f"Invalid reference digest line {line!r}",
            )
            hashes[name] = value
        expected = {prefix + n for n in [*hashes, "SHA256SUMS"]}
        require(
            len(archive.namelist()) == len(expected) and set(archive.namelist()) == expected,
            "Reference ZIP inventory mismatch",
        )
        docs = {n for n in hashes if n.lower().endswith((".pcbdoc", ".schdoc"))}
        require(docs == {"final/" + d for d in DOCUMENTS}, "Incomplete reference projects")
        for name, value in hashes.items():
            if name in docs:
                # Hash the local version against the checked donor manifest. The large
                # design files never have to be extracted into a second scratch tree.
                require(digest(local(root, name)) == value, f"Changed source {name}")
            else:
                content = archive.read(prefix + name)
                require(sha(content) == value, f"Changed companion {name}")
                files[name] = content
    report = json.loads(files["final/route-audit.json"])
    require(
        report["strict_zero_diagnostics"] is True
        and report["stackup_layer_counts"] == {"4": len(BOARDS)},
        "Reference route checks failed",
    )
    opened = json.loads(files["final/project-open.json"])["projects"]
    require(
        len(opened) == len(BOARDS) and {p["board"] for p in opened} == set(BOARDS),
        "Reference project coverage mismatch",
    )
    for row in opened:
        bid = row["board"]
        for leaf in (bid + ".SchDoc", bid + ".PcbDoc", "project.json"):
            require(
                row["sha256"][leaf] == hashes[f"final/{bid}/{leaf}"],
                f"Stale native open report for {bid}",
            )
    return files, hashes


def migrated(directory, files, original):
    """Pin every migrated document and all transitively referenced shared resources."""
    audit_bytes = local(directory, AUDIT).read_bytes()
    report = json.loads(audit_bytes)
    documents = report["documents"]
    require(
        report["verified"] is True
        and len(documents) == len(DOCUMENTS)
        and {d["path"] for d in documents} == DOCUMENTS,
        "Expect a successful storage audit of every PCB and schematic exactly once",
    )
    hashes = {k: sha(v) for k, v in files.items()}
    models = set()
    for row in documents:
        name = "final/" + row["path"]
        path = local(directory, name)
        content = path.read_bytes()
        require(
            row["rehydrated"] is True
            and row["original_sha256"] == original[name]
            and sha(content) == row["stored_sha256"],
            f"Storage audit mismatch {name}",
        )
        doc = json.loads(content)
        storage = doc["storage"]
        require(
            doc["format"] == "pcbcraft.design"
            and doc["version"] == 2
            and doc["name"] == path.name
            and doc["kind"] == path.suffix[1:4].lower()
            and storage["scope"] == "collection"
            and isinstance(storage["models"], dict),
            f"Expected a shared native v2 document {name}",
        )
        for key in storage["models"].values():
            require(isinstance(key, str) and HEX.fullmatch(key), f"Bad model reference {name}")
            models.add(key)
        files[name], hashes[name] = path, row["stored_sha256"]
    model_root = directory / "final/models"
    require(
        models
        and model_root.is_dir()
        and not model_root.is_symlink()
        and {p.name for p in model_root.iterdir()} == {f"{key}.json" for key in models},
        "Shared model directory differs from referenced resources",
    )
    for key in sorted(models):
        name = f"final/models/{key}.json"
        path = local(directory, name)
        require(digest(path) == key, f"Model hash mismatch {name}")
        files[name], hashes[name] = path, key
    files[AUDIT], hashes[AUDIT] = audit_bytes, sha(audit_bytes)
    require(set(original) <= files.keys(), "Missing original artifacts")
    return hashes


def annotate(files):
    for name in GUIDES:
        link = AUDIT if name == "README.md" else "storage-audit.json"
        title, rest = files[name].decode().split("\n", 1)
        notice = f"""
请完整解压本包，使用支持原生文档 v2 的 PCBCraft 打开工程。移动板卡时请保留 `final` 目录下的共享 `models` 文件夹和各板相对位置。首次打开时会校验并重建铜面，等待时间取决于板图复杂度。后续可复用本机缓存。需要单独转交一张图纸时，请另存为独立文件。

[存储迁移核对表]({link}) 记录每份图纸的原文件摘要 `original_sha256`、现文件摘要 `stored_sha256` 和还原核验结果 `rehydrated`。原始验收资料按迁移前版本保留，包括 `route-audit.json`、`project-open.json` 和各板的 `summary.json`。核验本包文件请使用根目录的 `SHA256SUMS`。
"""
        files[name] = (title + "\n" + notice + rest).encode()


def write_archive(path, files, hashes):
    prefix = NAME + "/"
    with ZipFile(path, "x", ZIP_DEFLATED, compresslevel=6) as archive:
        for name in ["README.md", *sorted(files.keys() - {"README.md"})]:
            source = files[name]
            data = source.read_bytes() if isinstance(source, Path) else source
            require(sha(data) == hashes[name], f"Input changed during packaging {name}")
            archive.writestr(prefix + name, data)
    with ZipFile(path) as archive:
        require(
            len(archive.namelist()) == len(files)
            and set(archive.namelist()) == {prefix + n for n in files},
            "Output ZIP inventory mismatch",
        )
        for name, value in hashes.items():
            require(sha(archive.read(prefix + name)) == value, f"ZIP verification failed {name}")


def package(root=ROOT):
    destination = root / (NAME + ".zip")
    directory = root / "optimized"
    files, original = reference(root)
    annotate(files)
    hashes = migrated(directory, files, original)
    files["SHA256SUMS"] = "".join(f"{hashes[n]}  {n}\n" for n in sorted(hashes)).encode()
    hashes["SHA256SUMS"] = sha(files["SHA256SUMS"])
    # The migration may already have copied manifests and historical sidecars.
    # Never replace a local edit or a document produced by the native writer.
    pending = []
    for name, source in files.items():
        if isinstance(source, Path) or name == AUDIT:
            continue
        dest = local(directory, name, optional=True)
        if dest.exists():
            value = digest(dest)
            if value == hashes[name]:
                continue
            require(name in GUIDES and value == original[name], f"Local companion differs {name}")
        pending.append((dest, source))
    with tempfile.TemporaryDirectory(prefix=".storage-", dir=root) as folder:
        stage = Path(folder)
        archive = stage / destination.name
        write_archive(archive, files, hashes)
        checksum = digest(archive)
        sidecar = archive.with_suffix(".zip.sha256")
        sidecar.write_text(f"{checksum}  {destination.name}\n")
        for i, (dest, source) in enumerate(pending):
            dest.parent.mkdir(parents=True, exist_ok=True)
            temp = stage / str(i)
            temp.write_bytes(source)
            temp.replace(dest)
        for name, value in hashes.items():
            require(digest(local(directory, name)) == value, f"Local verification failed {name}")
        archive.replace(destination)
        sidecar.replace(destination.with_suffix(".zip.sha256"))
    print(destination, destination.stat().st_size, checksum)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    package(parser.parse_args().root)
