#!/usr/bin/env python3
"""Replay a captured TTL32 UART session through an independent VGA terminal.

The stock daughterboard has 80 x 60 RGB111 cells. Its unmodified scanout
carries a text code stream to an external character generator, not a Linux
framebuffer. The raw daughterboard PNGs and the decoded display PNGs are
both retained. Film holds are independent of hardware timings.
"""

import argparse
import csv
import hashlib
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path
from textwrap import wrap

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import hc_vga as vga  # noqa: E402
from check74 import check  # noqa: E402

WIDTH, HEIGHT = 40, 20
COLS, LINES = WIDTH - 4, HEIGHT - 2
# Active ASCII code plus two attributes, duplicated on adjacent scan cells.
# 0 denotes a blank, 127 the terminal cursor.
GREEN = [(0, 0, 0), (74, 171, 99), (110, 238, 136), (163, 255, 172)]
PROMPT = "~ # "
CPU_COMMAND = "cat /proc/cpuinfo; head -n 3 /proc/meminfo"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def save_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


def session(folder):
    raw = (folder / "uart.log").read_bytes()
    report = json.loads((folder / "report.json").read_bytes())
    check(
        report["passed"] and report["serial_check"] and report["halt"] == "poweroff",
        "expected a verified TTL32 serial session",
    )
    check(report["uart_sha256"] == sha(raw), "UART trace does not match report")
    check(report["board_sha256"] == sha((folder / "board.json").read_bytes()), "board mismatch")
    check(report.get("four_state", {}).get("beats") == 512, "missing independent prefix check")
    lines = raw.decode("ascii").replace("\r", "").split("\n")
    welcome = lines.index("Welcome to Buildroot")
    login = lines.index("buildroot login: root", welcome)
    cmd = lines.index(PROMPT + CPU_COMMAND, login)
    end = next(i for i in range(cmd + 1, len(lines)) if lines[i].startswith(PROMPT))
    result = lines[cmd + 1 : end]
    check(
        result and result[0].startswith("processor") and result[-1].startswith("MemAvailable:"),
        "unexpected command response",
    )
    return lines, (welcome, login, cmd, end), report


def text_rows(line):
    # Preserve words when the 36-column terminal needs to soft-wrap.
    return wrap(line.expandtabs(8), COLS, break_on_hyphens=False, replace_whitespace=False) or [""]


def story(lines, marks):
    welcome, login, cmd, end = marks
    yield "logo", [], 1.6, 0
    boot = [
        (n, row) for n, line in enumerate(lines[:welcome], 1) if line for row in text_rows(line)
    ]
    # Start at the top of the serial history and show a representative
    # scrolling sequence. Each item is an actual window into the UART stream.
    for i in range(1, 10):
        n = round(len(boot) * i / 9)
        yield "boot", [row for _, row in boot[max(0, n - LINES) : n]], 0.34, boot[n - 1][0]
    greeting = lines[welcome]
    typed = lines[login]
    for k in (len(typed) - 4, len(typed) - 2, len(typed)):
        yield "login", [greeting, "", typed[:k] + "\x7f"], 0.36, login + 1
    logged_in = [greeting, ""] + [row for line in lines[login:cmd] for row in text_rows(line)]
    yield "login", logged_in + [PROMPT + "\x7f"], 0.55, cmd + 1
    # Reflow the captured single shell line at the semicolon to keep paths whole.
    first, rest = lines[cmd].split("; ", 1)
    lead = [first + ";", "    " + rest]
    full = lead[0] + "\n" + lead[1]
    for k in (
        4,
        8,
        14,
        20,
        len(first) + 1,
        len(first) + 15,
        len(first) + 21,
        len(full) - 5,
        len(full),
    ):
        visible = (full[:k] + "\x7f").split("\n")
        yield "command", visible, 0.24, cmd + 1
    output = [line.expandtabs(8) for line in lines[cmd + 1 : end]]
    for n in (4, 8, len(output)):
        rows = lead + output[:n]
        complete = n == len(output)
        if complete:
            rows.append(lines[end][: len(PROMPT)] + "\x7f")
        yield "cpuinfo", rows, 3.2 if complete else 0.48, cmd + 1 + n + int(complete)


