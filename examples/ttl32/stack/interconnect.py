#!/usr/bin/env python3
"""Plan physical DF40C card-to-flex terminals on the frozen mechanical layout."""

import csv
import hashlib
import json
import math
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "results/stack"
PLUG = "DF40C-120DP-0.4V(51)"
SOCKET = "DF40C-120DS-0.4V(51)"
EDGES = ("left", "right")
LEVELS = (22.5, 50.0, 77.5)
FACES = ("top", "bottom")
SLOTS = [(y, side) for y in LEVELS for side in FACES]
PATTERN = ("GND", "signal", "signal", "GND", "signal", "signal", "GND", "signal", "signal", "VCC")
SIGNALS = [i for i in range(1, 121) if PATTERN[(i - 1) % 10] == "signal"]
SIGNALS_PER_SIDE = len(SLOTS) * len(SIGNALS)


def require(condition, text):
    if not condition:
        raise ValueError(text)


def source(root):
    raw = (root / "layout.json").read_bytes()
    check = json.loads((root / "assembly-check.json").read_bytes())
    require(hashlib.sha256(raw).hexdigest() == check["layout_sha256"], "layout digest mismatch")
    cards = json.loads(raw)["boards"]
    parts = {p["ref"]: (c["id"], p) for c in cards for p in c["parts"]}
    points = {}
    with (root / "interboard.csv").open(newline="") as file:
        old = csv.field_size_limit(2**21)
        try:
            for entry in csv.DictReader(file):
                if entry["kind"] == "power":
                    continue
                net = entry["net"]
                ends = defaultdict(list)
                for endpoint in entry["endpoints"].split():
                    board, pin = endpoint.split(":", 1)
                    card, part = parts[pin.split(".")[0]]
                    require(card == board, "endpoint moved")
                    ends[card].append(part)
                points[net] = ends
        finally:
            csv.field_size_limit(old)
    require(len(points) + 2 == check["interboard_nets"], "missing signals")
    return cards, points, check["layout_sha256"]


def split(points):
    """Keep every signal entirely on one side plane. Balance every card independently."""
    xvotes = {}
    attached = Counter()
    for net, ends in points.items():
        xvotes[net] = sum(sum(p["x"] - 50 for p in pins) / len(pins) for pins in ends.values())
        attached.update(ends.keys())
    require(max(attached.values()) <= 2 * SIGNALS_PER_SIDE, "card over capacity")
    counts = Counter()
    lanes = {}
    # Many-board clocks and buses are the hardest to place. Allocate these first.
    for net in sorted(points, key=lambda n: (-len(points[n]), -abs(xvotes[n]), n)):
        options = []
        for edge in EDGES:
            cost = xvotes[net] if edge == "left" else -xvotes[net]
            for card in points[net]:
                k = counts[card, edge]
                if k >= SIGNALS_PER_SIDE:
                    break
                cost += 80 * (k / (attached[card] / 2)) ** 2
            else:
                options.append((cost, edge))
        require(options, f"No common side for {net}")
        edge = min(options)[1]
        lanes[net] = edge
        for card in points[net]:
            counts[card, edge] += 1
    return lanes


