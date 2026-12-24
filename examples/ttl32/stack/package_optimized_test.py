"""Exercise the entire ZIP conversion on one synthetic board, without the private library."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from . import package_optimized as export


def encode(value):
    return json.dumps(value).encode()


def fixture(root, documents):
    files = {guide: b"# TTL32\n" for guide in export.GUIDES}
    files["final/route-audit.json"] = encode(
        dict(strict_zero_diagnostics=True, stackup_layer_counts={"4": 1})
    )
    files["final/B01/project.json"] = b"{}"
    output = root / "optimized/final"
    (output / "B01").mkdir(parents=True)
    (output / "models").mkdir()
    model = b'{"symbol":"sample"}'
    key = export.sha(model)
    snapshot = output / "models" / (key + ".json")
    snapshot.write_bytes(model)
    records = []
    for name in documents:
        original = root / "final" / name
        original.parent.mkdir(parents=True, exist_ok=True)
        original.write_bytes(encode(dict(name=original.name, version=1)))
        files["final/" + name] = original.read_bytes()
        saved = output / name
        saved.write_bytes(
            encode(
                dict(
                    format="pcbcraft.design",
                    version=2,
                    kind=saved.suffix[1:4].lower(),
                    name=saved.name,
                    storage=dict(scope="collection", models={"shared": key}),
                )
            )
        )
        records.append(
            dict(
                path=name,
                rehydrated=True,
                original_sha256=export.digest(original),
                stored_sha256=export.digest(saved),
            )
        )
    (output / "storage-audit.json").write_bytes(encode(dict(verified=True, documents=records)))
    hashes = {
        Path(n).name: export.sha(data) for n, data in files.items() if n.startswith("final/B01/")
    }
    files["final/project-open.json"] = encode(dict(projects=[dict(board="B01", sha256=hashes)]))
    files["SHA256SUMS"] = "".join(f"{export.sha(data)}  {n}\n" for n, data in files.items()).encode()
    source = root / (export.BASE + ".zip")
    with ZipFile(source, "x") as archive:
        for name, data in files.items():
            archive.writestr(export.BASE + "/" + name, data)
    source.with_suffix(".zip.sha256").write_text(f"{export.digest(source)}  {source.name}\n")
    return source, snapshot


class PackageTests(unittest.TestCase):
    def test_two_members_share_model_and_failed_repack_preserves_both_archives(self):
        docs = {"B01/B01.SchDoc", "B01/B01.PcbDoc"}
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.multiple(export, BOARDS=("B01",), DOCUMENTS=docs),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            root = Path(tmp)
            source, snapshot = fixture(root, docs)
            old = source.read_bytes()
            result = export.package(root)
            checksum = export.digest(result)
            with ZipFile(result) as archive:
                prefix = export.NAME + "/"
                models = [n for n in archive.namelist() if n.startswith(prefix + "final/models/")]
                self.assertEqual(models, [prefix + "final/models/" + snapshot.name])
                for line in archive.read(prefix + "SHA256SUMS").decode().splitlines():
                    sha, name = line.split("  ", 1)
                    self.assertEqual(export.sha(archive.read(prefix + name)), sha)
            for path, error in [
                (snapshot, "Model hash mismatch"),
                (root / "optimized/final/B01/B01.PcbDoc", "Storage audit mismatch"),
                (root / "final/B01/B01.SchDoc", "Changed source"),
                (root / "optimized/final/B01/project.json", "Local companion differs"),
            ]:
                data = path.read_bytes()
                path.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, error):
                    export.package(root)
                self.assertEqual(path.read_bytes(), b"changed")
                path.write_bytes(data)
                self.assertEqual(export.digest(result), checksum)
                self.assertEqual(source.read_bytes(), old)