def logo():
    """A custom DIP outline and hand-drawn TTL32 wordmark at native cell size."""
    image = Image.new("L", (80, 60))
    draw = ImageDraw.Draw(image)
    for x in range(11, 70, 5):
        for y in (9, 44):
            draw.rectangle((x, y, x + 1, y + 6), fill=2)
    draw.rectangle((6, 15, 73, 44), fill=0, outline=2)
    draw.rectangle((9, 18, 10, 19), fill=7)
    for y in (27, 28, 29, 30, 31, 32):
        draw.point((6, y), fill=0)
    draw.line([(6, 26), (8, 26), (9, 27), (9, 32), (8, 33), (6, 33)], fill=2)
    # Ten-by-sixteen strokes with diagonal notches on both numerals.
    for x in (12, 24):
        draw.rectangle((x, 22, x + 9, 24), fill=7)
        draw.rectangle((x + 3, 25, x + 6, 37), fill=7)
    draw.rectangle((36, 22, 38, 37), fill=7)
    draw.rectangle((36, 35, 44, 37), fill=7)
    for x in (47, 59):
        draw.rectangle((x, 22, x + 8, 24), fill=7)
        draw.rectangle((x + 7, 23, x + 9, 29), fill=7)
        draw.rectangle((x + 1, 28, x + 8, 30), fill=7)
        draw.rectangle((x, 35, x + 8, 37), fill=7)
    draw.rectangle((54, 30, 56, 36), fill=7)
    draw.point((56, 29), fill=0)
    draw.rectangle((59, 30, 61, 36), fill=7)
    draw.rectangle((67, 35, 68, 37), fill=7)
    return image.tobytes()


def intensity(text, col):
    if text.startswith("[") and "]" in text and col <= text.index("]"):
        return 1
    if text.startswith((PROMPT, "Welcome ", "buildroot login:", "    head")):
        return 3
    if ":" in text and text.index(":") >= 8 and col > text.index(":"):
        return 3
    return 2


def encode_text(lines):
    check(len(lines) <= LINES, "would crop rows")
    cells = bytearray(80 * 60)
    for y, text in enumerate(lines, 1):
        check(len(text) <= COLS, f"would crop {text!r}")
        for x, ch in enumerate(text, 2):
            if ch == " ":
                continue
            check(32 <= ord(ch) <= 127, "non-displayable byte")
            code = ord(ch) | (intensity(text, x - 2) << 7)
            for i in range(3):
                value = (code >> (3 * i)) & 7
                pos = (3 * y + i) * 80 + x * 2
                cells[pos : pos + 2] = bytes((value, value))
    return cells


def frame_packets(cells):
    for i, color in enumerate(cells):
        y, x = divmod(i, 80)
        yield x | (y << 7) | (color << 13)
    yield 65537


@lru_cache(None)
def glyph(char, path):
    tile = Image.new("L", (16, 24))
    draw = ImageDraw.Draw(tile)
    if char == 127:
        draw.rectangle((1, 3, 14, 21), fill=255)
    else:
        font = ImageFont.truetype(path, 22, index=1 if path.endswith("Menlo.ttc") else 0)
        box = font.getbbox(chr(char))
        x = (16 - font.getlength(chr(char))) / 2
        check(box[1] >= 2 and box[3] <= 26, f"glyph outside cell: {chr(char)} {box}")
        draw.text((round(x), -2), chr(char), font=font, fill=255)
    return tile


