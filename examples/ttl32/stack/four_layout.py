#!/usr/bin/env python3
"""Partition TTL32 into small 100 mm cards, without altering chips or nets."""

import argparse
import csv
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

if __package__:
    from . import partition as layout
    from .interconnect import critical
else:
    import partition as layout
    from interconnect import critical


LOCAL = re.compile(r"^(RF[AB]_\d+_|SRAM_\d+_DQ_|FLASH_DQ|XO_OUT$)")


def cluster(board):
    """Contract local buses and LED rows before counting inter-card terminals."""
    rows = {n: "@" + r["name"] for r in board["leds"]["rows"] for n in r["nets"]}
    first, parent = {}, {}

    def root(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    devices = board["chips"] + board["connectors"]
    for part in devices:
        ref = part["ref"]
        key = "HEADER" if ref.startswith("J") else ref
        if part["section"] == "led_panel":
            key = next((rows[n] for n in part["pins"].values() if n in rows), key)
        parent.setdefault(key, key)
        parent[ref] = key
        for n in sorted(layout.unique_nets(part)):
            if LOCAL.match(n):
                parent[root(ref)] = root(first.setdefault(n, ref))
    groups = defaultdict(list)
    for part in devices:
        groups[root(part["ref"])].append(part)
    return groups


def divide(board, limit=26, signals=144):
    """Greedily grow a card around a row or a high-degree logic block.

    An open net consumes a single contact regardless of its local fanout.
    Closing its last remaining block removes that contact. High fanout nets
    contribute less clustering reward than tight point-to-point links.
    """
    groups = cluster(board)
    nets = {k: set().union(*(layout.unique_nets(p) for p in g)) for k, g in groups.items()}
    external = defaultdict(set)
    for key, names in nets.items():
        for name in sorted(names):
            external[name].add(key)
    active = {k: sorted(n for n in names if len(external[n]) > 1) for k, names in nets.items()}
    family = {k: g[0]["section"] for k, g in groups.items()}
    headers = ["HEADER"]
    banks = [k for k, g in groups.items() if any(x["model"] == "SRAM512K" for x in g)]
    registers = [k for k, g in groups.items() if len(g) > 4 and k not in banks + headers]
    rows = ["@" + row for row in layout.ROWS]
    pool = set(groups) - set(headers + banks + registers + rows)
    # Each SRAM byte lane fits three IDC50s. Two independent register
    # groups can share one board without splitting their tri-state outputs.
    cards = [[k] for k in headers + banks]
    block = 2 if limit >= 20 else 1
    cards += [registers[i : i + block] for i in range(0, len(registers), block)]
    # Four 50-pin sockets provide 36 signals each, of which only 16
    # are adjacent to ground wires in the straight ribbon assignment.
    priority = {n for n in external if critical(n)}
    remaining = sum(len(groups[k]) for k in rows) + sum(len(groups[k]) for k in pool)
    while pool or rows:
        first = rows.pop(0) if rows else min(pool, key=lambda k: (-len(active[k]), k))
        target = remaining // math.ceil(remaining / limit)
        card = [first]
        pool.discard(first)
        counts = Counter(active[first])
        exposed = len(counts)
        sensitive = sum(n in priority for n in counts)
        used = len(groups[first])
        while used < target and pool:
            candidates = set().union(*(external[n] for n in counts)) & pool
            if not candidates:
                candidates = set(pool)

            def rank(k, used, target, counts, exposed, sensitive, first):
                n = len(groups[k])
                if n + used > target:
                    return None
                add = gain = important = 0
                for name in active[k]:
                    freq = counts.get(name)
                    if freq is None:
                        add += 1
                        important += name in priority
                    else:
                        close = freq + 1 == len(external[name])
                        add -= int(close)
                        important -= close and name in priority
                        gain += 1 + close + 1 / len(external[name])
                if exposed + add > signals or sensitive + important > 64:
                    return None
                return gain / n + 0.3 * (family[first] == family[k]) - 0.06 * add, k, add, important

            best = max(
                (
                    a
                    for k in candidates
                    if (a := rank(k, used, target, counts, exposed, sensitive, first)) is not None
                ),
                default=None,
            )
            if not best:
                break
            _, key, add, important = best
            sensitive += important
            used += len(groups[key])
            card.append(key)
            pool.remove(key)
            counts.update(active[key])
            exposed += add
        remaining -= used
        cards.append(card)
    return [[p for k in keys for p in groups[k]] for keys in cards]


def pull_position(c, target):
    """Keep each weak pull-down on its own net's logic card."""
    best = None
    for side in layout.SIDES:
        for x, y, r, t in c.free[side]:
            for angle, (w, h) in enumerate(((1.5, 0.65), (0.65, 1.5))):
                a, b = (w + layout.GAP) / 2, (h + layout.GAP) / 2
                if x + 2 * a > r + 1e-6 or y + 2 * b > t + 1e-6:
                    continue
                u = max(x + a, min(target["x"], r - a))
                v = max(y + b, min(target["y"], t - b))
                d = math.hypot(u - target["x"], v - target["y"])
                score = d + 250 * (target["side"] != side)
                cand = score, u, v, side, angle * 90, a, b
                if best is None or cand < best:
                    best = cand
    if not best:
        raise ValueError("No pull-down slot")
    _, u, v, side, angle, a, b = best
    c.block(side, u - a, v - b, u + a, v + b)
    return u, v, side, angle


def prepare(board, cards, pitch):
    """Leave the reverse face free for routing and both IDC strips clear."""
    caps = {p["near"]: p for p in board["passives"] if p["section"] == "bypass"}
    rows = {n: r for r in board["leds"]["rows"] for n in r["nets"]}
    drivers = {n: p for p in board["chips"] for n in p["pins"].values() if n in rows}
    diodes = {p["pins"]["A"]: p for p in board["passives"] if p["model"] == "KT-0603R"}
    lamps = {
        p["pins"]["1"]: (drivers[p["pins"]["1"]], p, diodes[p["pins"]["2"]])
        for p in board["passives"]
        if p["section"] == "led_panel" and p["model"] == "10k"
    }
    results = []
    local = defaultdict(list)
    for j, chips in enumerate(cards):
        c = layout.Card(j + 1, caps)
        for side in layout.SIDES:
            c.free[side] = [(10.65, 0.75, 89.35, 99.25)]
        results.append(c)
        if not j:
            for i, p in enumerate(board["connectors"]):
                c.item(p, 25.4 + (i % 4) * 16.4, 96.5 - 5 * (i // 4))
            c.block("top", 8, 73, 92, 100)
            c.block("bottom", 8, 73, 92, 100)
            continue
        row = next((rows[n] for p in chips for n in p["pins"].values() if n in rows), None)
        if row:
            c.row(row, "south", lamps)
        items = [p for p in chips if not any(n in rows for n in p["pins"].values())]
        if any(p["model"] == "SRAM512K" for p in items):
            mem = [p for p in items if p["model"] == "SRAM512K"]
            mux = [p for p in items if p["model"] != "SRAM512K"]
            for i, p in enumerate(mem):
                c.chip(p, 26 if i < 4 else 74, [18, 32, 68, 82][i % 4], "top", 0 if i < 4 else 180)
            if len(mux) != 2 or len(mem) != 8:
                raise ValueError("Unexpected SRAM data-bus group")
            for p, x in zip(mux, (26, 74)):
                c.chip(p, x, 50, "top")
        elif len(items) in (10, 20) and sum(p["model"] == "74HC574" for p in items) >= 7:
            for m in range(len(items) // 10):
                group = items[10 * m : 10 * (m + 1)]
                for i, p in enumerate(group):
                    col = i // 4 if i < 8 else i - 8
                    y = [15, 32.5, 67.5, 85][i % 4] if i < 8 else 50
                    x = (20.75 + 39 * m + 19.5 * col) if len(items) == 20 else 35 + 30 * col
                    c.chip(p, x, y, "top", 0 if col == 0 else 180)
        else:
            # Fit different SOIC/TSSOP body lengths in four independent
            # columns. The module includes its original bypass capacitor.
            for col in range(4):
                column = items[col::4]
                if not column:
                    continue
                start, stop = (21.0 if row else 1), 99.0
                slots = []
                for p in column:
                    w, h = layout.module(p)
                    angle = 90 if w < h else 0
                    slots.append((p, angle, min(w, h)))
                gap = min(6.0, (stop - start - math.fsum(h for p, a, h in slots)) / len(slots))
                if gap < 0.5:
                    raise ValueError(f"Column overfull B{j + 1:02} {col}")
                y = (start + stop - math.fsum(h + gap for p, a, h in slots)) / 2
                for p, angle, h in slots:
                    c.chip(p, 20.75 + 19.5 * col, y + (h + gap) / 2, "top", angle)
                    y += h + gap
        placed = {p["ref"]: p for p in c.parts}
        for p in chips:
            for n in layout.unique_nets(p):
                local[n].append((j, placed[p["ref"]]))
    for p in board["passives"]:
        if p["section"] != "weak_low":
            continue
        options = local[p["pins"]["1"]]
        j, target = options[0]
        c = results[j]
        c.item(p, *pull_position(c, target))
    data = []
    for c in results:
        q = c.data()
        if not q["name"]:
            q["name"] = "header"
        data.append(q)
    return {
        "width_mm": 100,
        "height_mm": 100,
        "thickness_mm": 1.6,
        "pitch_mm": pitch,
        "layers": ["signal", "GND", "VCC", "signal"],
        "holes_mm": layout.MOUNTS,
        "drill_mm": 3.2,
        "hole_keepout_radius_mm": 3.5,
        "interconnect_keepouts_mm": [(0, 8, 10.4, 92), (89.6, 8, 100, 92)],
        "boards": data,
    }


def audit(board, source_digest, dest, limit, signals):
    """Rebuild terminal incidence independently from the saved card positions."""

    def require(test, what):
        if not test:
            raise ValueError(what)

    raw = (dest / "layout.json").read_bytes()
    plan = json.loads(raw)
    assembly = json.loads((dest / "assembly-check.json").read_bytes())
    digest = hashlib.sha256(raw).hexdigest()
    require(
        plan["source_sha256"] == source_digest and digest == assembly["layout_sha256"],
        "source changed",
    )
    require(plan["layers"] == ["signal", "GND", "VCC", "signal"], "not the requested stack")
    require(plan["width_mm"] == plan["height_mm"] == 100, "wrong outline")
    geometry, cross = layout.inspect(board, plan)
    require(geometry["boards"] == assembly["boards"], "assembly summary changed")
    # An incidence list names physical terminals, not the order of a daisy chain.
    csv.field_size_limit(max(csv.field_size_limit(), 16 * 1024 * 1024))
    with (dest / "interboard.csv").open(newline="") as f:
        seen = set()
        for row in csv.DictReader(f):
            net = row["net"]
            require(net not in seen and net in cross, "duplicate or foreign net " + net)
            seen.add(net)
            expected = cross[net]
            require(set(row["boards"].split()) == set(expected), "incorrect cards on " + net)
            require(row["kind"] == ("power" if net in layout.RAILS else "signal"), "wrong net kind")
            require(
                Counter(row["endpoints"].split())
                == Counter(b + ":" + pin for b, pins in expected.items() for pin in pins),
                "changed terminals on " + net,
            )
        require(seen == set(cross), "missing cross-board net")
    cards = []
    degrees = defaultdict(set)
    incidence = defaultdict(set)
    cuts = Counter()
    for net, bids in cross.items():
        if net in layout.RAILS:
            continue
        indexes = [int(b[1:]) for b in bids]
        cuts[min(indexes)] += 1
        cuts[max(indexes)] -= 1
        for bid in bids:
            incidence[bid].add(net)
    owner = {p["ref"]: b["id"] for b in plan["boards"] for p in b["parts"]}
    chips = {p["ref"]: p for p in board["chips"]}
    for ref, p in chips.items():
        for net in layout.unique_nets(p):
            if LOCAL.match(net):
                degrees[net].add(owner[ref])
    require(all(len(points) == 1 for points in degrees.values()), "local bus was split")
    running = 0
    for i, b in enumerate(plan["boards"], 1):
        bid = b["id"]
        devices = [chips[p["ref"]] for p in b["parts"] if p["ref"] in chips]
        active = incidence[bid]
        clocks = sum(map(critical, active))
        sockets = max(math.ceil(len(active) / 36), math.ceil(clocks / 16))
        memory = [p for p in devices if p["model"] == "SRAM512K"]
        if memory:
            require(len(memory) == 8 and len(devices) == 10, "split SRAM byte lane on " + bid)
            require(len({p["pins"]["DQ0"] for p in memory}) == 1, "mixed SRAM groups")
            domains = Counter(p["pins"]["A0"] for p in memory)
            require(sorted(domains.values()) == [2, 2, 2, 2], "SRAM buffer fanout changed")
        require(len(devices) <= limit, "chip budget exceeded on " + bid)
        require(len(active) <= signals and sockets <= 4, "connector budget exceeded on " + bid)
        require(
            len(active) == geometry["boards"][i - 1]["off_card_signals"], "signal count mismatch"
        )
        running += cuts[i]
        cards.append(
            {
                "board": bid,
                "chips": len(devices),
                "signals": len(active),
                "clock_or_reset": clocks,
                "minimum_sockets": sockets,
                "led_rows": len(b["led_rows"]),
                "sram": len(memory),
                "numeric_boundary_after_if_daisy_chained": running,
            }
        )
    return {
        "format": "ttl32.four-layer-partition/1",
        "source_sha256": source_digest,
        "layout_sha256": digest,
        "interboard_sha256": hashlib.sha256((dest / "interboard.csv").read_bytes()).hexdigest(),
        "scope": "Placement and terminal capacity only. No copper, loom or production clearance.",
        "chip_limit": limit,
        "signal_limit": signals,
        "board_count": len(cards),
        "device_count": len(owner),
        "logic_chips": len(chips),
        "source_headers": len(board["connectors"]),
        "passives": len(board["passives"]),
        "led_rows": sum(b["led_rows"] for b in cards),
        "local_tristate_and_xo_nets": len(degrees),
        "memory_cards": sum(bool(b["sram"]) for b in cards),
        "signal_nets": len(cross) - len(layout.RAILS),
        "signal_terminals": sum(b["signals"] for b in cards),
        "minimum_sockets": sum(b["minimum_sockets"] for b in cards),
        "peak_signals": max(b["signals"] for b in cards),
        "peak_clock_or_reset": max(b["clock_or_reset"] for b in cards),
        "cards": cards,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=layout.DEFAULT)
    parser.add_argument("--dest", type=Path, default=layout.BASE / "results/idc4")
    parser.add_argument("--limit", type=int, default=26)
    parser.add_argument("--signals", type=int, default=144)
    parser.add_argument("--pitch", type=float, default=32)
    parser.add_argument(
        "--audit-only", action="store_true", help="Read existing inputs without replacing them"
    )
    args = parser.parse_args()
    if not 10 <= args.limit <= 32 or not 1 <= args.signals <= 144 or args.pitch <= 0:
        parser.error("Expected 10–32 ICs, 1–144 signals, and a positive pitch")
    raw = args.source.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    board = json.loads(raw)
    if not args.audit_only:
        if args.dest.exists() and any(args.dest.iterdir()):
            parser.error("Choose a new directory or use --audit-only")
        cards = divide(board, args.limit, args.signals)
        plan = prepare(board, cards, args.pitch)
        _, cross = layout.inspect(board, plan)
        totals = Counter(b for n in cross if n not in layout.RAILS for b in cross[n])
        if max(totals.values()) > args.signals:
            parser.error("Reduced terminal budget is infeasible for an indivisible group")
        layout.publish(board, digest, args.dest, plan=plan)
    report = audit(board, digest, args.dest, args.limit, args.signals)
    target = args.dest / "partition-audit.json"
    if target.exists():
        if json.loads(target.read_bytes()) != report:
            raise ValueError("Existing partition audit differs")
    else:
        with target.open("x") as f:
            json.dump(report, f, indent=2)
            f.write("\n")
    print(
        report["board_count"],
        "cards,",
        report["signal_terminals"],
        "signal terminals,",
        report["minimum_sockets"],
        "minimum sockets,",
        report["peak_signals"],
        "peak signals",
    )


if __name__ == "__main__":
    main()
