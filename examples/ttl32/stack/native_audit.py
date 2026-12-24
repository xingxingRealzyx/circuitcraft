#!/usr/bin/env python3
"""Rebuild the four-layer audit from existing PCBCraft inputs and saved native reports.

From examples/ttl32, run python3.12 -B stack/native_audit.py --root results/idc4.
Use --out with a separate directory to reproduce the report there. No CLI jobs are
launched. An existing report must agree byte for byte and is never replaced.
"""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

if __package__:
    from . import pcbcraft as pcb
else:
    import pcbcraft as pcb

SCOPE = (
    "Initial editable four-layer projects only, before signal and power routing. "
    "No simulation or manufacturing acceptance."
)
FILES = (
    "plan.json", "project.json", "requirements.json", "sheet.netlist.json", "sheet.erc.json",
    "parts.audit.json", "board.connectivity.json", "board.drc.json", "validation.json",
)
REPORTS = (
    "pin-audit.json", "validation.json", "inputs.json", "installed.json", "connector-pads.csv",
    "interboard.csv", "brief.json",
)
POURS = {
    "F.Cu": {"net": "GND", "min_coverage": 0.1},
    "In1.Cu": {"net": "GND", "min_coverage": 0.6},
    "In2.Cu": {"net": "VCC", "min_coverage": 0.6},
    "B.Cu": {"net": "GND", "min_coverage": 0.1},
}


def require(ok, context):
    if not ok:
        raise ValueError(context)


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def check_inputs(root, source):
    links = root / "interconnect"
    out = root / "connected"
    paths = (source, root / "layout.json", links / "placements.csv", links / "pinout.csv")
    inputs = pcb.read(out / "inputs.json")
    require(inputs == {f.name: sha(f) for f in paths}, "Input files differ from frozen inputs")
    layout = pcb.read(root / "layout.json")
    assembly = pcb.read(root / "assembly-check.json")
    review = pcb.read(links / "review.json")
    require(layout["source_sha256"] == inputs[source.name], "Stale netlist")
    require(
        review["layout_sha256"] == assembly["layout_sha256"] == inputs["layout.json"],
        "Layout and assembly or harness revision differ",
    )
    require(sha(root / "interboard.csv") == review["interboard_sha256"], "Stale terminal map")
    for key, digest in review["csv_sha256"].items():
        require(key.isidentifier() and sha(links / (key + ".csv")) == digest, f"Stale table {key}")
    boards = [b["id"] for b in layout["boards"]]
    require(
        boards and len(set(boards)) == len(boards) == review["boards"]
        and set(boards) == {d.name for d in out.glob("B*") if d.is_dir()},
        "Board inventory differs from layout",
    )
    return inputs, boards


def check_documents(folder, ids, plan):
    bid = folder.name
    project = pcb.read(folder / "project.json")
    docs = {d["kind"]: d for d in project["documents"]}
    require(
        len(project["documents"]) == 2 and set(docs) == {"pcb", "sch"}
        and project["active"] == docs["pcb"]["design_id"], f"{bid} invalid project links",
    )
    hashes = {}
    for kind, ext in (("pcb", "PcbDoc"), ("sch", "SchDoc")):
        path = folder / (bid + "." + ext)
        raw = path.read_bytes()
        hashes[kind] = hashlib.sha256(raw).hexdigest()
        doc = json.loads(raw)
        data = doc["data"]
        require(
            docs[kind]["file"] == path.name == doc["name"] and doc["kind"] == kind
            and docs[kind]["design_id"] == data["design_id"] and data["design_id"] not in ids,
            f"{bid} invalid or duplicate {kind} document",
        )
        ids.add(data["design_id"])
        if kind == "pcb":
            require(
                data["source_sheet"] == docs["sch"]["design_id"]
                and data["rules"] == plan["routing_rules"] == pcb.RULES
                and [s["name"] for s in data["layers"]] == list(POURS)
                and [s["role"] for s in data["layers"]] == ["signal", "ground", "power", "signal"]
                and data["board_thickness_nm"] == 1_600_000,
                f"{bid} source schematic, routing rules or stackup differ",
            )
            bounds = [(o["w"], o["h"]) for o in data["objects"] if o["type"] == "outline"]
            require(bounds == [(100 * pcb.NM, 100 * pcb.NM)], f"{bid} unexpected outline")
            pcb.compare_nets(data, pcb.read(folder / "sheet.netlist.json"), plan["required_pins"])
        del raw, data, doc
    return hashes


