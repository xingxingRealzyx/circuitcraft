"""TTL32 video port and separate, continuously scanning RGB111 daughterboard.

CPU writes a packed x/y/color word, then strobes +4 while scanout is
disabled. +8 controls RGB blanking and the SRAM bus direction. Sync
continues while writing. The independent clock never enters the CPU.
"""

import csv
import json
from collections import defaultdict
from functools import lru_cache

from check74 import Simulator, check, drive, fast_models, word
from hc_backplane import _ic
from hc_fast import install
from hc_fast_catalog import models
from hc_load import loads
from hc_net import Circuit
from hc_sta import RESERVE, TABLES, WIRE
from hc_storage import STORAGE
from pins74 import G, V, digest

PACKET = [f"VGA_P{i}" for i in range(16)]
PORT = [*PACKET, "VGA_WR", "VGA_EN"]


def build(c, db, wr, rd):
    """Elaborate just the CPU side. Readback is the staging latch, not VRAM."""
    old, c.section = c.section, "vga_port"
    latch = c.drive("VGA_PACKET_CLK", wr[0])
    for q, d in zip(PACKET, db[:16]):
        c.dff(q, d, latch)
    enabled = c.dff("VGA_EN", db[0], wr[2])
    # No pulse for out-of-range columns or rows in the padded 128x64 window.
    x, y = PACKET[:7], PACKET[7:13]
    invalid = c.or_(c.and_(x[6], c.or_(x[4], x[5])), c.and_(*y[2:]))
    c.drive("VGA_WR", c.and_(wr[1], c.not_(enabled), c.not_(invalid)))
    c.section = old
    return {0: PACKET + [G] * 16, 2: [enabled] + [G] * 31}, [], list(PORT)


# Eight dot periods per scanout tick. External 25.2 MHz / 8, 100 clocks/line.
SOURCE_HZ, DIVIDER, TOLERANCE_PPM = 25_200_000, 8, 50
SCAN_HZ = SOURCE_HZ // DIVIDER
H = (80, 2, 12, 6)
Y = (480, 10, 2, 33)
LINES = sum(Y)
TICKS = sum(H)
WIDTH, HEIGHT = H[0], Y[0] // 8
RGB = ["VGA_BLUE", "VGA_GREEN", "VGA_RED"]
SYNC = ["HSYNC_N", "VSYNC_N"]


def _scan_counter(c, clock):
    """Free-run through 100 columns x 525 lines, including blanking."""
    h, v = c.bus("HX", 7), c.bus("VY", 10)
    # Compute wraps one slot early; a single register strobes both counters.
    pending = c.eq(h, TICKS - 2)
    line = c.drive("LINE_END", c.dff("LINE_Q", pending, clock))
    last = c.and_(pending, c.eq(v, LINES - 1))
    frame = c.dff("FRAME_Q", last, clock)
    for bits, tick, clear in ((h, V, line), (v, line, frame)):
        keep = c.drive(bits[0] + "_KEEP", c.not_(clear))
        for i, name in enumerate(bits):
            advance = c.and_(tick, *bits[:i])
            d = c.and_(keep, c.xor(name, advance))
            c.drive(name, c.dff(name + "_Q", d, clock))
    # Qualify horizontal and vertical intervals before the same register
    # edge as the RGB data. A whole interval is always black in blanking.
    right = c.and_(h[6], c.or_(h[5], h[4]))  # >= 80, h = 0..99
    below = c.or_(v[9], c.and_(*v[5:9]))  # >= 480
    active = c.not_(c.or_(right, below))
    # 80..95 with the first and last pair excluded, 490..491 on Y.
    sync_h = c.and_(h[6], c.not_(h[5]), h[4], c.or_(*h[1:4]), c.not_(c.and_(*h[1:4])))
    sync_v = c.eq(v[1:], 245)
    for name, asserted in zip(SYNC, (sync_h, sync_v)):
        q = c.dff(name + "_Q", c.not_(asserted), clock, reset=V, preset="RESET_N")
        c.drive(name, q)
    return [b + "_Q" for b in h + v[3:9]], active