def location(pin, x, y, side):
    """C22426477 rotated 90 degrees after optional local X mirror."""
    if pin <= 120:
        u = -11.8 + ((pin - 1) // 2) * 0.4
    else:
        u = 12.275 if pin <= 122 else -12.275
    v = -1.355 if pin % 2 else 1.355
    return round(x - v, 4), round(y + (u if side == "top" else -u), 4)


def mate(pin):
    # The two catalogue land patterns do not use the same pad numbering.
    # Flip the FPC about the connector's long axis, preserving the column.
    if pin > 120:
        return ""
    column = (pin - 1) // 2
    return 61 + column if pin % 2 else 60 - column


def critical(net):
    return net.startswith(("CT_", "CLK", "RESET_N")) or net.endswith("_CLK")


def assign(board, edge, points):
    slot_count = math.ceil(len(points) / len(SIGNALS))
    require(slot_count <= len(SLOTS), "insufficient connector area")

    def distance(net, index):
        y, side = SLOTS[index]
        pins = points[net]
        return sum(abs(p["y"] - y) + 10 * (p["side"] != side) for p in pins) / len(pins)

    dist = {n: [distance(n, i) for i in range(len(SLOTS))] for n in points}
    if not dist:
        return [], []
    selected = min(
        combinations(range(len(SLOTS)), slot_count),
        key=lambda slots: sum(min(d[i] for i in slots) for d in dist.values()),
    )
    buckets = {i: [] for i in selected}

    def preference(n):
        scores = sorted(dist[n][i] for i in selected)
        return not critical(n), -(scores[1] - scores[0]) if len(scores) > 1 else 0, n

    for net in sorted(points, key=preference):
        slot = min(
            (i for i in selected if len(buckets[i]) < len(SIGNALS)), key=lambda i: dist[net][i]
        )
        buckets[slot].append(net)

    connectors = []
    pins = []
    for index, nets in buckets.items():
        y, side = SLOTS[index]
        x = 4 if edge == "left" else 96
        ref = f"JX{int(board[1:]):02d}{EDGES.index(edge) * 6 + index + 1:02d}"
        connectors.append(
            dict(
                board=board,
                ref=ref,
                model=PLUG,
                part_id="C22426477",
                side=side,
                x=x,
                y=y,
                rotation=90,
                edge=edge,
            )
        )
        signals = set(SIGNALS)
        chosen = {}
        for net in sorted(nets, key=lambda n: (not critical(n), n)):
            ends = points[net]
            center = sum(p["y"] for p in ends) / len(ends)

            def cost(pin):
                px, py = location(pin, x, y, side)
                shielded = PATTERN[((pin - 1) % 10) ^ 1] == "GND"
                inside = (px > x) == (edge == "left")
                return 50 * (critical(net) and not shielded) + abs(center - py) + 1.6 * (
                    not inside
                ), pin

            pin = min(signals, key=cost)
            signals.remove(pin)
            chosen[pin] = net
        for pin in range(1, 125):
            if pin > 120:
                kind, net = "mechanical", ""
            elif pin in signals:
                kind, net = "spare", ""
            elif pin in chosen:
                kind, net = "signal", chosen[pin]
            else:
                kind, net = "power", PATTERN[(pin - 1) % 10]
            px, py = location(pin, x, y, side)
            pins.append(
                dict(
                    board=board,
                    ref=ref,
                    pin=pin,
                    net=net,
                    kind=kind,
                    mate_pin=mate(pin),
                    x=px,
                    y=py,
                )
            )
    return connectors, pins


def write_csv(path, rows):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="") as file:
        out = csv.DictWriter(file, list(rows[0]), lineterminator="\n")
        out.writeheader()
        out.writerows(rows)
    tmp.replace(path)