def phosphor(sample, is_logo, font):
    """Decode only observed VGA RGB pins. No source text is available here."""
    if is_logo:
        image = Image.new("RGB", (80, 480))
        image.putdata([GREEN[{0: 0, 2: 2, 7: 3}[value]] for value in sample])
        return image.resize((640, 480), Image.Resampling.NEAREST)
    image = Image.new("RGB", (640, 480))
    decoded = []
    for y in range(HEIGHT):
        line = ""
        for x in range(WIDTH):
            bits = []
            for i in range(3):
                pos = (3 * y + i) * 8 * 80 + 2 * x
                value = sample[pos]
                check(value == sample[pos + 1], "inconsistent text-code pair")
                bits.append(value)
            code = bits[0] | bits[1] << 3 | bits[2] << 6
            if not code:
                line += " "
                continue
            char, level = code & 127, code >> 7
            check(32 <= char <= 127 and level > 0, "invalid terminal code")
            line += chr(char)
            image.paste(GREEN[level], (16 * x, 24 * y, 16 * x + 16, 24 * y + 24), glyph(char, font))
        decoded.append(line[2:-2].rstrip())
    return image, decoded[1:-1]


def replay(job):
    index, entry, folder, font = job
    stage, lines, duration, line_number = entry
    stem = f"{index:03d}-{stage}"
    raw = folder / "raw"
    cells = logo() if stage == "logo" else encode_text(lines)
    input_path = raw / f"{stem}.csv"
    with input_path.open("w", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["clock", "packet"])
        writer.writerows((i * 3, packet) for i, packet in enumerate(frame_packets(cells)))
    board = json.loads((folder / "daughterboard.json").read_bytes())
    sample, info = vga.scan(board, vga.read_capture(input_path))
    check(info["enabled"] and info["distinct_cells_written"] == 4800, "incomplete raster")
    raw_png = vga.png(sample)
    (raw / f"{stem}.png").write_bytes(raw_png)
    display = phosphor(sample, stage == "logo", font)
    if stage != "logo":
        display, decoded = display
        check(
            decoded == [line.rstrip() for line in lines] + [""] * (LINES - len(lines)),
            "terminal readback differs from source",
        )
    png = folder / f"{stem}.png"
    display.save(png)
    return dict(
        file=png.name,
        stage=stage,
        duration=duration,
        text=lines,
        uart_line=line_number,
        sha256=sha(png.read_bytes()),
        capture_sha256=sha(input_path.read_bytes()),
        raster_sha256=sha(raw_png),
        scan=info,
    )