def daughterboard():
    """Produce an independent 5 V netlist. Only pins connect it to TTL32."""
    c = Circuit()
    c.parts.update(json.loads(STORAGE.read_bytes())["models"])
    c.netlist.update(storage_sha256=digest(STORAGE))
    c.section = "video_scan"
    clock = c.drive("SCAN_CLK", "PIX_CLK")
    scan, visible = _scan_counter(c, clock)
    # A two-flop synchronizer followed by a full high-Z turnaround tick.
    # Hold EN stable at least 6 scan clocks before a commit, as an ordinary
    # 500 kHz TTL32 store sequence already does. The packet is static for
    # the entire CPU write transaction. VGA_WR is a memory strobe, not
    # sampled by the scan clock.
    c.section = "video_turnaround"
    meta = c.dff("EN_META", "VGA_EN", clock)
    en = c.dff("EN_SYNC", meta, clock)
    prior = c.dff("EN_DELAY", en, clock)
    reading = c.dff("VRAM_READ", c.and_(en, prior), clock)
    sending = c.dff("VRAM_SEND", c.not_(c.or_(en, prior)), clock)
    write = c.and_("VGA_WR", sending)
    address = c.mux(c.drive("READ_ADDR", reading), PACKET[:13], scan) + [G] * 6
    c.section = "video_ram"
    data = c.bus("VRAM_DQ", 8)
    for i, wire in enumerate(data, 1):
        c.netlist["passives"].append(
            dict(
                c.catalog["passives"]["10k"],
                ref=f"R{i}",
                model="10k",
                section="weak_low",
                pins={"1": wire, "2": G},
            )
        )
    _ic(c, "SRAM512K", address, data, V, reading, write)
    c.chip(
        "74HC245",
        {
            "DIR": V,
            "/OE": c.not_(sending),
            **{f"A{i + 1}": bit for i, bit in enumerate(PACKET[13:] + [G] * 5)},
            **{f"B{i + 1}": bit for i, bit in enumerate(data)},
        },
    )
    # SRAM high level is only TTL guaranteed, translate before using HC.
    c.parts.update(models())
    colors = c.bus("VRAM_Q", 3)
    pins = {"/OE1": G, "/OE2": G}
    for i in range(8):
        pins[f"A{i}"] = data[i] if i < 3 else G
        pins[f"Y{i}"] = colors[i] if i < 3 else f"NC_VRAM_Q{i}"
    c.chip("74ACT244", pins)
    c.section = "video_rgb"
    show = c.and_(visible, reading)
    for bit, name in zip(colors, RGB):
        c.drive(name, c.dff(name + "_Q", c.and_(show, bit), clock))
    c.distribute("RESET_N", limit=4)
    install(c, overlap=True)
    board = c.finish(["PIX_CLK", "RESET_N", *PORT], RGB + SYNC)
    board.update(format="ttl32.vga/1", scan_hz=SCAN_HZ)
    return board


