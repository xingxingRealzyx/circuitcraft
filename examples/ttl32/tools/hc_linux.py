"""Build, clock and audit the parallel-flash board without an RV32 emulator."""

import base64
import csv
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from check74 import BASE, check
from hc_backplane import CAPACITY, DTB, DTB_SLOT, FLASH
from hc_compile import generate
from hc_storage import SIZE

HERE = Path(__file__).resolve().parent
TRACE_KEYS = ("address", "byte_enable", "data", "fetch", "write")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def linux_images(cpu_hz=None, *, kernel=None):
    """Use the pinned guest by default. An explicit Image never replaces the DTB."""
    if kernel is not None:
        check(0 < len(kernel) <= FLASH - DTB_SLOT, "Image does not fit the NOR kernel partition")
    pinned = json.loads((BASE / "linux-pins.json").read_bytes())
    raw = []
    for key in ("image", "dtb"):
        if key == "image" and kernel is not None:
            raw.append(kernel)
            continue
        spec = pinned[key]
        path = BASE / spec["file"]
        if not path.is_file():
            raise FileNotFoundError(
                "Missing Linux input. Run python3 examples/ttl32/linux/fetch.py"
            )
        data = path.read_bytes()
        check(sha(data) == spec["sha256"], f"{key} checksum mismatch")
        raw.append(data)
    if cpu_hz is not None:
        from hc_dtb import retime

        raw[1] = retime(raw[1], cpu_hz, cpu_hz)
    return raw


