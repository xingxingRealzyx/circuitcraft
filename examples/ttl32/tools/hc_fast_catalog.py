"""Export a pin, logic and delay subset of the reviewed PCBCraft Library R14.

Offline consumers need only fast74.json. For a source audit, pass the library
checkout to --library with --check. Exporting reads the two release payloads
without writing or copying any symbols, footprints, STEP or vendor documents.
"""

import argparse
import hashlib
import json
from pathlib import Path

FAST = Path(__file__).resolve().parents[1] / "models" / "fast74.json"
# Pin file content so an exported R14 checkout works without Git metadata.
FAST_SHA256 = "f42e114be6de2db0553739da800f002cd6204fbc305f840ab73a8e25e4919d58"
COMMIT = "ce6309cb0fb6c7b34467ab07a9687eac1f94c17d"
LIBRARY = "58648baebe117d79fbb7ff1bb0353e595ba9d9461795a5e661112cb070626cd2"
BODIES = "d8bb240222b8a917c21da299c32bd73c3843f1bceec897b133b1e7b348957478"
TABLES = {
    "74xx.json": "519fe4fbb85f89bba3b496820862be5ba87678e698e2d5d2fdd111c5e6e1cfd2",
    "logic74.json": "bec6b4f54afaba638a4f24d2574845998972ff0b0b65cd5e89b3d61570ca30c7",
    "timing74.json": "ca8b83d17b321068fe19a363e7a12209a8c27b74b8f600b40b33351f98453a5c",
}
PARTS = {"74AC08": "C352941", "74AC32": "C352943", "74ACT244": "C6930"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def pinned(path, expected):
    raw = path.read_bytes()
    require(sha(raw) == expected, f"R14 checksum mismatch for {path.name}")
    return json.loads(raw)


def verify_part(model, bundle, item):
    code = model["part_id"]
    manifest = bundle["manifest"]
    facets = manifest["facets"]
    require(
        manifest["id"] == item["part_id"] == code
        and manifest["part"]["value"] == model["mpn"]
        and not bundle["resource_errors"],
        f"{code} part identity",
    )

    def resource(key):
        source = facets[key]["source"]
        raw = bundle["resources"][source["path"]].encode()
        require(facets[key]["status"] == "ready" and sha(raw) == source["sha256"], f"{code} {key}")
        return json.loads(raw)

    pins = resource("symbol")["pins"]
    physical = {str(i): name for i, name in enumerate(model["pins"], 1)}
    require(
        len(pins) == len(physical) and {p["id"]: p["name"] for p in pins} == physical,
        f"{code} symbol pin mismatch",
    )
    land = resource("land")
    body = item["body"]
    require(
        facets["land"]["footprint_id"]
        == land["footprint_id"]
        == model["footprint"]
        == body["footprint_id"]
        and body["status"] == "ready"
        and sha(item["step"].encode()) == body["source"]["sha256"],
        f"{code} footprint or STEP mismatch",
    )
    ids = sorted(physical)
    pairs = facets["land"]["pin_pad_map"]
    require(
        sorted((p["symbol_pin"], p["land_pad"]) for p in pairs) == [(i, i) for i in ids]
        and sorted(p["id"] for p in land["pads"]) == ids
        and sorted(a["pad_id"] for a in body["contact_anchors"]) == ids,
        f"{code} physical pin mapping",
    )


def extract(root):
    release = root / "release"
    manifest = json.loads((release / "manifest.json").read_bytes())
    require(
        manifest["format"] == "pcbcraft.library-release/1"
        and manifest["revision"] == 14
        and manifest["sha256"] == LIBRARY
        and manifest["file"] == "PCBCraft.IntLib",
        "expected R14 release",
    )
    base = pinned(release / "PCBCraft.IntLib", LIBRARY)
    bundles = {
        b["manifest"]["id"]: b
        for b in base["data"]["bundles"]
        if b["manifest"]["id"] in PARTS.values()
    }
    del base
    pack = pinned(release / "PCBCraft.bodies.json", BODIES)
    require(
        pack["format"] == "pcbcraft.bodies/1" and pack["library_sha256"] == LIBRARY,
        "unpaired R14 supplement",
    )
    bodies = {row["part_id"]: row for row in pack["items"] if row["part_id"] in PARTS.values()}
    del pack
    parts, logic, timing = [
        pinned(root / "models" / "digital" / file, checksum) for file, checksum in TABLES.items()
    ]
    selected = {}
    for name, code in PARTS.items():
        part = parts["models"][name]
        lut = logic["models"][name]
        delays = timing["models"][name]
        require(
            part["part_id"] == delays["part_id"] == code and lut["operation"] == part["operation"],
            f"{code} digital binding",
        )
        verify_part(part, bundles[code], bodies[code])
        selected[name] = dict(part, logic=lut, timing=delays)
    return dict(
        format="craft.digital.parts/1",
        revision=1,
        library_revision=14,
        library_sha256=LIBRARY,
        library_commit=COMMIT,
        supplement_sha256=BODIES,
        digital_sha256=TABLES,
        vcc_v=timing["vcc_v"],
        ambient_c=timing["ambient_c"],
        output_load_pf=timing["output_load_pf"],
        models=selected,
    )


def models():
    """Return fresh entries, with no dependency on a PCBCraft checkout."""
    return pinned(FAST, FAST_SHA256)["models"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True, help="pcbcraft-library checkout")
    parser.add_argument("--check", action="store_true", help="compare without writing")
    args = parser.parse_args()
    raw = (json.dumps(extract(args.library), indent=2, ensure_ascii=False) + "\n").encode()
    require(sha(raw) == FAST_SHA256, "R14 export checksum mismatch")
    if args.check:
        require(FAST.read_bytes() == raw, "fast74.json differs from reviewed R14 export")
    else:
        FAST.write_bytes(raw)
    print(f"PCBCraft R14: {', '.join(PARTS)} verified, SHA-256 {sha(raw)}")


if __name__ == "__main__":
    main()