def scan_timing(board):
    """Pin-path setup bound from PIX_CLK, with zero capture-clock credit.

    Follow actual counter, enable, scan address and memory read pins. Host
    writes are asynchronous during blanked RGB and have separate constraints.
    """
    load = loads(board)
    tables = {}
    for path in TABLES:
        tables.update(json.loads(path.read_bytes())["models"])
    tables.update({m: part["timing"] for m, part in fast_models(board).items()})
    arcs = defaultdict(list)
    sinks = []
    for chip in board["chips"]:
        m, ref, p = chip["model"], chip["ref"], chip["pins"]
        timing = tables[m]
        check(timing["part_id"] == chip["part_id"], f"unverified part {ref}")

        def arc(i, o, kind, p=p, timing=timing, ref=ref):
            arcs[p[o]].append((p[i], timing["max_ns"][kind] + WIRE, f"{ref}.{i}>{o}"))

        if m == "74HC74":
            for i in ("1", "2"):
                if p[i + "CLK"] == G:
                    continue
                arc(i + "CLK", i + "Q", "clk_q")
                sinks.append((p[i + "D"], ref + "." + i + "D", timing["required_ns"]["setup"]))
        elif m == "SRAM512K":
            for i in range(8):
                for k in range(19):
                    arc(f"A{k}", f"DQ{i}", "address")
                arc("/OE", f"DQ{i}", "oe")
        elif m == "74ACT244":
            for i in range(8):
                arc(f"A{i}", f"Y{i}", "data")
        elif m == "74HC245":
            check(chip["section"] == "video_ram", "unexpected data driver")
        elif m == "74HC04":
            for i in "123456":
                arc(i + "A", i + "Y", "a_y")
        else:
            check(m in ("74AC08", "74AC32", "74HC86", "74HC157"), f"unsupported model {m}")
            for i in "1234":
                for pin in "AB":
                    arc(i + pin, i + "Y", "ab_y")
                if m == "74HC157":
                    arc("SEL", i + "Y", "sel_y")

    @lru_cache(None)
    def arrival(wire):
        if wire == "PIX_CLK":
            return WIRE, ["PIX_CLK"]
        candidates = []
        for src, delay, pin in arcs[wire]:
            t, path = arrival(src)
            if t:
                candidates.append((t + delay, path + [pin]))
        return max(candidates, default=(0, []))

    endpoints = []
    for wire, pin, setup in sinks:
        t, path = arrival(wire)
        if t:
            endpoints.append({"setup_ns": t + setup, "path": path + [pin]})
    worst = max(endpoints, key=lambda e: e["setup_ns"])
    period = 1e9 / (board["scan_hz"] * (1 + TOLERANCE_PPM / 1e6))
    budget = period * (1 - RESERVE)
    # One separate period each for host setup, /WE pulse and hold.
    # P -> HC157 -> A; P -> HC245 -> DQ; WR -> AC08 -> HC04 -> /WE.
    # No minimum path delay credit, including the delayed /WE rising edge.
    required = tables["SRAM512K"]["required_ns"]
    strobe = tables["74AC08"]["max_ns"]["ab_y"] + tables["74HC04"]["max_ns"]["a_y"] + 3 * WIRE
    host = {
        "address_ns": tables["74HC157"]["max_ns"]["ab_y"] + 2 * WIRE + required["address_to_end"],
        "data_ns": tables["74HC245"]["max_ns"]["data"] + 2 * WIRE + required["setup"],
        "strobe_ns": strobe + required["write_pulse"],
        "hold_ns": strobe + max(required["hold"], required["recovery"]),
    }
    return {
        "critical": worst,
        "endpoints": endpoints,
        "period_ns": period,
        "reserve": RESERVE,
        "tolerance_ppm": TOLERANCE_PPM,
        "margin_ns": budget - worst["setup_ns"],
        "host_required": host,
        "host_margin_ns": budget - max(host.values()),
        "loads": load["summary"],
        "physical_signoff": False,
    }


