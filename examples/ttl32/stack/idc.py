#!/usr/bin/env python3
"""Map the 100 mm TTL32 cards to single-ended 50-way IDC ribbon harnesses."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from itertools import combinations
import math
from pathlib import Path

if __package__:
    from .interconnect import critical, require, source, write_csv
    from .pcbcraft import connector_xy
else:
    from interconnect import critical, require, source, write_csv
    from pcbcraft import connector_xy

ROOT = Path(__file__).resolve().parents[1] / "results/idc"
PART = "C5147213"
MODEL = "X1270WVS-2x25A-9TV01"
PINS = tuple(range(1, 51))
GND = frozenset(range(3, 49, 5))
VCC = frozenset((2, 17, 34, 49))
SIGNALS = tuple(p for p in PINS if p not in GND | VCC)
SHIELDED = {p for p in SIGNALS if {p - 1, p + 1} & GND}
LEVELS = (29, 71)
EDGES = {"left": (5.25, 90), "right": (94.75, 270)}
FACES = ("top", "bottom")
CAPACITY = 8 * len(SIGNALS)


# Mechanical planning only. A native build verifies against the released part.
def sample_model():
    return {
        "part_id": PART,
        "pads": [
            dict(
                number=str(p),
                xy_mm=[round(-15.24 + 1.27 * ((p - 1) // 2), 6), -1.949958 if p % 2 else 1.949958],
            )
            for p in PINS
        ],
    }


def sites(model):
    result = []
    for edge, (x, rot) in EDGES.items():
        for y in LEVELS:
            for face in FACES:
                xy = connector_xy(PART, x, y, face, rot, model=model)
                require(set(xy) == set(PINS), "expected 50 pins")
                for pin, (px, py) in xy.items():
                    require(abs(px - x) < 2.01 and abs(py - y) < 15.26, "unexpected pad position")
                    require(
                        ((px > x) == (edge == "left")) == (pin % 2 == 1),
                        "unexpected odd/even numbering",
                    )
                    sy = (1 if rot == 90 else -1) * (1 if face == "top" else -1)
                    require(
                        abs((py - y) * sy - (-15.24 + 1.27 * ((pin - 1) // 2))) < 0.002,
                        "pin order reversed",
                    )
                result.append(
                    (
                        dict(
                            model=MODEL,
                            part_id=PART,
                            side=face,
                            x=x,
                            y=y,
                            rotation=rot,
                            edge=edge,
                            w=6.30,
                            h=38.05,
                        ),
                        xy,
                    )
                )
    return result


def assign(ends, slots):
    """Cost each legal contact against real component centres and layer changes.

    Prioritise a ground-adjacent ribbon conductor for clocks, then improve local
    choices by exchanging pairs. Empty contacts participate in exchanges.
    """
    positions = [
        (k, p, *xy[p], unit["side"]) for k, (unit, xy) in enumerate(slots) for p in SIGNALS
    ]
    costs = {}
    for name, pts in ends.items():
        xs = [p["x"] for p in pts]
        ys = [p["y"] for p in pts]
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        lx, rx, ly, ry = min(xs), max(xs), min(ys), max(ys)
        faces = {p["side"] for p in pts}
        priority = critical(name)
        scores = []
        for _, pin, x, y, face in positions:
            added = max(lx - x, x - rx, 0) + max(ly - y, y - ry, 0)
            scores.append(
                round(
                    1000
                    * (
                        added
                        + 0.15 * (abs(x - mx) + abs(y - my))
                        + 10 * (face not in faces)
                        + 2 * (pin % 2 == 0)
                        + 500 * (priority and pin not in SHIELDED)
                    )
                )
            )
        costs[name] = scores
    empty = [0] * len(positions)
    costs[None] = empty

    def urgency(name):
        scores = sorted(costs[name])
        return (not critical(name), scores[0] - scores[min(35, len(scores) - 1)], name)

    choice = [None] * len(positions)
    free = set(range(len(positions)))
    for name in sorted(ends, key=urgency):
        idx = min(free, key=lambda j: (costs[name][j], j))
        free.remove(idx)
        choice[idx] = name
    for _ in range(4):
        changed = False
        for i in range(len(choice)):
            a = costs[choice[i]]
            best = 0
            for j in range(i + 1, len(choice)):
                b = costs[choice[j]]
                gain = a[i] + b[j] - a[j] - b[i]
                if gain > best:
                    best, other = gain, j
            if best > 0:
                choice[i], choice[other] = choice[other], choice[i]
                changed = True
        if not changed:
            break
    return {(pos[0], pos[1]): net for pos, net in zip(positions, choice) if net}


def populated(ends, slots):
    count = max(
        math.ceil(len(ends) / len(SIGNALS)), math.ceil(sum(map(critical, ends)) / len(SHIELDED))
    )
    require(count <= len(slots), "not enough ground-adjacent clock positions")
    top = [i for i, (u, _) in enumerate(slots) if u["side"] == "top"]
    fixed = top if count > len(top) else []
    available = [i for i in range(len(slots)) if i not in fixed] if fixed else top
    options = [
        tuple(sorted(fixed + list(added))) for added in combinations(available, count - len(fixed))
    ]
    if len(options) == 1:
        return options[0]
    distance = {}
    for name, parts in ends.items():
        distance[name] = [
            sum(
                abs(u["x"] - p["x"]) + abs(u["y"] - p["y"]) + 10 * (p["side"] != u["side"])
                for p in parts
            )
            / len(parts)
            for u, _ in slots
        ]

    # Capacity-aware estimate, to avoid dropping the nearest socket on a crowded edge.
    def estimate(group):
        room = {s: len(SIGNALS) for s in group}
        total = 0
        for d in sorted(
            distance.values(), key=lambda d: min(d[s] for s in group) - max(d[s] for s in group)
        ):
            chosen = min((i for i in group if room[i]), key=lambda i: d[i])
            room[chosen] -= 1
            total += d[chosen]
        return total

    return min(options, key=estimate)


def plan(board, ends, slots):
    require(len(ends) <= CAPACITY, f"{board} needs {len(ends)} signals, capacity {CAPACITY}")
    indices = populated(ends, slots)
    assigned = assign(ends, [slots[i] for i in indices])
    units, pins = [], []
    for i, index in enumerate(indices):
        pose, xy = slots[index]
        ref = f"JX{board[1:]}{index + 1:02d}"
        unit = dict(board=board, ref=ref, **pose)
        units.append(unit)
        for p in PINS:
            net = "GND" if p in GND else "VCC" if p in VCC else assigned.get((i, p), "")
            kind = "power" if p not in SIGNALS else "signal" if net else "spare"
            x, y = xy[p]
            pins.append(dict(board=board, ref=ref, pin=p, net=net, kind=kind, mate_pin=p, x=x, y=y))
    return units, pins


def audit(cards, points, units, pins, slots, layout, *, selected=None):
    require(layout["width_mm"] == layout["height_mm"] == 100, "incorrect outline")
    lookup = {}
    used = set()
    ends = defaultdict(dict)
    for c in cards:
        bid = c["id"]
        attached = {n: v[bid] for n, v in points.items() if bid in v}
        indices = populated(attached, slots) if selected is None else selected[bid]
        require(
            len(indices) == len(set(indices)) and all(0 <= i < len(slots) for i in indices),
            "bad populated slot",
        )
        for i in indices:
            pose, xy = slots[i]
            ref = f"JX{bid[1:]}{i + 1:02d}"
            require(ref not in lookup, "duplicate reference")
            lookup[ref] = (dict(board=bid, ref=ref, **pose), xy)
            x, y = pose["x"], pose["y"]
            require(8 <= y - pose["h"] / 2 and y + pose["h"] / 2 <= 92, "outside reserved strip")
            for part in c["parts"]:
                if part["side"] != pose["side"]:
                    continue
                gap = max(
                    abs(part["x"] - x) - (part["w"] + pose["w"]) / 2,
                    abs(part["y"] - y) - (part["h"] + pose["h"]) / 2,
                )
                require(gap >= 0.5 - 1.0e-6, f"{bid} {ref} conflicts with {part['ref']}")
    require(
        len(units) == len(lookup) and {u["ref"] for u in units} == lookup.keys(), "missing header"
    )
    for u in units:
        require(u == lookup[u["ref"]][0], "unexpected placement")
    for row in pins:
        ref, p, bid, net = row["ref"], row["pin"], row["board"], row["net"]
        u, xy = lookup[ref]
        require(
            (ref, p) not in used and p in PINS and row["mate_pin"] == p,
            "duplicate or reversed ribbon pin",
        )
        used.add((ref, p))
        require(u["board"] == bid and (row["x"], row["y"]) == xy[p], "pad location mismatch")
        if p in GND or p in VCC:
            require(
                row["kind"] == "power" and net == ("GND" if p in GND else "VCC"), "incorrect rail"
            )
        elif not net:
            require(row["kind"] == "spare", "invalid unused conductor")
        else:
            require(
                row["kind"] == "signal"
                and net in points
                and bid in points[net]
                and bid not in ends[net],
                "misassigned signal",
            )
            require(not critical(net) or p in SHIELDED, f"{net} needs adjacent GND conductor")
            ends[net][bid] = (ref, p)
    require(len(used) == len(units) * 50, "missing pin")
    require(points.keys() == ends.keys(), "missing signal")
    for net, active in ends.items():
        require(len(active) >= 2 and active.keys() == points[net].keys(), f"incomplete {net}")
    return ends


SOCKET = "X1270H1-2x25-PTV01"
FLAT = "XPD0.635-A30PXX-IDC"
STRAND = 0.635
Z_EXIT = 7.20
Z_END = 1.16
RADIUS = round(Z_EXIT - Z_END, 6)
CLAMP_X = 72.50
BEND_X = round(CLAMP_X - RADIUS, 6)
STACK_SPACING = 180
FILL = 0.60


def pose(board, depth):
    return divmod(int(board[1:]) - 1, depth)


def conductor(ref, pin):
    return f"W{ref[2:]}-{pin:02}"


def exits(units, layout, *, towers=None):
    depth = len(layout["boards"]) // 2
    if towers is None:
        require(
            [b["id"] for b in layout["boards"]] == [f"B{i + 1:02}" for i in range(2 * depth)],
            "expected consecutive cards in two stacks",
        )
        require(depth >= 1, "two equal stacks are required")
    else:
        require(set(towers) == {b["id"] for b in layout["boards"]}, "incomplete tower map")
    require(layout["thickness_mm"] == 1.6, "mating height needs review for new board thickness")
    pitch = layout["pitch_mm"]
    cables = []
    boxes = []
    for u in units:
        if towers is None:
            col, level = pose(u["board"], depth)
            tower = "LR"[col]
            origin = (col - 0.5) * STACK_SPACING
            plane = -level * pitch
            y = u["y"] - 50
        else:
            location = towers[u["board"]]
            tower, level = location["tower"], location["level"] - 1
            origin, plane = location["x_mm"], location["z_mm"]
            y = location["y_mm"] + u["y"] - 50
        sx = -1 if u["edge"] == "left" else 1
        sz = 1 if u["side"] == "top" else -1
        sy = -sx * sz

        def sample(x, z):
            return [round(origin + sx * x, 6), y, round(plane + sz * z, 6)]

        line = [sample(abs(u["x"] - 50), Z_EXIT)]
        for index in range(13):
            t = math.pi * index / 24
            line.append(sample(BEND_X + RADIUS * math.sin(t), Z_END + RADIUS * math.cos(t)))
        cables.append(
            dict(
                cable="W" + u["ref"][2:],
                board=u["board"],
                ref=u["ref"],
                tower=tower,
                level=level + 1,
                edge=u["edge"],
                side=u["side"],
                socket=SOCKET,
                wire1_y_mm=round(y - 24.5 * sy * STRAND, 6),
                wire_step_y_mm=sy * STRAND,
                start_x_mm=line[0][0],
                center_y_mm=y,
                start_z_mm=line[0][2],
                bend_x_mm=line[1][0],
                end_x_mm=line[-1][0],
                end_z_mm=line[-1][2],
                exit_length_mm=round(BEND_X - abs(u["x"] - 50) + math.pi * RADIUS / 2, 4),
                points=line,
            )
        )
        # AABBs include the full quarter-circle and a nominal 0.711 mm cable thickness.
        # Plug+mated socket share a single conservative 12 mm face-height budget.
        boxes.append((line[0][0], y, plane + sz * 6.8, 6.30, 38.45, 12, u["ref"]))
        x = (line[0][0] + line[-1][0]) / 2
        z = (line[0][2] + line[-1][2]) / 2
        boxes.append((x, y, z, abs(x - line[0][0]) * 2 + 0.711, 31.979, RADIUS + 0.711, u["ref"]))
    clearance = (math.inf,)
    for index, a in enumerate(boxes):
        for b in boxes[:index]:
            if a[6] == b[6]:
                continue
            d = round(max(abs(a[i] - b[i]) - (a[i + 3] + b[i + 3]) / 2 for i in range(3)), 5)
            clearance = min(clearance, (d, a[6], b[6]))
    require(clearance[0] > 0, f"overlapping connector / cable exits {clearance}")
    return cables, clearance


def loom(ends, depth, *, towers=None):
    """Link taps in service order. Limit each splice to three conductors."""
    chain = (
        list(towers)
        if towers is not None
        else [f"B{i:02}" for i in [*range(1, depth + 1), *range(2 * depth, depth, -1)]]
    )
    rank = {name: i for i, name in enumerate(chain)}

    def order(board):
        return rank[board]

    def tower(board):
        return towers[board]["tower"] if towers is not None else pose(board, depth)[0]

    labels = {}
    nets = []
    joints = []
    jumpers = []
    loads = Counter()
    for idx, (net, taps) in enumerate(sorted(ends.items()), 1):
        boards = sorted(taps, key=order)
        wires = [conductor(*taps[b]) for b in boards]
        n = len(wires)
        prefix = f"{idx:04}"
        group = [f"S{prefix}-{k + 1:02}" for k in range(max(1, n - 2))]
        links = [f"L{prefix}-{k + 1:02}" for k in range(len(group) - 1)]
        contacts = defaultdict(list)
        for i, w in enumerate(wires):
            joint = group[max(0, min(i - 1, len(group) - 1))]
            require(w not in labels, "wire shorted across networks")
            labels[w] = joint
            contacts[joint].append(w)
        for j, name in enumerate(links):
            contacts[group[j]].append(name)
            contacts[group[j + 1]].append(name)
            jumpers.append(dict(jumper=name, net=net, start=group[j], end=group[j + 1]))
        for j, name in enumerate(group):
            links_at_tap = contacts[name]
            require(len(links_at_tap) == min(n, 3), "incorrect splice degree")
            joints.append(
                dict(
                    joint=name,
                    net=net,
                    anchor=boards[j + 1],
                    count=len(links_at_tap),
                    ends=" ".join(links_at_tap),
                )
            )
        cross = tower(boards[0]) != tower(boards[-1])
        for boundary in range(order(boards[0]), order(boards[-1])):
            loads[boundary] += 1
        nets.append(
            dict(
                net=net,
                clock_or_reset=critical(net),
                cross_tower=cross,
                count=n,
                boards=" ".join(boards),
                conductors=" ".join(wires),
                joints=" ".join(group),
            )
        )
    # One conductor per distinct signal crossing this cut.
    cuts = []
    area = math.pi * (STRAND / 2) ** 2 / FILL
    for i, (a, b) in enumerate(zip(chain, chain[1:])):
        leg = "left" if i < depth - 1 else "bridge" if i == depth - 1 else "right"
        if towers is not None:
            leg = tower(a) if tower(a) == tower(b) else "bridge"
        cuts.append(
            dict(
                leg=leg,
                start=a,
                end=b,
                signal_cores=loads[i],
                trial_area_mm2=round(area * loads[i], 2),
                trial_square_mm=round(math.sqrt(area * loads[i]), 2),
            )
        )
    return nets, joints, jumpers, labels, cuts


def fanout(cables, pins, labels):
    lookup = {c["ref"]: c for c in cables}
    rows = []
    for pin in pins:
        ref, p = pin["ref"], pin["pin"]
        cable = lookup[ref]
        label = conductor(ref, p)
        net = pin["net"]
        if pin["kind"] == "signal":
            target = labels[label]
        elif pin["kind"] == "power":
            target = f"RAIL-{pin['board']}-{net}"
        else:
            target = "INSULATE-" + label
        rows.append(
            dict(
                wire=label,
                cable=cable["cable"],
                board=pin["board"],
                ref=ref,
                pin=p,
                stripe=p == 1,
                kind=pin["kind"],
                net=net,
                target=target,
                split_x_mm=cable["end_x_mm"],
                split_y_mm=round(cable["wire1_y_mm"] + (p - 1) * cable["wire_step_y_mm"], 6),
                split_z_mm=cable["end_z_mm"],
            )
        )
    return rows


def continuity(rows, pins, joints, jumpers):
    """Trace the free ends through actual splice groups, independent of net order."""
    pinmap = {(p["ref"], p["pin"]): p for p in pins}
    expected = defaultdict(set)
    endpoints = {}
    for row in rows:
        key = (row["ref"], row["pin"])
        p = pinmap.pop(key)
        w = conductor(*key)
        require(
            w == row["wire"]
            and w.split("-")[0] == row["cable"]
            and p["board"] == row["board"]
            and p["net"] == row["net"]
            and row["kind"] == p["kind"],
            "incorrect split label",
        )
        require(row["stripe"] == (p["pin"] == 1), "wrong red stripe")
        if p["kind"] == "signal":
            expected[p["net"]].add(w)
            endpoints[w] = {row["target"]}
        elif p["kind"] == "power":
            require(
                row["target"] == f"RAIL-{p['board']}-{p['net']}", "power mapped to incorrect group"
            )
        else:
            require(row["target"] == "INSULATE-" + w, "spare must be insulated")
    require(not pinmap, "missing conductors")
    for link in jumpers:
        name = link["jumper"]
        require(name not in endpoints and link["start"] != link["end"], "jumper short")
        endpoints[name] = {link["start"], link["end"]}
    entries = {j["joint"]: j for j in joints}
    require(len(entries) == len(joints), "duplicate splice")
    actual = defaultdict(set)
    graph = defaultdict(set)
    for key, j in entries.items():
        connected = j["ends"].split()
        require(
            len(set(connected)) == len(connected) == j["count"] and len(connected) in (2, 3),
            "bad splice",
        )
        for wire in connected:
            require(wire in endpoints and key in endpoints[wire], "incorrect wire at joint")
            actual[wire].add(key)
            graph[wire].add(key)
            graph[key].add(wire)
    require(dict(actual) == endpoints, "open splice")
    for link in jumpers:
        require(
            entries[link["start"]]["net"] == link["net"] == entries[link["end"]]["net"],
            "jumper joins different signals",
        )
    visited = set()
    for net, wires in expected.items():
        found = set()
        todo = [min(wires)]
        while todo:
            key = todo.pop()
            if key in visited:
                continue
            visited.add(key)
            if key.startswith("W"):
                found.add(key)
            if key in entries:
                require(entries[key]["net"] == net, "wrong splice net")
            todo.extend(graph[key] - visited)
        require(found == wires, f"open/short on {net}")
    require(visited == graph.keys(), "isolated branch")


def raceways(cuts):
    """Try both insulation diameters on the film's proposed external ducts.

    Internal dimensions assume 2 mm side walls. Vertical pairs must be
    balanced. The reference-core scenario is a sensitivity check only.
    """
    result = []
    legs = tuple(dict.fromkeys(c["leg"] for c in cuts))
    for leg in legs if any(k.startswith("T") for k in legs) else ("left", "bridge", "right"):
        peak = max((r["signal_cores"] for r in cuts if r["leg"] == leg), default=0)
        count, outer = (1, 44) if leg == "bridge" else (2, 32)
        wall = 2
        inner = outer - 2 * wall
        for diameter in (STRAND, 0.711):
            area = math.pi * (diameter / 2) ** 2
            per_duct = math.floor(inner * inner * FILL / area)
            for scenario, n in (
                ("signals", peak),
                ("signals_plus_14_per_36", math.ceil(peak * 50 / 36)),
            ):
                result.append(
                    dict(
                        leg=leg,
                        ducts=count,
                        outer_mm=outer,
                        wall_mm=wall,
                        clear_mm=inner,
                        diameter_mm=diameter,
                        scenario=scenario,
                        count=n,
                        max_cores_in_one_duct=math.ceil(n / count),
                        max_fill_pct=round(100 * area * math.ceil(n / count) / (inner * inner), 2),
                        trial_capacity=count * per_duct,
                        remaining=count * per_duct - n,
                    )
                )
    return result


def build(root=ROOT, *, preview=False):
    cards, points, digest = source(root)
    layout = json.loads((root / "layout.json").read_bytes())
    slots = sites(sample_model() if preview else None)
    by_board = defaultdict(dict)
    for net, members in points.items():
        for board, parts in members.items():
            by_board[board][net] = parts
    units, pins, counts = [], [], []
    for c in cards:
        bid = c["id"]
        u, p = plan(bid, by_board[bid], slots)
        units += u
        pins += p
        signals = len(by_board[bid])
        counts.append(
            dict(
                board=bid,
                signals=signals,
                populated_pairs=len(u),
                top=sum(x["side"] == "top" for x in u),
                bottom=sum(x["side"] == "bottom" for x in u),
                ground=len(GND) * len(u),
                vcc=len(VCC) * len(u),
                contacts=len(PINS) * len(u),
                nc=len(SIGNALS) * len(u) - signals,
                spare_with_8=CAPACITY - signals,
            )
        )
    return publish(root, cards, points, digest, layout, slots, units, pins, counts, preview)


def publish(
    root,
    cards,
    points,
    digest,
    layout,
    slots,
    units,
    pins,
    counts,
    preview,
    *,
    selected=None,
    towers=None,
    extra_tables=None,
):
    ends = audit(cards, points, units, pins, slots, layout, selected=selected)
    cables, clearance = exits(units, layout, towers=towers)
    nets, joints, jumpers, labels, cuts = loom(ends, len(cards) // 2, towers=towers)
    rows = fanout(cables, pins, labels)
    continuity(rows, pins, joints, jumpers)
    out = root / "interconnect"
    out.mkdir(parents=True, exist_ok=True)
    outputs = dict(
        placements=units,
        pinout=pins,
        capacity=counts,
        nets=nets,
        joints=joints,
        jumpers=jumpers,
        wiremap=rows,
        boundaries=cuts,
        raceways=raceways(cuts),
        cables=[{k: v for k, v in c.items() if k != "points"} for c in cables],
    )
    if towers is not None:
        outputs["towers"] = list(towers.values())
    if extra_tables:
        outputs.update(extra_tables)
    for name, output in outputs.items():
        if not output and name == "jumpers":
            (out / "jumpers.csv").write_text("jumper,net,start,end\n")
        else:
            write_csv(out / (name + ".csv"), output)
    geometry = dict(
        format="ttl32.idc.exits/1",
        units="mm",
        tower_spacing=STACK_SPACING,
        levels=len(cards) // 2,
        pitch=layout["pitch_mm"],
        z_exit=Z_EXIT,
        z_end=Z_END,
        radius=RADIUS,
        ribbon_width=31.75,
        holder_width=35.5,
        scope="Straight and bent exits only; mated height estimated. No routed wire bundle.",
        cables=cables,
    )
    if towers is not None:
        geometry.update(
            levels=max(r["level"] for r in towers.values()),
            towers=len({r["tower"] for r in towers.values()}),
        )
    (out / "exits.json").write_text(json.dumps(geometry, indent=2) + "\n")
    peak = {
        s: max((r["signal_cores"] for r in cuts if r["leg"] == s), default=0)
        for s in ("left", "bridge", "right")
    }
    if towers is not None:
        peak = {
            leg: max(r["signal_cores"] for r in cuts if r["leg"] == leg)
            for leg in sorted({r["leg"] for r in cuts})
        }
    report = dict(
        format="ttl32.idc/1",
        layout_sha256=digest,
        csv_sha256={
            name: hashlib.sha256((out / (name + ".csv")).read_bytes()).hexdigest()
            for name in outputs
        },
        interboard_sha256=hashlib.sha256((root / "interboard.csv").read_bytes()).hexdigest(),
        pad_source="planning dimensions" if preview else "installed library",
        header=MODEL,
        header_id=PART,
        socket=SOCKET,
        socket_id="C2962252",
        ribbon_family=FLAT,
        boards=len(cards),
        contacts_per_pair=50,
        signals_per_pair=36,
        gnd_per_pair=10,
        vcc_per_pair=4,
        fitted_pairs=len(units),
        max_signals_per_board=CAPACITY,
        actual_peak=max(c["signals"] for c in counts),
        networks=len(nets),
        signal_terminals=len(labels),
        ground_terminals=len(units) * 10,
        supply_terminals=len(units) * 4,
        insulated_ends=sum(c["nc"] for c in counts),
        two_end_nets=sum(n["count"] == 2 for n in nets),
        max_branches=max(n["count"] for n in nets),
        joints=len(joints),
        jumpers=len(jumpers),
        peak_signal_wires=peak,
        trial_wire_diameter_mm=STRAND,
        trial_fill=FILL,
        minimum_exit_envelope_gap_mm_and_refs=clearance,
        minimum_opposing_exit_gap_mm=round(2 * Z_END - 0.711, 3),
        minimum_same_face_body_gap_mm=round(LEVELS[1] - LEVELS[0] - 38.45, 3),
        minimum_adjacent_mated_budget_gap_mm=round(
            layout["pitch_mm"] - layout["thickness_mm"] - 24, 3
        ),
        mated_height_budget_mm=12,
        cross_tower_signals=sum(n["cross_tower"] for n in nets),
        trial_raceway_minimum_remaining_cores=min(row["remaining"] for row in outputs["raceways"]),
        limitations=[
            "Wire size and packing are estimates excluding power, returns, sleeves, splice bodies and bend allowances.",
            "Socket insertion depth, strain relief, wire labels, crimp and splice process need a physical first article.",
            "Cable lengths, hidden branches, power distribution and signal integrity are not verified.",
        ],
        pin_assignment_passed=True,
        logical_splice_continuity_passed=True,
        harness_routed=False,
        power_verified=False,
        assembly_ready=False,
    )
    (out / "review.json").write_text(json.dumps(report, indent=2) + "\n")
    return units, pins, ends


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument(
        "--preview", action="store_true", help="Use planning pad geometry instead of parts.inspect"
    )
    args = parser.parse_args()
    connectors, contacts, signals = build(args.root, preview=args.preview)
    print(
        len(connectors),
        "IDC headers,",
        len(contacts),
        "conductors,",
        len(signals),
        "signal networks",
    )
