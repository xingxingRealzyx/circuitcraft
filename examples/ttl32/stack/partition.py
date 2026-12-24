#!/usr/bin/env python3
"""Mechanical placement study for the TTL32 LED board. All dimensions in mm."""

from collections import Counter, defaultdict
import csv
import hashlib
import json
import math
import re
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
DEFAULT = BASE / "results/led-quick12/board.json"
DEST = BASE / "results/stack"
SIZE = {
    "D0014A": (7.1, 8.8),
    "D0016A": (7.1, 10.0),
    "DW0020A": (11.5, 12.9),
    "PW0020A": (7.5, 6.7),
    "0603": (2.3, 1.0),
    "0402": (1.5, 0.65),
    "HDR-TH_6P-P2.54-V-F": (15.6, 2.8),
    "TSOP-32_8x14mm": (15.8, 8.5),
    "sTSOP-32_8x13.4mm": (15.2, 8.5),
    "SMD3225-4P": (4.2, 3.5),
    "LED0603": (2.6, 1.2),
}
GAP = 0.5
MOUNTS = [(4, 4), (4, 96), (96, 4), (96, 96)]
RESERVED = [(0, 8, 8, 92), (92, 8, 100, 92)]
SIDES = ("top", "bottom")
ORDER = "vga_port i2c spi gpio led_spur ps2 expansion clock phase_distribution sequencer controller decode control_regs pc_input next_pc alu result address_adder writeback bus regfile dual_regfile muldiv atomic exceptions memory loader boot_flash sram distribution logic_distribution led_panel".split()
LEAD = ["DB", "ADDR", "CTRL", "IR", "A", "D", "RB", "B", "RB2", "PC"]
ROWS = LEAD + ["x" + str(i) for i in range(32)]
RAILS = {"GND", "VCC"}


def dims(part, angle=0):
    w, h = SIZE[part["footprint"]]
    if part["model"] == "74HCT245":
        w = 11.9
    return (h, w) if angle % 180 else (w, h)


def module(part):
    w, h = dims(part)
    return (w + 1.5, h) if "TSOP" in part["footprint"] else (w, h + 1.5)


def unique_nets(part):
    return {n for n in part["pins"].values() if n not in RAILS and not n.startswith("NC_")}