def check_plan(placements, pins, points):
    """Audit both card and mating pad coordinates and net continuity."""
    units = {}
    seen = defaultdict(dict)
    used = set()
    boxes = defaultdict(list)
    connector_nets = defaultdict(dict)
    for row in placements:
        bid, ref = row["board"], row["ref"]
        require(ref not in units, "duplicate reference")
        require(
            row["model"] == PLUG and row["part_id"] == "C22426477" and row["rotation"] == 90,
            f"invalid connector at {ref}",
        )
        units[ref] = row
        x, y = row["x"], row["y"]
        require(
            (x, row["edge"]) in ((4, "left"), (96, "right")) and row["side"] in FACES, "bad edge"
        )
        # The longer socket envelope includes the ±0.2 mm length tolerance.
        require(8 <= y - 13.4 and y + 13.4 <= 92, f"{ref} outside strip")
        group = boxes[bid, row["side"], x]
        require(all(abs(t - y) >= 27.3 for t in group), f"{ref}: insufficient end gap")
        group.append(y)
    for row in pins:
        ref, pin, net = row["ref"], row["pin"], row["net"]
        plug = units[ref]
        bid = plug["board"]
        require((ref, pin) not in used and 1 <= pin <= 124, f"duplicate or invalid pin at {ref}")
        used.add((ref, pin))
        require(
            row["board"] == bid
            and (row["x"], row["y"]) == location(pin, plug["x"], plug["y"], plug["side"]),
            f"{ref}: off-centre terminal",
        )
        socket = row["mate_pin"]
        if pin > 120:
            require(
                not net and row["kind"] == "mechanical" and not socket, "mechanical pad connected"
            )
            continue
        require(1 <= socket <= 120 and socket not in connector_nets[ref], "invalid mating pin")
        # Socket 1..60 count backwards on the lower row, 61..120 forwards above.
        col = 60 - socket if socket <= 60 else socket - 61
        require(col == (pin - 1) // 2 and (socket > 60) == bool(pin % 2), f"{ref}: reversed FPC")
        connector_nets[ref][socket] = net
        role = PATTERN[(pin - 1) % 10]
        if role != "signal":
            require(row["kind"] == "power" and net == role, f"{ref}: rail assignment")
        elif not net:
            require(row["kind"] == "spare", "unexpected vacant terminal")
        else:
            require(
                row["kind"] == "signal" and bid in points[net] and bid not in seen[net],
                f"{ref}: duplicate or invalid {net}",
            )
            if critical(net):
                # Adjacent in the same row or directly opposite.
                require(
                    any(
                        PATTERN[(i - 1) % 10] == "GND"
                        for i in (pin - 2, pin + 2, ((pin - 1) ^ 1) + 1)
                        if 1 <= i <= 120
                    ),
                    f"{net}: missing nearby ground",
                )
            seen[net][bid] = (plug["edge"], ref, socket)
    require(len(used) == len(units) * 124, "missing board pads")
    require(seen.keys() == points.keys(), "missing network")
    for net, ends in seen.items():
        require(ends.keys() == points[net].keys(), f"incomplete {net}")
        require(len({e[0] for e in ends.values()}) == 1, f"{net}: side crossing")
    return seen


def sideplane(ends, cards):
    routes = []
    loads = Counter()
    for net, terminals in sorted(ends.items()):
        first, last = min(terminals), max(terminals)
        edge = terminals[first][0]
        numbered = [int(b[1:]) for b in (first, last)]
        for boundary in range(*numbered):
            loads[edge, boundary] += 1
        routes.append(
            dict(
                edge=edge,
                net=net,
                clock_or_reset=critical(net),
                first=first,
                last=last,
                span_mm=(numbered[1] - numbered[0]) * 16,
                contacts=" ".join(
                    f"{b}:F{r[2:]}.{p}" for b, (_, r, p) in sorted(terminals.items())
                ),
            )
        )
    sections = []
    for i in range(1, len(cards)):
        sections.append(
            dict(
                upper=cards[i - 1]["id"],
                lower=cards[i]["id"],
                left_signals=loads["left", i],
                right_signals=loads["right", i],
            )
        )
    return routes, sections


def envelope(sets, summary, placements, digest):
    peaks = {s: max(e[s + "_signals"] for e in sets) for s in EDGES}
    # Estimate only through tracks crossing a horizontal cut. Excludes the
    # local fanouts, power conductors and pad/via fields.
    examples = []
    for pitch in (0.2, 0.325):
        tracks = math.floor(76 * 0.60 / pitch)
        examples.append(
            dict(
                track_pitch_mm=pitch,
                usable_width_mm=76,
                packing=0.60,
                per_layer=tracks,
                min_signal_layers={s: math.ceil(n / tracks) for s, n in peaks.items()},
            )
        )
    return dict(
        format="ttl32.sideplane/1",
        layout_sha256=digest,
        plug=PLUG,
        socket=SOCKET,
        contacts_per_pair=120,
        signals_per_pair=72,
        gnd_per_pair=36,
        vcc_per_pair=12,
        left_right_capacity=[432, 432],
        max_signals_per_board=864,
        actual_peak=max(summary, key=lambda c: c["signals"])["signals"],
        signal_terminals=sum(row["signals"] for row in summary),
        fitted_pairs=len(placements),
        ground_terminals=36 * len(placements),
        supply_terminals=12 * len(placements),
        peak_side_traversals=peaks,
        peak_total_traversals=max(s["left_signals"] + s["right_signals"] for s in sets),
        trace_screens=examples,
        connector_capacity_passed=True,
        pin_assignment_passed=True,
        flex_routed=False,
        sideplane_routed=False,
        signal_and_power_verified=False,
        assembly_ready=False,
    )


def build(root=ROOT):
    cards, points, digest = source(root)
    lanes = split(points)
    grouped = defaultdict(dict)
    for net, ends in points.items():
        for board, parts in ends.items():
            grouped[board, lanes[net]][net] = parts
    placements = []
    allpins = []
    counts = []
    for c in cards:
        board = c["id"]
        counts_by_edge = {}
        populated = 0
        for edge in EDGES:
            nets = grouped[board, edge]
            conns, pins = assign(board, edge, nets)
            placements += conns
            allpins += pins
            populated += len(conns)
            counts_by_edge[edge] = len(nets)
        total = sum(counts_by_edge.values())
        counts.append(
            dict(
                board=board,
                **counts_by_edge,
                signals=total,
                populated_pairs=populated,
                ground=populated * 36,
                vcc=populated * 12,
                contacts=populated * 120,
                nc=populated * 72 - total,
                spare_with_12=864 - total,
            )
        )
    graph = check_plan(placements, allpins, points)
    routes, sections = sideplane(graph, cards)
    report = envelope(sections, counts, placements, digest)
    dest = root / "interconnect"
    dest.mkdir(parents=True, exist_ok=True)
    write_csv(dest / "placements.csv", placements)
    write_csv(dest / "pinout.csv", allpins)
    write_csv(dest / "capacity.csv", counts)
    write_csv(dest / "sideplanes.csv", routes)
    write_csv(dest / "boundaries.csv", sections)
    (dest / "review.json").write_text(json.dumps(report, indent=2) + "\n")
    return placements, allpins, counts


if __name__ == "__main__":
    connectors, pins, summary = build()
    print(len(connectors), "pairs,", sum(r["signals"] for r in summary), "signal terminals")
