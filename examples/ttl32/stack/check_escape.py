#!/usr/bin/env python3
"""Check native TTL32 pin escapes and physical trace endpoints, one card at a time.

No router, netlist or DRC results are read. Use --require-fill for poured cards.
Only inner copper can satisfy the four annular probes per rail hole. Enable
--check-components to additionally test inner strip connectivity across seams.
External ground pours are excluded from both tests. Native DRC is still required.
"""

import argparse
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

if __package__:
    from .pour import sha, zone_hits
else:
    from pour import sha, zone_hits

NM = 1_000_000
RAILS = {"GND": "ground", "VCC": "power"}
CARD = re.compile(r"B[0-9]{2,}")


def layer(name):
    return {"Top Layer": "F.Cu", "Bottom Layer": "B.Cu"}.get(name, name)


def members(source):
    """Decode only one board object (e.g. one filled strip) at a time."""
    decoder = json.JSONDecoder()
    text, pos = "", 0

    def more():
        nonlocal text, pos
        rest = text[pos:]
        chunk = source.read(max(524288, len(rest)))
        if not chunk:
            raise ValueError("Incomplete board JSON")
        text, pos = rest + chunk, 0

    def peek():
        nonlocal pos
        while True:
            if pos == len(text):
                more()
            if not text[pos].isspace():
                return text[pos]
            pos += 1

    def token(ch):
        nonlocal pos
        if peek() != ch:
            raise ValueError(f"Expected {ch} in board JSON")
        pos += 1

    def read():
        nonlocal pos
        peek()
        while True:
            try:
                data, end = decoder.raw_decode(text, pos)
            except json.JSONDecodeError:
                more()
                continue
            if end == len(text) and isinstance(data, (int, float)):
                more()
                continue
            pos = end
            return data

    token("{")
    while peek() != "}":
        key = read()
        token(":")
        if key == "data":
            token("{")
            while peek() != "}":
                name = read()
                token(":")
                if name == "objects":
                    token("[")
                    while peek() != "]":
                        yield read()
                        if peek() != "]":
                            token(",")
                    token("]")
                elif name == "models":
                    # Saved 3D libraries can dwarf the board's copper. Discard
                    # one model at a time rather than decoding the whole map.
                    token("{")
                    while peek() != "}":
                        read()
                        token(":")
                        read()
                        if peek() != "}":
                            token(",")
                    token("}")
                elif name == "rules":
                    yield {"type": "rules", "rules": read()}
                elif name == "layers":
                    yield {"type": "stack", "layers": read()}
                else:
                    read()
                if peek() != "}":
                    token(",")
            token("}")
        else:
            read()
        if peek() != "}":
            token(",")
    token("}")


def pad_shape(p):
    if p.get("rotation", 0) % 90:
        raise ValueError(f"Non-orthogonal TTL32 pad {p['name']}")
    w, h = p["w"], p["h"]
    if p.get("rotation", 0) % 180:
        w, h = h, w
    shape = p["shape"]
    if shape in ("oval", "circle"):
        radius = min(w, h) / 2
    elif shape == "roundrect":
        radius = min(w, h) * p.get("roundrect_rratio", 250_000) / NM
    elif shape == "rect":
        radius = 0
    else:
        raise ValueError(f"Unsupported pad shape {shape}")
    return w / 2 - radius, h / 2 - radius, radius


def pad_gap(p, x, y):
    a, b, r = pad_shape(p)
    return math.hypot(max(0, abs(x - p["x"]) - a), max(0, abs(y - p["y"]) - b)) - r


def segment_distance(t, x, y):
    dx = t["x2"] - t["x"]
    dy = t["y2"] - t["y"]
    px = x - t["x"]
    py = y - t["y"]
    dot = px * dx + py * dy
    length2 = dx * dx + dy * dy
    if dot <= 0:
        return math.hypot(px, py)
    if dot >= length2:
        return math.hypot(px - dx, py - dy)
    return abs(px * dy - py * dx) / math.sqrt(length2)