def interleave(raw):
    """Chip order follows ascending bank then ascending byte lane."""
    check(len(raw) % (4 * SIZE) == 0, "incomplete chip bank")
    flat = bytearray(len(raw))
    for u in range(len(raw) // SIZE):
        start = (u // 4) * 4 * SIZE
        flat[start + (u % 4) : start + 4 * SIZE : 4] = raw[u * SIZE : (u + 1) * SIZE]
    return flat


def program(board, out):
    files = out / "nor"
    files.mkdir(exist_ok=True)
    refs = [part["ref"] for part in board["chips"] if part["model"] == "FLASH512K"]
    check(len(refs) == 8 and set(refs) == set(board["flash"]), "inconsistent Flash population")
    chips = []
    checksums = {}
    for ref in refs:
        data = base64.b64decode(board["flash"][ref], validate=True)
        check(len(data) == SIZE, f"{ref} capacity")
        chips.append(data)
        checksums[ref] = sha(data)
        # Ref syntax must not affect filesystem paths when replaying an input file.
        check(ref.startswith("U") and ref[1:].isdigit(), "invalid Flash ref")
        (files / f"{ref}.bin").write_bytes(data)
    return b"".join(chips), checksums


def verify_handoff(board, flash, work, result):
    # This function only reads snapshots AFTER the native process exits.
    image = interleave(flash)
    check(len(image) == FLASH, "unexpected Flash array length")
    n, k = board["rom_bytes"], board["dtb_bytes"]
    kernel = image[:n]
    tree = image[FLASH - DTB_SLOT : FLASH - DTB_SLOT + k]
    check(
        sha(kernel) == board["rom_sha256"] and sha(tree) == board["dtb_sha256"],
        "Flash contents differ from input digests",
    )
    check((result["a0"], result["a1"]) == (0, DTB), "boot arguments")
    snap = interleave((work / "handoff.raw").read_bytes())
    check(len(snap) == CAPACITY, "SRAM size")
    masks = (work / "valid.raw").read_bytes()
    check(len(masks) == CAPACITY // 8, "incomplete write mask")
    check(
        snap[:n] == kernel and snap[CAPACITY - DTB_SLOT : CAPACITY - DTB_SLOT + k] == tree,
        "SRAM kernel or DTB differs from NOR",
    )
    if board["scrub"]:
        check(
            result["boot_writes"] == CAPACITY and masks.count(255) == len(masks),
            "some SRAM locations were skipped or written twice",
        )
        desired = kernel.ljust(CAPACITY - DTB_SLOT, b"\0") + tree.ljust(DTB_SLOT, b"\0")
        check(snap == desired, "incorrect SRAM initialization")
        check(result["unwritten_reads"] == 0, "read of unwritten SRAM")
    return dict(
        bytes=len(snap),
        image_bytes=n,
        dtb_bytes=k,
        sha256=sha(snap),
        kernel_sha256=sha(kernel),
        dtb_sha256=sha(tree),
        all_written=masks.count(255) == len(masks),
    )


def execute(board, out, limit, *, sd_image=None, check_io=False, ps2=b"", ps2_at=100):
    """Only the NOR chips are programmed. Run the compiled pin graph in isolation."""
    out = Path(out).resolve()
    out.mkdir(exist_ok=True, parents=True)
    cxx = shutil.which(os.environ.get("CXX", "c++"))
    check(cxx, "A C++17 compiler is required (set CXX to clang++ or g++)")
    expansion = bool(board.get("expansion"))
    check(expansion or not (sd_image or check_io or ps2), "missing expansion board")
    check(not check_io or sd_image, "storage check requires a card")
    if sd_image:
        sd_image = Path(sd_image).resolve()
        card_result = out / "sd-result.img"
        check(
            sd_image.is_file()
            and sd_image.stat().st_size >= 512
            and sd_image.stat().st_size % 512 == 0,
            "SD image must contain whole sectors",
        )
        check(
            card_result.resolve() != sd_image
            and not (card_result.exists() and card_result.samefile(sd_image)),
            "select a different output directory for this card",
        )
    raw, checksums = program(board, out)
    with tempfile.TemporaryDirectory(prefix="ttl32-hc-") as name:
        work = Path(name).resolve()
        (work / "flash.raw").write_bytes(raw)
        argv = [str(work / "eval"), str(limit), "512"]
        if expansion:
            argv.extend(["io", "card" if sd_image else "-", "check" if check_io else "-"])
            if sd_image:
                shutil.copyfile(sd_image, work / "sd.raw")
            if ps2:
                half = round(board["clock"]["cpu_hz"] / 25000)
                check(half > 0 and ps2_at >= 0, "invalid PS/2 clock or offset")
                argv.extend([str(half), str(ps2_at)])
                (work / "ps2.raw").write_bytes(ps2)
        source = generate(board).encode()
        (work / "graph.inc").write_bytes(source)
        if board.get("leds"):
            with (work / "leds.csv").open("w", newline="") as stream:
                writer = csv.writer(stream, lineterminator="\n")
                writer.writerow(["clock", "state", *(row["name"] for row in board["leds"]["rows"])])
        subprocess.run(
            [
                cxx,
                "-std=c++17",
                "-O2",
                "-I",
                str(work),
                str(HERE / "hc_native.cpp"),
                "-o",
                str(work / "eval"),
            ],
            check=True,
            cwd=work,
        )
        with (out / "uart.log").open("wb") as tx, (out / "progress.log").open("wb") as progress:
            task = subprocess.run(argv, cwd=work, stdout=tx, stderr=progress, check=False)
        check(
            task.returncode in (0, 1) and (work / "native.json").exists(),
            f"native simulation failed. See {out / 'progress.log'}",
        )
        result = json.loads((work / "native.json").read_bytes())
        result.update(
            nor=checksums,
            graph_sha256=sha(source),
            inputs=board["ports"]["inputs"],
            uart_sha256=sha((out / "uart.log").read_bytes()),
            physical_signoff=False,
        )
        if expansion:
            shutil.copyfile(work / "video.csv", out / "video.csv")
            result.update(
                expansion=True,
                check_io=check_io,
                ps2=ps2.hex(),
                ps2_at=ps2_at,
                video_sha256=sha((out / "video.csv").read_bytes()),
            )
            if sd_image:
                shutil.copyfile(work / "sd.raw", card_result)
                result.update(
                    sd_input_sha256=file_sha(sd_image), sd_result_sha256=file_sha(card_result)
                )
        for file in ("trace.csv", "timer.csv"):
            shutil.copyfile(work / file, out / file)
        if board.get("leds"):
            shutil.copyfile(work / "leds.csv", out / "leds.csv")
            result["leds_sha256"] = file_sha(out / "leds.csv")
        if (work / "handoff.raw").exists():
            result["handoff"] = verify_handoff(board, raw, work, result)
    return result


def prefix_check(board, out, *, kernel=None):
    """Independent four-state run for the same initial 512 transactions.

    This short harness boards only the first 512 kernel bytes and the DTB.
    The address skip is wired into a fresh loader, not the running CPU.
    """
    from hc_bench import run
    from hc_cpu import build

    clock = board.get("clock", {})
    kernel, tree = linux_images(clock.get("cpu_hz"), kernel=kernel)
    check(board["rom_sha256"] == sha(kernel) and board["dtb_sha256"] == sha(tree), "input mismatch")
    short = build(
        kernel[:512],
        rx=True,
        dtb=tree,
        scrub=False,
        divider=clock.get("divider"),
        fast="fast74_sha256" in board,
        overlap=board.get("overlap", False),
        pipeline=board.get("pipeline", False),
        expansion=board.get("expansion", False),
        leds=bool(board.get("leds")),
    )
    measured = run(short, limit=8000)
    observed = measured["trace"][:512]
    with (out / "trace.csv").open() as f:
        native = [list(map(int, row)) for row in csv.reader(f)]
    check(len(observed) == len(native) == 512, "incomplete boot comparison")
    check(not measured["traps"], "unexpected four-state exception")
    for i, (record, row) in enumerate(zip(observed, native), 1):
        check([record[k] for k in TRACE_KEYS] == row, f"four-state mismatch on transfer {i}")
    return dict(
        clock_edges=measured.get("clock_edges"),
        beats=len(native),
        fetches=sum(t["fetch"] for t in observed),
        kernel_prefix_bytes=512,
        trace_sha256=sha((out / "trace.csv").read_bytes()),
    )


def linux_run(board, raw, inventory, out, limit, verify_prefix, *, kernel=None, **fixtures):
    print(f"Clocking {inventory['chips']} ICs. Serial output: {out / 'uart.log'}", flush=True)
    r = execute(board, out, limit, **fixtures)
    r.update(
        format="ttl32.hc-linux-run/1",
        completed=r["halt"] != "timeout",
        board_sha256=sha(raw),
        inventory=inventory,
        passed=False,
        kernel_source=("local" if kernel is not None else "pinned") if verify_prefix else "netlist",
        kernel_sha256=board["rom_sha256"],
        fast74_sha256=board.get("fast74_sha256"),
        overlap=board.get("overlap", False),
        pipeline=board.get("pipeline", False),
    )
    if "clock" in board:
        clk = board["clock"]
        r.update(
            clock=clk,
            simulated_seconds=r["clocks"] / clk["cpu_hz"],
            first_fetch_seconds=r["first_fetch_clock"] / clk["cpu_hz"],
            device_tree_sha256=board["dtb_sha256"],
        )
    path = out / "report.json"
    path.write_text(json.dumps(r, indent=2) + "\n")
    if verify_prefix and r["transfers"] >= 512:
        r["four_state"] = prefix_check(board, out, kernel=kernel)
    r["passed"] = bool(
        r["halt"] == "poweroff" and r["serial_check"] and r.get("handoff", {}).get("all_written")
    )
    path.write_text(json.dumps(r, indent=2) + "\n")
    print(
        f"{r['retired']} retired, {r['transfers']} transfers, {r['irq']} timer interrupts, {r['halt']}"
    )
    print(path)
    return 0 if r["passed"] else 1