class Card:
    def __init__(self, n, caps):
        self.number = n
        self.parts = []
        self.rows = []
        self.nets = Counter()
        self.count = Counter()
        self.caps = caps
        self.free = {s: [(8.25, 0.75, 91.75, 99.25)] for s in SIDES}

    def item(self, part, x, y, side="top", angle=0):
        w, h = dims(part, angle)
        self.parts.append(
            dict(
                ref=part["ref"],
                model=part["model"],
                section=part["section"],
                x=round(x, 4),
                y=round(y, 4),
                w=w,
                h=h,
                rotation=angle,
                side=side,
            )
        )
        self.nets.update(unique_nets(part))
        if part["ref"] in self.caps:
            self.count.update([part["section"]])

    def block(self, side, a, b, c, d):
        rects = []
        for left, s, r, t in self.free[side]:
            if a >= r or c <= left or b >= t or d <= s:
                rects.append((left, s, r, t))
                continue
            if a > left:
                rects.append((left, s, a, t))
            if b > s:
                rects.append((left, s, r, b))
            if c < r:
                rects.append((c, s, r, t))
            if d < t:
                rects.append((left, d, r, t))
        spaces = []
        for rect in sorted(set(rects), key=lambda v: (v[0], v[1], -v[2], -v[3])):
            left, s, r, t = rect
            if (
                r - left >= 1.1
                and t - s >= 1.1
                and not any(x <= left and y <= s and u >= r and v >= t for x, y, u, v in spaces)
            ):
                spaces.append(rect)
        self.free[side] = spaces

    def chip(self, part, x, y, side, angle=0):
        w, h = dims(part)
        cap = self.caps[part["ref"]]
        mw, mh = module(part)
        if "TSOP" in part["footprint"]:
            offsets = [(part, 0.75, 0, 0), (cap, 0.5 - mw / 2, 0, 90)]
        else:
            sign = -1 if part["model"] == "OSC" else 1
            offsets = [
                (part, 0, -0.75, 0),
                (cap, sign * (w - 2.3) / 2, mh / 2 - 0.5, 180 if sign < 0 else 0),
            ]
        for p, u, v, rot in offsets:
            if side == "bottom":
                u, rot = -u, -rot
            for _ in range(angle // 90):
                u, v = -v, u
            self.item(p, x + u, y + v, side, (rot + angle) % 360)
        if angle % 180:
            mw, mh = mh, mw
        self.block(
            side, x - (mw + GAP) / 2, y - (mh + GAP) / 2, x + (mw + GAP) / 2, y + (mh + GAP) / 2
        )

    def find(self, size):
        best = None
        for side in SIDES:
            for left, b, r, t in self.free[side]:
                for angle, (w, h) in enumerate((size, size[::-1])):
                    dw, dh = r - left - w - GAP, t - b - h - GAP
                    if min(dw, dh) < -1e-6:
                        continue
                    cost = (min(dw, dh), max(dw, dh), 0 if side == "top" else 1, b, left, angle)
                    cand = cost, (left + (w + GAP) / 2, b + (h + GAP) / 2, side, angle * 90)
                    if best is None or cand < best:
                        best = cand
        return best

    def row(self, row, edge, leds):
        north = edge == "north"
        sign = -1 if north else 1
        y = 98.05 if north else 1.95
        self.rows.append(dict(name=row["name"], edge=edge, y=y, bits=[]))
        self.block("top", 8, 94.4 if north else 0, 92, 100 if north else 5.6)
        for bit, net in enumerate(row["nets"]):
            driver, res, led = leds[net]
            x = 50 + sign * (15.5 - bit) * 2.54
            self.item(led, x, y, angle=270 if north else 90)
            self.item(res, x, y + sign * 2.55, angle=270 if north else 90)
            self.rows[-1]["bits"].append(led["ref"])
            if bit % 8 == 0:
                cx = 50 + sign * (12 - bit) * 2.54
                self.chip(
                    driver, cx, y + sign * (4 + module(driver)[1] / 2), "top", 180 if north else 0
                )

    def data(self):
        return dict(
            id=f"B{self.number:02d}",
            name=" + ".join(k for k, _ in self.count.most_common(2)),
            led_rows=self.rows,
            parts=self.parts,
        )


def reserve(card, part):
    fit = card.find(module(part))
    if fit is None:
        return False
    card.chip(part, *fit[1])
    return True


def prioritize(cards, chips):
    """Protect the four SRAM data groups, paired RF banks and clock source."""
    main = []
    support = []
    fixed = defaultdict(list)
    for p in chips:
        section = p["section"]
        bus = next(
            (
                m
                for n in sorted(unique_nets(p))
                if (m := re.match(r"RF[AB]_(\d+)_|SRAM_(\d+)_DQ_", n))
            ),
            None,
        )
        if bus and bus[1]:
            fixed[5 + int(bus[1]) // 2].append(p)
        elif bus and bus[2]:
            fixed[21 + int(bus[2])].append(p)
        elif section == "controller":
            fixed[3].append(p)
        elif section == "result":
            fixed[4].append(p)
        elif section in ("clock", "phase_distribution"):
            fixed[2].append(p)
        elif section == "boot_flash":
            fixed[20].append(p)
        elif section in ("logic_distribution", "distribution", "led_panel", "sram"):
            support.append(p)
        else:
            main.append(p)
    for target, group in fixed.items():
        for p in sorted(group, key=lambda v: -math.prod(module(v))):
            if not reserve(cards[target], p):
                raise ValueError(f"No position for {p['ref']} on B{target + 1:02d}")
    # Position the fanout trees near their consumers, never by reference alone.
    location = {p["ref"]: c.number for c in cards for p in c.parts}
    area = [sum(p["w"] * p["h"] for p in c.parts) for c in cards]
    costs = [max(0, 11000 - a) for a in area]
    cursor = 0
    acc = 0
    total = sum(math.prod(module(p)) for p in main)
    for p in main:
        acc += math.prod(module(p)) * sum(costs) / total
        while cursor + 1 < len(costs) and acc > costs[cursor]:
            acc -= costs[cursor]
            cursor += 1
        location[p["ref"]] = cursor + 1
    refs = defaultdict(list)
    for p in chips:
        for n in unique_nets(p):
            refs[n].append(p["ref"])
    for c in cards:
        for n in c.nets:
            refs[n].append("@" + str(c.number))
        location["@" + str(c.number)] = c.number
    for _ in range(4):
        for p in support:
            votes = Counter()
            for net in sorted(unique_nets(p)):
                others = {location[ref] for ref in refs[net] if ref != p["ref"] and ref in location}
                for b in sorted(others):
                    votes[b] += 1 / len(others)
            if votes:
                location[p["ref"]] = max(
                    votes,
                    key=lambda i: votes[i] - 0.03 * sum(abs(i - j) * v for j, v in votes.items()),
                )
    for p in sorted(support, key=lambda p: -math.prod(module(p))):
        target = location.get(p["ref"], len(cards))
        for c in sorted(
            cards, key=lambda c: (abs(c.number - target), -sum(c.nets[n] for n in unique_nets(p)))
        ):
            if reserve(c, p):
                break
        else:
            raise ValueError("no buffer position")
    return main


def layout(board):
    caps = {p["near"]: p for p in board["passives"] if p["section"] == "bypass"}
    cards = [Card(i + 1, caps) for i in range(25)]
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
    for i, name in enumerate(LEAD):
        cards[i if i < 9 else 4].row(rows[name], "south" if i < 9 else "north", leds)
    for i in range(32):
        cards[9 + i // 2].row(rows["x" + str(i)], "north" if i % 2 else "south", leds)
    for i, j in enumerate(board["connectors"]):
        cards[0].item(j, 17.6 + (i % 5) * 16.2, 96.5 - 5 * (i // 5))
    for side in SIDES:
        cards[0].block(side, 8, 79, 92, 100)
    used = {p["ref"] for c in cards for p in c.parts}
    chips = sorted(
        [p for p in board["chips"] if p["ref"] not in used], key=lambda p: ORDER.index(p["section"])
    )
    chips = prioritize(cards, chips)
    cursor = 0
    while chips:
        if cursor == len(cards):
            cards.append(Card(cursor + 1, caps))
        c = cards[cursor]
        options = {}
        for j, p in enumerate(chips[:64]):
            size = module(p)
            if size not in options:
                options[size] = c.find(size)
            if options[size]:
                c.chip(p, *options[size][1])
                chips.pop(j)
                break
        else:
            cursor += 1
    for p in board["passives"]:
        if p["section"] != "weak_low":
            continue
        net = p["pins"]["1"]
        choices = sorted(cards, key=lambda c: -c.nets[net])
        for c in choices:
            fit = c.find(dims(p))
            if fit:
                c.item(p, *fit[1])
                x, y, side, a = fit[1]
                w, h = dims(p, a)
                c.block(
                    side, x - (w + GAP) / 2, y - (h + GAP) / 2, x + (w + GAP) / 2, y + (h + GAP) / 2
                )
                break
        else:
            raise ValueError("no resistor position")
    return dict(
        width_mm=100,
        height_mm=100,
        thickness_mm=1.6,
        pitch_mm=16,
        layers=["signal", "GND", "VCC", "signal"],
        holes_mm=MOUNTS,
        drill_mm=3.2,
        hole_keepout_radius_mm=3.5,
        interconnect_keepouts_mm=RESERVED,
        boards=[c.data() for c in cards],
    )


def rect(part):
    x, y = part["x"], part["y"]
    w, h = part["w"] / 2, part["h"] / 2
    return (x - w, y - h, x + w, y + h)


def separation(a, b):
    return max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3])


def check(ok, detail):
    if not ok:
        raise ValueError(detail)


def inspect(board, plan):
    """Verify the serialized board positions independently of the packing algorithm."""
    original = {p["ref"]: p for key in ("chips", "passives", "connectors") for p in board[key]}
    placements = {}
    nets = defaultdict(lambda: defaultdict(list))
    cards = []
    rows = {}
    side_clearance = math.inf
    edge_clearance = math.inf
    for card in plan["boards"]:
        bid = card["id"]
        check(bid == f"B{len(cards) + 1:02d}", "incorrect stack sequence")
        previous = {side: [] for side in SIDES}
        projected = Counter()
        for p in card["parts"]:
            ref = p["ref"]
            check(ref in original and ref not in placements, f"unknown or duplicate part {ref}")
            item = original[ref]
            check(
                p["model"] == item["model"] and p["section"] == item["section"],
                f"{ref}: identity mismatch",
            )
            check(
                p["rotation"] in (0, 90, 180, 270)
                and p["side"] in SIDES
                and (p["w"], p["h"]) == dims(item, p["rotation"]),
                f"{ref}: incorrect envelope",
            )
            placements[ref] = bid, p
            for pin, net in item["pins"].items():
                nets[net][bid].append(ref + "." + pin)
            bounds = rect(p)
            left, b, r, t = bounds
            edge = min(left, b, 100 - r, 100 - t)
            check(edge >= 0.5 - 1e-6, f"{ref}: board edge")
            edge_clearance = min(edge_clearance, edge)
            for x, y in MOUNTS:
                check(
                    math.hypot(max(left - x, 0, x - r), max(b - y, 0, y - t)) >= 3.5,
                    f"{ref}: standoff collision",
                )
            for forbidden in plan["interconnect_keepouts_mm"]:
                check(separation(bounds, forbidden) >= GAP - 1e-6, f"{ref}: interconnect keepout")
            # The through-hole headers occupy both faces and must be accessible above B01.
            header = p["model"] == "1x6"
            if header:
                check(bid == "B01" and p["side"] == "top", f"{ref}: inaccessible header")
            for side in SIDES if header else (p["side"],):
                for name, other in previous[side]:
                    gap = separation(bounds, other)
                    if gap < GAP - 1e-6:
                        raise ValueError(f"{bid} {ref} too close to {name} ({gap:.3f} mm)")
                    side_clearance = min(gap, side_clearance)
                previous[side].append((ref, bounds))
                projected[side] += p["w"] * p["h"]
        for row in card["led_rows"]:
            check(row["name"] not in rows, f"duplicate row {row['name']}")
            rows[row["name"]] = (bid, row)
        cards.append(
            dict(
                id=bid,
                name=card["name"],
                parts=len(card["parts"]),
                projected_area_pct={s: round(projected[s] / 100, 2) for s in SIDES},
            )
        )
    check(placements.keys() == original.keys(), "missing parts")
    check(set(rows) == set(ROWS), "missing LED rows")
    for p in board["passives"]:
        bid, part = placements[p["ref"]]
        if p["section"] == "bypass":
            neighbor, ic = placements[p["near"]]
            check(
                neighbor == bid
                and ic["side"] == part["side"]
                and abs(separation(rect(part), rect(ic)) - GAP) < 1e-6,
                f"bypass {p['ref']}",
            )
        elif p["section"] == "weak_low":
            check(
                any(name.startswith("U") for name in nets[p["pins"]["1"]][bid]),
                f"remote pull-down {p['ref']}",
            )
    for row in board["leds"]["rows"]:
        bid, line = rows[row["name"]]
        sign = 1 if line["edge"] == "south" else -1
        check(len(line["bits"]) == len(row["nets"]) == 32, "incorrect LED width")
        for i, net in enumerate(row["nets"]):
            led = line["bits"][i]
            anode = original[led]["pins"]["A"]
            check(
                set(nets[net]) == set(nets[anode]) == {bid},
                f"{led}: driver or resistor on wrong card",
            )
            driver = [s.split(".")[0] for s in nets[net][bid] if s.startswith("U")]
            series = [s.split(".")[0] for s in nets[net][bid] if s.startswith("RL")]
            check(
                len(driver) == len(series) == 1 and series[0] + ".2" in nets[anode][bid],
                f"{led}: wrong driver path",
            )
            d = placements[driver[0]][1]
            r = placements[series[0]][1]
            a = placements[led][1]
            check(
                d["side"] == r["side"] == a["side"] == "top"
                and r["rotation"] == a["rotation"] == (90 if sign == 1 else 270)
                and r["x"] == a["x"]
                and abs(a["x"] - (50 + sign * (15.5 - i) * 2.54)) < 1e-6
                and a["y"] == line["y"]
                and abs(r["y"] - a["y"] - sign * 2.55) < 1e-6
                and abs(d["x"] - a["x"]) < 9
                and abs(d["y"] - a["y"]) < 13,
                f"{led}: incorrect visible position",
            )
    ids = {c["id"] for c in cards}
    for n in RAILS:
        check(set(nets[n]) == ids, f"{n} does not reach all cards")
    cross = {n: dict(sorted(points.items())) for n, points in nets.items() if len(points) > 1}
    for n in cross:
        check(
            not re.match(r"RF[AB]_\d+_|SRAM_\d+_DQ_|FLASH_DQ|XO_OUT$", n), f"local bus split: {n}"
        )
    for card in cards:
        card["off_card_signals"] = sum(
            n not in RAILS and card["id"] in points for n, points in cross.items()
        )
    traversals = [
        dict(
            pair=[a["id"], b["id"]],
            signals=sum(
                n not in RAILS and min(points) <= a["id"] < max(points)
                for n, points in cross.items()
            ),
        )
        for a, b in zip(cards, cards[1:])
    ]
    return dict(
        format="ttl32.stack.check/1",
        geometry_passed=True,
        ready_to_fabricate=False,
        routed=False,
        interconnect_assigned=False,
        boards=cards,
        part_count=len(placements),
        net_count=len(nets),
        interboard_nets=len(cross),
        connections_by_boundary_if_daisy_chained=traversals,
        led_rows=len(rows),
        edge_clearance_mm=round(edge_clearance, 3),
        min_component_clearance_mm=round(side_clearance, 3),
        pitch_mm=plan["pitch_mm"],
        interboard_face_gap_mm=round(plan["pitch_mm"] - plan["thickness_mm"], 2),
        substrate_stack_height_mm=round(
            plan["pitch_mm"] * (len(cards) - 1) + plan["thickness_mm"], 1
        ),
        limits=[
            "XY checks cover conservative rectangular component envelopes, not solder joints or routed copper.",
            "Unassigned interconnect strips have no pinout, power capacity, clearance or signal integrity approval.",
            "No stack connector or backplane is present. Parallel buses and clock propagation need re-analysis.",
        ],
    ), cross


def publish(board, source_digest, dest, plan=None):
    if plan is None:
        plan = layout(board)
    plan.update(format="ttl32.stack/1", source_sha256=source_digest)
    summary, cross = inspect(board, plan)
    dest.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(plan, separators=(",", ":")) + "\n").encode()
    summary["layout_sha256"] = hashlib.sha256(raw).hexdigest()
    (dest / "layout.json").write_bytes(raw)
    (dest / "assembly-check.json").write_text(json.dumps(summary, indent=2) + "\n")
    with (dest / "interboard.csv").open("w", newline="") as outf:
        out = csv.writer(outf, lineterminator="\n")
        out.writerow(["net", "kind", "boards", "endpoints"])
        for n, points in sorted(cross.items()):
            out.writerow(
                [
                    n,
                    "power" if n in RAILS else "signal",
                    " ".join(points),
                    " ".join(b + ":" + p for b, refs in points.items() for p in refs),
                ]
            )
    return summary


if __name__ == "__main__":
    raw = DEFAULT.read_bytes()
    result = publish(json.loads(raw), hashlib.sha256(raw).hexdigest(), DEST)
    print(
        len(result["boards"]),
        "boards,",
        result["part_count"],
        "parts,",
        result["interboard_nets"],
        "interboard nets",
    )