def check_reports(folder, lib, result, pin, digest):
    bid = folder.name
    parts = pcb.read(folder / "parts.audit.json")
    erc = pcb.read(folder / "sheet.erc.json")
    drc = pcb.read(folder / "board.drc.json")
    connectivity = pcb.read(folder / "board.connectivity.json")
    require(
        parts["commit"] == lib["commit"] and not parts["library_error"]
        and parts["counts"]["baseline"] == len(parts["items"]) == result["parts"],
        f"{bid} library mismatch",
    )
    require(
        pin["board"] == result["board"] == bid
        and pcb.read(folder / "validation.json") == result
        and result["plan_sha256"] == digest
        and result["layer_count"] == 4 and result["manufacturing"] == "required"
        and pin["terminals"] == result["pins"] + result["intentional_nc"]
        and pin["wired_netlist"] == result["pins"],
        f"{bid} inconsistent validation reports",
    )
    require(
        connectivity["complete"]
        and result["drc"].get("UNROUTED", 0) == result["unconnected"]
        == drc["unconnected_count"] == connectivity["unconnected_count"]
        and result["erc"] == Counter(x["code"] for x in erc["diagnostics"])
        and result["drc"] == Counter(x["code"] for x in drc["diagnostics"]),
        f"{bid} diagnostics differ from native reports",
    )
    return parts


def audit(root, source):
    out = root / "connected"
    inputs, boards = check_inputs(root, source)
    lib = pcb.read(out / "installed.json")
    require(lib["release_revision"] == 17, "Expected the R17 library snapshot")
    audit_pins = pcb.read(out / "pin-audit.json")
    validation = pcb.read(out / "validation.json")
    require(
        audit_pins["match"] and len(boards) == len(validation) == len(audit_pins["boards"]),
        "Incomplete pin or validation reports",
    )
    totals = {k: sum(p[k] for p in audit_pins["boards"]) for k in audit_pins["totals"]}
    require(totals == audit_pins["totals"], "Pin totals changed")
    statuses, coverage, components = Counter(), Counter(), Counter()
    reviews, blocking, erc, drc = Counter(), Counter(), Counter(), Counter()
    ids, projects = set(), []
    for bid, pin, result in zip(boards, audit_pins["boards"], validation):
        folder = out / bid
        planned = pcb.read(folder / "plan.json")
        plan, digest = pcb.frozen_plan(folder, require_four_layers=True)
        statuses[planned["status"]] += 1
        coverage[planned["coverage"]] += 1
        require(plan["policy"]["copper_pour"]["layers"] == POURS, f"{bid} changed pour targets")
        hashes = check_documents(folder, ids, plan)
        require(
            hashes["pcb"] == pin["pcb_sha256"] and hashes["sch"] == pin["schematic_sha256"],
            f"{bid} native document changed since pin audit",
        )
        parts = check_reports(folder, lib, result, pin, digest)
        # Addition, unlike update(), omits zero-count entries from the original manifest.
        components += Counter(parts["counts"])
        for item in parts["items"]:
            review = item["land_review"]
            reviews[review["status"]] += 1
            if review["blocking"]:
                blocking[review["part_id"]] += 1
        erc += Counter(result["erc"])
        drc += Counter(result["drc"])
        projects.append({
            "board": bid, "pcb_sha256": hashes["pcb"], "schematic_sha256": hashes["sch"],
            "plan_sha256": digest, "files": {name: sha(folder / name) for name in FILES},
        })
    return {
        "scope": SCOPE, "boards": len(boards), "documents": len(ids),
        "requirements": "required", "stackup_layers": 4, "plan_status": statuses,
        "coverage": coverage, "parts": components, "land_reviews": reviews,
        "blocking_land_reviews": blocking, "pin_audit": totals,
        "led_anodes": sum(v["connected_led_anodes"] for v in validation),
        "erc": erc, "drc": drc, "inputs": inputs,
        "reports": {name: sha(out / name) for name in REPORTS}, "projects": projects,
    }


def publish(folder, result):
    path = folder / "native-audit.json"
    payload = (json.dumps(result, ensure_ascii=False, indent=2, separators=(",", ":")) + "\n").encode()
    folder.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as stream:
            stream.write(payload)
    except FileExistsError:
        require(path.read_bytes() == payload, f"Existing report differs, preserved {path}")
        return "verified"
    return "created"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=pcb.ROOT / "results/idc4")
    parser.add_argument("--source", type=Path, default=pcb.ROOT / "results/led-quick12/board.json")
    parser.add_argument("--out", type=Path, help="Report directory, defaults to ROOT/connected")
    args = parser.parse_args()
    try:
        result = audit(args.root, args.source)
        status = publish(args.out or args.root / "connected", result)
    except (OSError, ValueError, KeyError, TypeError) as err:
        parser.exit(1, f"Native audit failed: {err}\n")
    print(status, result["boards"], "boards,", result["documents"], "native documents")


if __name__ == "__main__":
    main()