def pattern():
    """Reference input packets: color bars, a checkerboard and a ramp."""
    for y in range(HEIGHT):
        for x in range(WIDTH):
            color = x // 10
            if y >= 40:
                color = 7 * ((x // 5 ^ y // 5) & 1)
            elif y >= 30:
                color = (x + y) % 8
            yield x | (y << 7) | (color << 13)
    yield 65537


def read_capture(path):
    """Read the CPU's observed bus strobes. Keep order, compress idle gaps."""
    with path.open(newline="") as f:
        rows = csv.DictReader(f)
        check(rows.fieldnames == ["clock", "packet"], "expected clock,packet columns")
        previous = -1
        for row in rows:
            clock, packet = int(row["clock"]), int(row["packet"])
            check(clock > previous, "non-increasing video clock")
            check(0 <= packet <= 65537, "invalid captured packet")
            previous = clock
            yield packet


def scan(board, packets, trace=None):
    """Drive only daughterboard pins and sample a complete stable raster.

    The input fixture compresses idle time between host writes. Each write
    has separate setup, strobe and hold intervals. The front porch, sync,
    back porch and every visible cell of the final raster run at full rate.
    """
    sim = Simulator(board)
    sim.step(RESET_N=1)
    tick = 0
    pulses = [0, 0]

    def step(count=1):
        nonlocal tick
        for _ in range(count):
            sim.step(PIX_CLK=1)
            sim.step(PIX_CLK=0)
            tick += 1

    step(8)
    enabled = 0
    writes = 0
    # This separate scoreboard may reject a capture. It never drives the
    # simulation or provides any pixels to the encoder.
    expected = {}
    for packet in packets:
        if packet in (65536, 65537):
            enabled = packet & 1
            sim.step(VGA_EN=enabled)
            step(8)
            continue
        check(not enabled, "pixel write during scanout")
        x, y = packet & 127, (packet >> 7) & 63
        check(0 <= packet < 65536 and x < WIDTH and y < HEIGHT, "invalid position")
        expected[x, y] = packet >> 13
        sim.step(**drive("VGA_P", packet, 16))
        step()
        sim.step(VGA_WR=1)
        step()
        sim.step(VGA_WR=0)
        step()
        writes += 1
    # The origin follows from reset and the number of external clocks.
    # Observe the next whole display period starting at the current phase.
    frame = bytearray(WIDTH * Y[0])
    if trace is not None:
        trace.writerow(["tick", "line", "slot", *SYNC, *RGB])
    for _ in range(TICKS * LINES):
        line, x = divmod(tick % (TICKS * LINES), TICKS)
        step()
        hs, vs = (sim.v[n] for n in SYNC)
        check(hs == int(not 82 <= x < 94), f"wrong horizontal sync at {line}:{x}")
        check(vs == int(not 490 <= line < 492), f"wrong vertical sync at {line}:{x}")
        pulses[0] += 1 - hs
        pulses[1] += 1 - vs
        pins = [sim.v[n] for n in RGB]
        color = word(pins)
        if trace is not None:
            trace.writerow([tick, line, x, hs, vs, *pins])
        if not enabled or x >= WIDTH or line >= Y[0]:
            check(color == 0, f"nonblack blanking at {line}:{x}")
        else:
            check(expected.get((x, line // 8)) == color, f"pixel mismatch at {line}:{x}")
            frame[line * WIDTH + x] = color
    return frame, {
        "writes": writes,
        "distinct_cells_written": len(expected),
        "enabled": bool(enabled),
        "scan_hz": SCAN_HZ,
        "line_hz": SCAN_HZ / TICKS,
        "frame_hz": SCAN_HZ / (TICKS * LINES),
        "sampled_ticks": TICKS * LINES,
        "hsync_low_ticks": pulses[0],
        "vsync_low_ticks": pulses[1],
        "image_size": [WIDTH * 8, Y[0]],
        "addressable_cells": [WIDTH, HEIGHT],
        "package_evaluations": sim.ops_run,
        "host_gaps_compressed": True,
        "physical_signoff": False,
    }


def png(frame):
    """Losslessly encode the sampled RGB pins, eight identical dots per slot."""
    import struct
    import zlib

    def chunk(tag, payload):
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload))
        )

    header = struct.pack(">IIBBBBB", WIDTH * 8, Y[0], 8, 2, 0, 0, 0)
    pixels = [bytes(255 if color & mask else 0 for mask in (4, 2, 1)) * 8 for color in range(8)]
    payload = bytearray()
    for y in range(Y[0]):
        payload.append(0)
        for x in range(WIDTH):
            payload.extend(pixels[frame[y * WIDTH + x]])
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(payload))
        + chunk(b"IEND", b"")
    )


def main():
    import argparse
    from pathlib import Path

    from pins74 import ROOT, bom

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--capture", type=Path, help="CPU video.csv. Otherwise use an external color-bar fixture"
    )
    parser.add_argument("--out", type=Path, default=ROOT / "results/vga")
    args = parser.parse_args()
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    board = daughterboard()

    def save(name, value):
        (out / name).write_text(json.dumps(value, sort_keys=True, indent=2) + "\n")

    save("report.json", {"passed": False})
    save("board.json", board)
    (out / "bom.csv").write_bytes(bom(board))
    board = json.loads((out / "board.json").read_bytes())
    timing = scan_timing(board)
    save("timing.json", timing)
    check(timing["margin_ns"] >= 0, "scan setup budget exceeded")
    check(timing["host_margin_ns"] >= 0, "host write intervals too short")
    check(timing["loads"]["overloaded"] == 0, "pin loading exceeds nominal timing table")
    inputs = read_capture(args.capture) if args.capture else pattern()
    with (out / "raster.csv").open("w", newline="") as stream:
        frame, report = scan(board, inputs, csv.writer(stream))
    (out / "frame.png").write_bytes(png(frame))
    report.update(
        board_sha256=digest(out / "board.json"),
        frame_sha256=digest(out / "frame.png"),
        raster_sha256=digest(out / "raster.csv"),
        capture_sha256=digest(args.capture) if args.capture else None,
        source="video.csv" if args.capture else "test pattern",
        chips=len(board["chips"]),
        passed=True,
    )
    save("report.json", report)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
