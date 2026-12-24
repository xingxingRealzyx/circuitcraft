#!/usr/bin/env python3
"""Open complete TTL32 project folders in fresh PCBCraft sessions and read the active stack."""

import argparse
import json
import subprocess
from pathlib import Path

if __package__:
    from . import check_routes as audit, pcbcraft
else:
    import check_routes as audit
    import pcbcraft

ROOT = Path(__file__).resolve().parents[1] / "results/idc4"


def open_project(folder):
    bid = folder.name
    project = audit.read(folder / "project.json")
    summary = audit.read(folder / "summary.json")
    members = {x["file"]: x for x in project["documents"]}
    pcb = bid + ".PcbDoc"
    sch = bid + ".SchDoc"
    audit.require(
        len(project["documents"]) == 2
        and set(members) == {pcb, sch}
        and members[pcb]["kind"] == "pcb"
        and members[sch]["kind"] == "sch"
        and members[pcb]["design_id"] == project["active"],
        "Unexpected manifest for " + bid,
    )
    hashes = {name: audit.sha(folder / name) for name in (pcb, sch, "project.json")}
    audit.require(
        hashes[pcb] == summary["pcb_sha256"]
        and all(hashes[name] == summary["companions"][name] for name in (sch, "project.json")),
        "Stale project for " + bid,
    )
    # project.open resolves the manifest, active ID and cross-document references.
    # Consume its potentially large workspace snapshot without decoding filled polygons.
    lines = [
        {"method": "project.open", "params": {"path": str(folder.resolve())}},
        {"method": "document.summary", "params": {}},
        {"method": "board.stackup", "params": {}},
    ]
    with subprocess.Popen(
        [pcbcraft.PCB, "design", "--batch", "--fail-fast"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as proc:
        proc.stdin.write(b"".join(json.dumps(line).encode() + b"\n" for line in lines))
        proc.stdin.close()
        first = proc.stdout.readline(1024 * 256)
        audit.require(first.startswith(b'{"result":'), f"{bid} project.open failed: {first[:200]}")
        while first and not first.endswith(b"\n"):
            first = proc.stdout.readline(1024 * 256)
        active = json.loads(proc.stdout.readline())["result"]
        result = proc.stdout.readline()
        audit.require(
            not proc.stdout.read() and proc.wait() == 0 and result, "No active board in " + bid
        )
    stack = json.loads(result)["result"]
    audit.require(
        stack["layer_count"] == 4
        and stack["board_thickness_nm"] == 1600000
        # Design IDs persist in the manifest. Session IDs change on every open.
        and stack["document_id"] == active["id"]
        and active["kind"] == "pcb"
        and active["name"] == pcb
        and active["counts"]["track"] == summary["tracks"]
        and active["counts"]["via"] == summary["vias"]
        and not active["read_only"]
        and not active["dirty"]
        and stack["revision"] == summary["revision"]
        and [l["name"] for l in stack["layers"]] == ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
        and [l["role"] for l in stack["layers"]] == ["signal", "ground", "power", "signal"],
        "Incorrect active board or stack in " + bid,
    )
    stack.pop("document_id")
    return dict(
        board=bid,
        sha256=hashes,
        design_id=project["active"],
        stackup=stack,
        counts=active["counts"],
    )


def run(root, wait_seconds):
    folder = root / "final"
    ids = [b["id"] for b in audit.read(root / "layout.json")["boards"]]
    rows = {}
    for bid in audit.ready_cards(folder, ids, wait_seconds):
        rows[bid] = open_project(folder / bid)
        print(bid, "OPEN", rows[bid]["stackup"]["layer_count"], flush=True)
    data = {
        "method": "project.open + document.summary + board.stackup",
        "projects": [rows[b] for b in ids],
    }
    path = folder / "project-open.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--wait", type=int, default=0)
    args = parser.parse_args()
    run(args.root, args.wait)
