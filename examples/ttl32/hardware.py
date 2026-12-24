#!/usr/bin/env python3
"""Build and clock a pin-only TTL32 board. Python standard library, no RV32 engine."""

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "tools"))


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def smoke_test(result):
    """Post-run assertions only. The fixture never supplies a drive or clock."""
    from check74 import check

    check(result["halt"] == "poweroff" and not result["traps"], "unexpected halt")
    check(result["retired"] == 63 and result["bus"]["split"] == 2, "execution totals")
    check(result["uart"] == "TTL32_OK\n", "unexpected serial data")
    check(all(result["registers"][i] == 2368 for i in (7, 28, 30)), "wrong product")
    # Sorted compact JSON for all 87 original smoke transactions, including
    # the data, lane mask, fetch flag, direction, aligned address and order.
    expected = "4cd5c4e3c03934c2e26f38fe9b88c9332c044038ace84186b75b52f0b5821560"
    check(result["trace_sha256"] == expected, "bus trace differs from the smoke fixture")


def main():
    from check74 import check
    from hc_audit import audit
    from hc_bench import Wave, run
    from pins74 import bom

    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--linux", action="store_true", help="clock the 64 MiB parallel NOR/SRAM board"
    )
    source.add_argument("--image", type=Path, help="little-endian binary, 1 to 4096 bytes")
    source.add_argument(
        "--netlist", type=Path, help="simulate an existing board without its ROM file"
    )
    parser.add_argument(
        "--timing-only",
        action="store_true",
        help="screen the clocked Linux netlist without running the CPU",
    )
    parser.add_argument(
        "--logic",
        choices=("hc", "fast"),
        help="populate R14 AC/ACT logic (Linux default) or keep HC/HCT (smoke default)",
    )
    parser.add_argument(
        "--cpu",
        choices=("classic", "overlap", "pipeline"),
        help="select classic, overlap, or pipeline (fast Linux default)",
    )
    parser.add_argument(
        "--kernel", type=Path, help="use a local flat RV32IMA Image with --linux and the board DTB"
    )
    parser.add_argument(
        "--peripherals",
        action="store_true",
        help="add 32 GPIO, SPI/SD, I2C, PS/2 and video ports on the Linux board",
    )
    parser.add_argument(
        "--sd-image", type=Path, help="use a private copy of a raw SD image, save sd-result.img"
    )
    parser.add_argument(
        "--check-io",
        action="store_true",
        help="test Linux nodes, write and remount FAT on the SD copy",
    )
    parser.add_argument("--ps2-hex", help="external keyboard scan bytes after first fetch")
    parser.add_argument("--ps2-at", type=int, default=100, help="clock offset after first fetch")
    parser.add_argument("--rx-hex", help="bring RX out on J1.6 and feed bytes, e.g. 41")
    parser.add_argument("--leds", action="store_true", help="add the 42 x 32 hardware LED panel")
    parser.add_argument("--out", type=Path, help="result directory")
    parser.add_argument("--clocks", type=int, help="clock limit")
    args = parser.parse_args()
    if args.leds:
        if args.netlist or args.cpu not in (None, "pipeline") or args.logic == "hc":
            parser.error("--leds requires a new AC/ACT pipeline board")
        args.cpu = "pipeline"
    if args.peripherals and (
        not args.linux or args.logic == "hc" or args.cpu not in (None, "pipeline")
    ):
        parser.error("--peripherals requires --linux with the AC/ACT pipeline")
    if args.kernel and not args.linux:
        parser.error("--kernel requires --linux")
    if args.netlist and (args.logic or args.cpu):
        parser.error("--netlist already specifies parts and controller")
    if args.netlist:
        raw = args.netlist.read_bytes()
        board = json.loads(raw)
        fast = "fast74_sha256" in board
        overlap = board.get("overlap", False)
        pipeline = board.get("pipeline", False)
    else:
        fast = args.logic == "fast" if args.logic else args.linux
        pipeline = args.cpu == "pipeline" if args.cpu else args.linux and fast
        if pipeline and args.logic == "hc":
            parser.error("pipeline requires AC/ACT logic")
        fast = fast or pipeline
        overlap = args.cpu == "overlap" or pipeline
    variant = "ac" if fast else "hc"
    if pipeline:
        variant += "-pipeline"
    elif overlap:
        variant += "-overlap"
    if args.peripherals or (args.netlist and board.get("expansion")):
        variant += "-io"
    if args.leds or (args.netlist and "leds" in board):
        variant += "-leds"
    if (args.sd_image or args.check_io or args.ps2_hex or args.ps2_at != 100) and (
        args.timing_only or not (args.peripherals or (args.netlist and board.get("expansion")))
    ):
        parser.error("I/O fixtures require a running expansion board")
    if args.check_io and not args.sd_image:
        parser.error("--check-io requires --sd-image with a FAT filesystem")
    if args.ps2_at < 0:
        parser.error("--ps2-at must be nonnegative")
    try:
        ps2 = bytes.fromhex(args.ps2_hex or "")
    except ValueError:
        parser.error("expected hexadecimal PS/2 scan bytes")
    if args.timing_only and not (args.linux or args.netlist):
        parser.error("--timing-only requires --linux or a clocked --netlist")
    if args.clocks is not None and args.clocks < 1:
        parser.error("clock limit must be positive")
    try:
        rx = bytes.fromhex(args.rx_hex or "")
    except ValueError:
        parser.error("expected hexadecimal RX bytes")
    if args.linux and args.rx_hex is not None:
        parser.error("Linux uses the interactive UART test fixture")
    default = not (args.linux or args.image or args.netlist or args.rx_hex is not None)
    if args.netlist:
        variant += "-replay"
    elif args.linux and not args.timing_only:
        variant += "-clocked"
    elif not args.linux and not default:
        variant += "-custom"
    if args.timing_only:
        variant += "-timing"
    # Snapshot once. All divider trials and the independent check use the
    # same bytes, even if another kernel build finishes during a long run.
    kernel = args.kernel.read_bytes() if args.kernel else None
    if kernel is not None:
        variant += "-kernel-" + hashlib.sha256(kernel).hexdigest()[:12]
    out = args.out or ROOT / "results" / variant
    out.mkdir(parents=True, exist_ok=True)
    report = out / "report.json"
    if not args.timing_only:
        report.write_text('{"completed":false}\n')
    timing = None
    if args.linux:
        from hc_clock import CLOCK
        from hc_cpu import build
        from hc_linux import linux_images
        from hc_sta import analyze

        source_hz = json.loads(CLOCK.read_bytes())["models"]["OSC"]["frequency_hz"]
        divider = 2
        trials = []
        while True:
            image, tree = linux_images(source_hz // divider, kernel=kernel)
            candidate = build(
                image,
                rx=True,
                dtb=tree,
                divider=divider,
                fast=fast,
                overlap=overlap,
                pipeline=pipeline,
                expansion=args.peripherals,
                leds=args.leds,
            )
            audit(candidate)
            timing = analyze(candidate)
            needed = timing["recommended_divider"]
            trials.append(
                dict(
                    divider=divider,
                    cpu_hz=source_hz // divider,
                    period_ns=timing["period_ns"],
                    slack_ns=timing["critical"]["slack_ns"],
                    violations=timing["negative_slack"],
                    meets_budget=needed <= divider,
                )
            )
            if needed <= divider:
                break
            divider *= 2
        timing["trials"] = trials
        raw = encode(candidate) + b"\n"
        (out / "clocked.dtb").write_bytes(tree)
        (out / "board.json").write_bytes(raw)
    elif not args.netlist:
        from hc_cpu import build

        image = (args.image or ROOT / "smoke/smoke.bin").read_bytes()
        if default:
            expected = json.loads((ROOT / "smoke.json").read_bytes())["image"]["sha256"]
            check(hashlib.sha256(image).hexdigest() == expected, "smoke binary changed")
        raw = (
            encode(
                build(
                    image, rx=args.rx_hex is not None, fast=fast, overlap=overlap, pipeline=pipeline, leds=args.leds
                )
            )
            + b"\n"
        )
        (out / "board.json").write_bytes(raw)
    # Only the serialized pin netlist crosses this boundary.
    if not args.netlist:
        board = json.loads(raw)
    check(board["format"] == "ttl32.hc-board/1", "unknown board format")
    if rx and "RX" not in board["ports"]["inputs"]:
        parser.error("RX is not wired on this board")
    inventory = audit(board)
    check(inventory["connectors"] >= 1, "missing J1")
    (out / "bom.csv").write_bytes(bom(board))
    if "leds" in board:
        from hc_led import write_map

        write_map(board, out / "led-map.csv")
    if fast:
        from hc_fast import write_changes

        write_changes(board, out / "changes.csv")
    with (out / "interface.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=["group", "net", "driver", "mpn", "pin", "terminal", "receivers"]
        )
        writer.writeheader()
        writer.writerows(inventory["interface"])
    if "clock" in board:
        from hc_sta import analyze, write_timing

        write_timing(timing or analyze(board), out, raw)
        if args.timing_only:
            return 0
    elif args.timing_only:
        parser.error("netlist lacks an onboard clock")
    if "flash" in board:
        from hc_linux import linux_run

        if args.rx_hex is not None:
            parser.error("Linux uses the interactive UART test fixture")
        return linux_run(
            board,
            raw,
            inventory,
            out,
            args.clocks or (3_200_000_000 if args.check_io else 1_800_000_000),
            args.linux,
            kernel=kernel,
            sd_image=args.sd_image,
            check_io=args.check_io,
            ps2=ps2,
            ps2_at=args.ps2_at,
        )
    wave = Wave(board["probes"])
    serial = [b for v in rx for b in [0] + [(v >> i) & 1 for i in range(8)] + [1]]
    result = run(board, args.clocks or 5000, wave, serial)
    if "leds" in board:
        with (out / "leds.csv").open("w", newline="") as f:
            names = [r["name"] for r in board["leds"]["rows"]]
            writer = csv.DictWriter(f, fieldnames=["clock", "state", *names])
            writer.writeheader()
            writer.writerows(result["led_samples"])
    (out / "pins.vcd").write_text("\n".join(wave.lines) + "\n")
    (out / "uart.bin").write_bytes(result["uart"].encode("latin1"))
    result.update(
        format="ttl32.hc-run/1",
        completed=result["halt"] != "timeout",
        physical_signoff=False,
        overlap=overlap,
        pipeline=pipeline,
        board_sha256=hashlib.sha256(raw).hexdigest(),
        inventory=inventory,
        trace_sha256=hashlib.sha256(encode(result["trace"])).hexdigest(),
    )
    report.write_text(json.dumps(result, indent=2) + "\n")
    if default:
        smoke_test(result)
    print(
        f"{inventory['chips']} ICs, {result['clocks']} clocks, {result['retired']} retired, "
        f"{len(result['trace'])} beats, {result['halt']}, TX={result['uart']!r}"
    )
    print(report)
    return 0 if result["halt"] == "poweroff" else 1


if __name__ == "__main__":
    sys.exit(main())
