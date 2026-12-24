"""Keep local parallel buses together and cap the number of IDC contacts per board."""

import argparse
from collections import Counter, defaultdict
import hashlib, json, math, re, subprocess
from pathlib import Path
import partition as layout

ROOT = layout.BASE / "results/idc"


def cluster(board):
    rows = {net: r["name"] for r in board["leds"]["rows"] for net in r["nets"]}
    group = {}
    # Collapse chips that share a tri-state bus before graph partitioning.
    local = {}

    def parent(ref):
        if group[ref] != ref:
            group[ref] = parent(group[ref])
        return group[ref]

    for p in board["chips"] + board["connectors"]:
        ref = p["ref"]
        row = (
            next((rows[n] for n in p["pins"].values() if n in rows), None)
            if p["section"] == "led_panel"
            else None
        )
        node = "@" + row if row else "HEADER" if ref.startswith("J") else ref
        group.setdefault(node, node)
        group[ref] = node
        for net in sorted(layout.unique_nets(p)):
            if re.match(r"RF[AB]_\d+_|SRAM_\d+_DQ_|FLASH_DQ|XO_OUT$", net):
                other = local.setdefault(net, ref)
                group[parent(ref)] = parent(other)
    members = defaultdict(list)
    for p in board["chips"] + board["connectors"]:
        members[parent(p["ref"])].append(p)
    return members


def solve(board, num, solver, seed):
    import pymetis

    members = cluster(board)
    idx = list(members)
    fn = defaultdict(list)
    weights = []
    for i, n in enumerate(idx):
        for net in sorted(set.union(*(layout.unique_nets(p) for p in members[n]))):
            fn[net].append(i)
        weights.append(
            1150
            if n.startswith("@")
            else 4550
            if n == "HEADER"
            else sum(math.ceil(math.prod(v + 0.5 for v in layout.module(p))) for p in members[n])
        )
    edges = [v for v in fn.values() if len(v) > 1]
    g = [Counter() for _ in idx]
    for v in edges:
        for i in v:
            for j in v:
                if i != j:
                    g[i][j] += max(1, round(64 / (len(v) - 1)))
    part = pymetis.part_graph(
        num,
        adjacency=[sorted(row) for row in g],
        vweights=weights,
        eweights=[row[j] for row in g for j in sorted(row)],
        options=pymetis.Options(seed=seed, ufactor=25, ncuts=3, niter=25),
    )
    lines = [f"{num} {len(idx)} {len(edges)}"]
    for i, r in enumerate(idx):
        lines.append(f"{part.vertex_part[i]} {r} {weights[i]}")
    for v in edges:
        lines.append(" ".join(map(str, [len(v), *v])))
    result = subprocess.check_output(
        [str(solver), str(seed)], input="\n".join(lines) + "\n", text=True
    )
    return {k: int(j) for k, j in (line.split() for line in result.splitlines())}


def pack(board, assignment, pitch):
    members = cluster(board)
    caps = {p["near"]: p for p in board["passives"] if p["section"] == "bypass"}
    rows = {r["name"]: r for r in board["leds"]["rows"]}
    drivers = {
        n: p for p in board["chips"] if p["section"] == "led_panel" for n in p["pins"].values()
    }
    diodes = {p["pins"]["A"]: p for p in board["passives"] if p["model"] == "KT-0603R"}
    leds = {
        p["pins"]["1"]: (drivers[p["pins"]["1"]], p, diodes[p["pins"]["2"]])
        for p in board["passives"]
        if p["section"] == "led_panel" and p["model"] == "10k"
    }
    grouped = defaultdict(list)
    lamps = defaultdict(list)
    for n, grp in assignment.items():
        if n.startswith("@"):
            lamps[grp].append(n[1:])
        elif n != "HEADER":
            grouped[grp] += members[n]
    order = sorted(
        lamps,
        key=lambda k: (k != assignment["HEADER"], min(layout.ROWS.index(n) for n in lamps[k])),
    )
    cards = []
    for j, g in enumerate(order):
        c = layout.Card(j + 1, caps)
        cards.append(c)
        for side in layout.SIDES:
            c.free[side] = [(10.65, 0.75, 89.35, 99.25)]
        if not j:
            for i, p in enumerate(board["connectors"]):
                c.item(p, 25.4 + (i % 4) * 16.4, 96.5 - 5 * (i // 4))
            for side in layout.SIDES:
                c.block(side, 8, 73, 92, 100)
        for i, r in enumerate(sorted(lamps[g], key=layout.ROWS.index)):
            c.row(rows[r], "north" if i else "south", leds)
        # Place large packages first. Group identical packages to avoid fragmented gaps.
        for p in sorted(grouped[g], key=lambda p: -math.prod(layout.module(p))):
            if not layout.reserve(c, p):
                raise ValueError(f"No space B{j + 1:02} {p['ref']} {p['model']}")
    chip_nets = {p["ref"]: layout.unique_nets(p) for p in board["chips"]}
    adjacent = defaultdict(list)
    for c in cards:
        for n in set().union(*(chip_nets[p["ref"]] for p in c.parts if p["ref"] in chip_nets)):
            adjacent[n].append(c)
    for p in board["passives"]:
        if p["section"] != "weak_low":
            continue
        for c in sorted(adjacent[p["pins"]["1"]], key=lambda c: -c.nets[p["pins"]["1"]]):
            fit = c.find(layout.dims(p))
            if fit:
                c.item(p, *fit[1])
                x, y, side, a = fit[1]
                w, h = layout.dims(p, a)
                c.block(
                    side, x - (w + 0.5) / 2, y - (h + 0.5) / 2, x + (w + 0.5) / 2, y + (h + 0.5) / 2
                )
                break
        else:
            raise ValueError("pull-down does not fit")
    return dict(
        width_mm=100,
        height_mm=100,
        thickness_mm=1.6,
        pitch_mm=pitch,
        layers=["signal", "GND", "VCC", "signal"],
        holes_mm=layout.MOUNTS,
        drill_mm=3.2,
        hole_keepout_radius_mm=3.5,
        interconnect_keepouts_mm=[(0, 8, 10.4, 92), (89.6, 8, 100, 92)],
        boards=[c.data() for c in cards],
    )


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--solver", type=Path, default=ROOT / "split")
    a.add_argument("--dest", type=Path, default=ROOT)
    a.add_argument("--cards", type=int, default=30)
    a.add_argument("--seed", type=int, default=171)
    a.add_argument("--pitch", type=float, default=32)
    args = a.parse_args()
    raw = layout.DEFAULT.read_bytes()
    board = json.loads(raw)
    allocation = solve(board, args.cards, args.solver, args.seed)
    plan = pack(board, allocation, args.pitch)
    report = layout.publish(board, hashlib.sha256(raw).hexdigest(), args.dest, plan=plan)
    (args.dest / "split.json").write_text(json.dumps(allocation, indent=2))
    counts = [c["off_card_signals"] for c in report["boards"]]
    print(max(counts), sum(counts), report["interboard_nets"], len(counts))
    assert max(counts) <= 288