def verify(out, entries, report, font):
    """Check a saved film without re-running the four-state engine."""
    manifest = json.loads((out / "manifest.json").read_bytes())
    for key in ("uart_sha256", "board_sha256", "kernel_sha256", "uart_clocks"):
        check(manifest[key] == report[key], f"source mismatch: {key}")
    check(manifest["font_sha256"] == sha(Path(font).read_bytes()), "font mismatch")
    check(
        manifest["vga_sha256"] == sha((out / "daughterboard.json").read_bytes()),
        "daughterboard mismatch",
    )
    check(len(manifest["frames"]) == len(entries), "frame count changed")
    for i, (frame, item) in enumerate(zip(manifest["frames"], entries)):
        stage, lines, duration, source_line = item
        stem = f"{i:03d}-{stage}"
        check(
            (frame["file"], frame["stage"], frame["duration"], frame["text"], frame["uart_line"])
            == (stem + ".png", stage, duration, lines, source_line),
            f"{stem} source mismatch",
        )
        csv_path = out / "raw" / (stem + ".csv")
        png_path = out / "raw" / (stem + ".png")
        display_path = out / frame["file"]
        for path, key in [
            (csv_path, "capture_sha256"),
            (png_path, "raster_sha256"),
            (display_path, "sha256"),
        ]:
            check(sha(path.read_bytes()) == frame[key], f"file changed: {path.name}")
        cells = logo() if stage == "logo" else encode_text(lines)
        check(
            list(vga.read_capture(csv_path)) == list(frame_packets(cells)), f"{stem} packet error"
        )
        scan = frame["scan"]
        check(
            scan["enabled"]
            and scan["writes"] == scan["distinct_cells_written"] == 4800
            and scan["sampled_ticks"] == 52500
            and scan["hsync_low_ticks"] == 6300
            and scan["vsync_low_ticks"] == 200,
            f"{stem} incomplete scan",
        )
        # The full raw PNG must match the pin encoder, including every
        # repeated dot. Compare decoded text with UART history separately.
        sample = bytes(
            v for row in range(60) for _ in range(8) for v in cells[row * 80 : row * 80 + 80]
        )
        check(png_path.read_bytes() == vga.png(sample), f"{stem} RGB pin mismatch")
        expected = phosphor(sample, stage == "logo", font)
        if stage != "logo":
            expected, decoded = expected
            check(
                decoded == [line.rstrip() for line in lines] + [""] * (LINES - len(lines)),
                f"{stem} decoder error",
            )
        with Image.open(display_path) as display:
            check(
                display.size == (640, 480) and display.tobytes() == expected.tobytes(),
                f"{stem} display mismatch",
            )
            x0, y0, x1, y1 = display.getbbox()
            check(x0 >= 32 and y0 >= 24 and x1 <= 608 and y1 <= 456, f"{stem} unsafe crop")
    print(f"Verified {len(entries)} frames against the UART log, VGA captures and decoded pixels.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, default=ROOT / "results/led-quick12")
    parser.add_argument("--out", type=Path, default=ROOT / "results/stack/crt")
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--font", type=str, default="/System/Library/Fonts/Menlo.ttc")
    parser.add_argument(
        "--check", action="store_true", help="validate existing output without rewriting"
    )
    args = parser.parse_args()
    lines, marks, report = session(args.run)
    entries = list(story(lines, marks))
    # Validate all glyph extents before starting any scan.
    for stage, text, _, _ in entries:
        if stage != "logo":
            encode_text(text)
            for ch in "".join(text):
                glyph(ord(ch), args.font)
    out = args.out
    if args.check:
        verify(out, entries, report, args.font)
        return
    (out / "raw").mkdir(exist_ok=True, parents=True)
    board = vga.daughterboard()
    timing = vga.scan_timing(board)
    check(
        timing["margin_ns"] >= 0
        and timing["host_margin_ns"] >= 0
        and timing["loads"]["overloaded"] == 0,
        "timing screen failed",
    )
    save_json(out / "daughterboard.json", board)
    save_json(out / "timing.json", timing)
    print(f"{len(entries)} scans", flush=True)
    work = [(n, entry, out, args.font) for n, entry in enumerate(entries)]
    order = [0, 1, 12, len(entries) - 1] + [
        i for i in range(len(entries)) if i not in (0, 1, 12, len(entries) - 1)
    ]
    frames = [None] * len(entries)
    with ProcessPoolExecutor(args.jobs) as pool:
        futures = [pool.submit(replay, work[i]) for i in order]
        for i, result in zip(order, futures):
            frames[i] = result.result()
            print(frames[i]["file"], flush=True)
    manifest = dict(
        frames=frames,
        seconds=round(sum(row["duration"] for row in frames), 2),
        source="Recorded UART, independent VGA transport and external font rendering",
        kernel_native_video=False,
        hardware_raster="raw/",
        width=640,
        height=480,
        uart_sha256=report["uart_sha256"],
        kernel_sha256=report["kernel_sha256"],
        uart_clocks=report["uart_clocks"],
        board_sha256=report["board_sha256"],
        vga_sha256=sha((out / "daughterboard.json").read_bytes()),
        font=Path(args.font).name,
        font_sha256=sha(Path(args.font).read_bytes()),
    )
    save_json(out / "manifest.json", manifest)
    verify(out, entries, report, args.font)


if __name__ == "__main__":
    main()