def check(parts, stack, planes, require_fill=False, clearance=150_000):
    names = [z["name"] for z in stack]
    if len(names) < 4 or len(set(names)) != len(names) or (names[0], names[-1]) != ("F.Cu", "B.Cu"):
        raise ValueError("Invalid layer stack")
    plane_layers = {}
    for net, role in RAILS.items():
        (plane_layers[net],) = [z["name"] for z in stack[1:-1] if z["role"] == role]
    issues = Counter()
    examples = []
    counts = Counter()
    groups = list(range(len(parts)))

    def root(i):
        while groups[i] != i:
            groups[i] = groups[groups[i]]
            i = groups[i]
        return i

    def join(i, j):
        a, b = root(i), root(j)
        if a != b:
            groups[b] = a

    def bad(kind, o=None, **detail):
        issues[kind] += 1
        if len(examples) < 20:
            if o:
                detail.update(id=o["id"], net=o.get("net"), name=o.get("name"))
            examples.append(dict(kind=kind, **detail))

    by_net = defaultdict(list)
    pads = defaultdict(list)
    vias = {}
    through = set()
    touches = defaultdict(set)
    ends = {}
    terminals = set()
    tracks = defaultdict(list)
    seen_segments = set()
    # A larger bucket than any pad plus the clearance makes the eight
    # neighbouring buckets sufficient even at a board corner.
    pad_size = max(max(o["w"], o["h"]) for o in parts if o["type"] == "pad") + clearance
    for i, o in enumerate(parts):
        kind, net = o["type"], o.get("net")
        counts[kind] += 1
        x, y = o["x"], o["y"]
        z = layer(o["layer"])
        if z not in names:
            bad("unknown_layer", o, layer=z)
        if kind == "pad":
            pad_shape(o)
            pads[x // pad_size, y // pad_size].append(i)
            if not net or o.get("mount") == "np_thru_hole":
                continue
            if o.get("drill") and o.get("plated", True):
                through.add(i)
                counts["plated_pads"] += 1
        elif not net:
            bad("unnamed_copper", o)
            continue
        elif kind == "via":
            ends_at = [layer(v) for v in o.get("layers", [])]
            if (
                o.get("via_type") != "through"
                or ends_at not in (["F.Cu", "B.Cu"], ["B.Cu", "F.Cu"])
                or z != ends_at[0]
                or layer(o.get("end_layer") or ends_at[-1]) != ends_at[-1]
            ):
                bad("via_span", o, layers=ends_at)
            if not 0 < o["drill"] < o["diameter"] <= pad_size:
                bad("via_dimensions", o)
            if (x, y) in vias:
                bad("duplicate_via", o)
            vias[x, y] = i
            through.add(i)
        else:
            if (x, y) == (o["x2"], o["y2"]) or o["width"] <= 0:
                bad("empty_trace", o)
            a, b = (x, y), (o["x2"], o["y2"])
            segment = net, z, min(a, b), max(a, b)
            if segment in seen_segments:
                bad("duplicate_trace", o)
            seen_segments.add(segment)
            tracks[net, z].append(i)
            for u, v in ((x, y), (o["x2"], o["y2"])):
                key = net, z, u, v
                if key in ends:
                    join(i, ends[key])
                    terminals.add(key)
                else:
                    ends[key] = i
        by_net[net].append(i)

    def nearby(x, y):
        a, b = x // pad_size, y // pad_size
        for u in range(a - 1, a + 2):
            for v in range(b - 1, b + 2):
                yield from pads.get((u, v), ())

    min_gap = min_foreign = math.inf
    for (x, y), i in vias.items():
        v = parts[i]
        for j in nearby(x, y):
            gap = pad_gap(parts[j], x, y) - v["diameter"] / 2
            min_gap = min(min_gap, gap)
            if parts[j].get("net") != v["net"]:
                min_foreign = min(min_foreign, gap)
                if 0 < gap < clearance:
                    bad("via_pad_clearance", v, pad=parts[j]["name"], gap_nm=gap)
            if gap <= 0:
                bad("via_on_pad", v, pad=parts[j]["name"], gap_nm=gap)

    counts["trace_ends"] = counts["track"] * 2
    surface = {names[0], names[-1]}
    have_plated_pads = bool(counts["plated_pads"])
    # The TTL32 router terminates vias on their centres. Exact endpoint
    # junctions must also attach to any pad there. Plated connector pins
    # accept inner-layer landings even with "Top Layer" in the pad record.
    for key, i in ends.items():
        net, z, x, y = key
        j = vias.get((x, y))
        if j is not None and parts[j]["net"] == net:
            join(i, j)
            touches[j].add(z)
            continue
        linked = key in terminals
        if linked and z not in surface and not have_plated_pads:
            continue
        for j in nearby(x, y):
            p = parts[j]
            if p.get("net") != net or (j not in through and layer(p["layer"]) != z):
                continue
            if pad_gap(p, x, y) <= 0:
                touches[j].add(z)
                join(i, j)
                linked = True
        if linked:
            continue
        # A junction need not split the receiving segment. Check the actual
        # centre of the terminal against the other segment's copper width.
        for j in tracks[net, z]:
            if i != j and segment_distance(parts[j], x, y) <= parts[j]["width"] / 2:
                join(i, j)
                linked = True
        if not linked:
            bad("free_trace_end", parts[i], layer=z, x=x, y=y)

    for i in vias.values():
        v = parts[i]
        if len(touches[i]) < (1 if v["net"] in RAILS else 2):
            bad("unused_via_span", v, layers=sorted(touches[i]))
    for net, ids in by_net.items():
        components = defaultdict(set)
        for i in ids:
            components[root(i)].add(parts[i]["type"])
        if net in RAILS:
            # Every pre-fill island must independently reach plated copper.
            anchors = {root(i) for i in ids if i in through}
            for k, modes in components.items():
                if k not in anchors or "pad" not in modes:
                    bad("unanchored_rail", parts[k])
            contacts = planes.get((net, plane_layers[net]))
            for i in ids:
                if i not in through:
                    continue
                if contacts is None and not require_fill and not planes:
                    counts["pending_plane"] += 1
                    counts["pending_" + parts[i]["type"]] += 1
                elif contacts and contacts.get(parts[i]["id"]) == 4:
                    counts["plane_contact"] += 1
                    counts["contacted_" + parts[i]["type"]] += 1
                else:
                    bad("missing_plane_contact", parts[i])
        else:
            if sum(parts[i]["type"] == "pad" for i in ids) > 1:
                counts["signal_nets"] += 1
            else:
                counts["single_pad_nets"] += 1
            if len(components) > 1 or "pad" not in next(iter(components.values())):
                bad("split_signal", parts[ids[0]], components=len(components))
    if not vias or not ends or not by_net:
        bad("empty_copper")
    if planes or require_fill:
        for net, z in plane_layers.items():
            if (net, z) not in planes:
                bad("missing_plane", net=net, layer=z)
    return {
        "layer_count": len(names),
        "counts": dict(counts),
        "min_foreign_pad_to_via_nm": round(min_foreign, 1) if math.isfinite(min_foreign) else None,
        "min_pad_to_via_copper_nm": round(min_gap, 1) if math.isfinite(min_gap) else None,
        "issues": dict(issues),
        "examples": examples,
    }


def strip_components(zone):
    """Count triangle components within one saved plane strip.

    Native strip triangulation is conforming. Match full edges inside each
    strip; the two triangulations on either side of a cut are independent.
    """
    triangles = zone["filled_polygons"]
    groups = list(range(len(triangles)))

    def root(i):
        while groups[i] != i:
            groups[i] = groups[groups[i]]
            i = groups[i]
        return i

    edges = {}
    for i, tri in enumerate(triangles):
        if len(tri) != 3:
            raise ValueError("Expected native copper triangles")
        a, b, c = map(tuple, tri)
        if (b[0] - a[0]) * (c[1] - a[1]) == (c[0] - a[0]) * (b[1] - a[1]):
            raise ValueError("Degenerate plane triangle")
        for u, v in ((a, b), (b, c), (c, a)):
            edge = (u, v) if u < v else (v, u)
            other = edges.pop(edge, None)
            if other is None:
                edges[edge] = i
            else:
                groups[root(i)] = root(other)
    roots = {root(i) for i in range(len(groups))}
    indexes = {r: i for i, r in enumerate(sorted(roots))}
    lo, hi = sorted({x for x, y in zone["points"]})
    boundaries = {lo: [], hi: []}
    for ((x, y), (u, v)), i in edges.items():
        if x == u and x in boundaries and y < v:
            boundaries[x].append((y, v, indexes[root(i)]))
    return lo, hi, len(roots), boundaries


def plane_components(strips):
    """Bridge strip components across positive-length copper seams only."""
    groups = []

    def root(i):
        while groups[i] != i:
            groups[i] = groups[groups[i]]
            i = groups[i]
        return i

    end = None
    previous = []
    for lo, hi, n, boundaries in sorted(strips, key=lambda row: row[0]):
        if n == 0:
            return 0
        if end is not None and end != lo:
            raise ValueError("Inner plane strip boundaries disagree")
        offset = len(groups)
        groups.extend(range(offset, offset + n))
        for a, b, first in previous:
            for c, d, second in boundaries[lo]:
                if max(a, c) < min(b, d):
                    groups[root(first)] = root(offset + second)
        previous = [(a, b, offset + i) for a, b, i in boundaries[hi]]
        end = hi
    return len({root(i) for i in range(len(groups))})


def inspect(path, require_fill=False, *, check_components=False):
    """Inspect one document, retaining the original two-argument batch API."""
    return _inspect(path, require_fill or check_components, check_components=check_components)


def _inspect(path, require_fill, check_components):
    parts, stack, planes, rules = [], [], {}, {}
    strips = defaultdict(list)
    outer = Counter()
    with path.open(encoding="utf-8") as source:
        for o in members(source):
            kind = o["type"]
            if kind == "stack":
                stack = o["layers"]
            elif kind == "rules":
                rules = o["rules"]
            elif kind in ("track", "via", "pad"):
                if planes or outer:
                    raise ValueError("TTL32 expects all traces, pads and vias before planes")
                parts.append(o)
            elif kind == "zone":
                key = o["net"], layer(o["layer"])
                if not o["filled"]:
                    raise ValueError("Unfilled copper region")
                if key[1] in ("F.Cu", "B.Cu"):
                    if key[0] != "GND":
                        raise ValueError("Unexpected outer copper net")
                    outer[key[1]] += 1
                    continue
                roles = {z["name"]: z["role"] for z in stack}
                if key[0] not in RAILS or roles.get(key[1]) != RAILS[key[0]]:
                    raise ValueError("Wrong net or role on inner plane")
                if check_components:
                    strips[key].append(strip_components(o))
                probes = []
                for p in parts:
                    if p.get("net") != o["net"] or not p.get("drill") or not p.get("plated", True):
                        continue
                    span = p["diameter"] if p["type"] == "via" else min(p["w"], p["h"])
                    r = (span + p["drill"]) // 4
                    for k, (dx, dy) in enumerate(((r, 0), (-r, 0), (0, r), (0, -r))):
                        probes.append((p["x"] + dx, p["y"] + dy, (p["id"], k)))
                planes.setdefault(key, set()).update(zone_hits(o["filled_polygons"], probes))
    hits = {key: Counter(i for i, _ in samples) for key, samples in planes.items()}
    result = check(parts, stack, hits, require_fill or bool(outer), rules["clearance"])
    if check_components:
        result["outer_ground_zones"] = dict(outer)
        result["inner_plane_components"] = {}
    for (net, z), sections in strips.items():
        n = plane_components(sections)
        result["inner_plane_components"][z] = n
        if n != 1:
            result["issues"]["split_inner_plane"] = result["issues"].get("split_inner_plane", 0) + 1
            result["examples"].append(
                {"kind": "split_inner_plane", "net": net, "layer": z, "components": n}
            )
    result["pcb_sha256"] = sha(path)
    return result


def discover(src, requested):
    """Accept a card directory or a directory of numbered cards."""
    if CARD.fullmatch(src.name) and (src / (src.name + ".PcbDoc")).is_file():
        found = {src.name}
        src = src.parent
    else:
        found = {
            p.name
            for p in src.iterdir()
            if CARD.fullmatch(p.name) and (p / (p.name + ".PcbDoc")).is_file()
        }
    if not found:
        raise ValueError("No native card documents")
    if len(set(requested)) != len(requested) or not set(requested) <= found:
        raise ValueError("Specify unique card IDs present under --src")
    if len({int(name[1:]) for name in found}) != len(found):
        raise ValueError("Ambiguous numeric board names")
    return src, requested or sorted(found, key=lambda name: int(name[1:]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--src", type=Path, default=Path(__file__).resolve().parents[1] / "results/idc/breakout"
    )
    parser.add_argument(
        "--require-fill", action="store_true", help="Require four annular copper hits per rail hole"
    )
    parser.add_argument(
        "--check-components",
        action="store_true",
        help="Require filled, connected inner rails. Validate triangle adjacency and strip seams.",
    )
    parser.add_argument("--out", type=Path)
    parser.add_argument("boards", nargs="*")
    args = parser.parse_args()
    try:
        parent, boards = discover(args.src, args.boards)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    if args.out and (args.out.suffix != ".json" or args.out.exists()):
        parser.error("Choose a new .json report path")
    report = {}
    counts, issues = Counter(), Counter()
    for bid in boards:
        result = _inspect(
            parent / bid / (bid + ".PcbDoc"),
            args.require_fill or args.check_components,
            args.check_components,
        )
        report[bid] = result
        counts.update(result["counts"])
        issues.update(result["issues"])
        local = result["counts"]
        print(bid, local["track"], "tracks", local["via"], "vias", result["issues"], flush=True)
    if args.out:
        with args.out.open("x") as target:
            json.dump({"cards": report, "counts": counts, "issues": issues}, target, indent=2)
            target.write("\n")
    print(len(report), "boards", dict(counts), dict(issues))
    return int(bool(issues))


if __name__ == "__main__":
    sys.exit(main())
