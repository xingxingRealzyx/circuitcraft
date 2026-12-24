"""Compare verified TTL32 cold boots in board seconds, independent of host speed."""

import argparse
import hashlib
import json
from pathlib import Path


def read_run(path):
    """Ignore only NOR contents when comparing the physical boards."""
    run = json.loads((path / "report.json").read_bytes())
    if not run.get("passed") or not run.get("serial_check") or run["halt"] != "poweroff":
        raise ValueError(f"{path}: incomplete or failed guest checks")
    if not run["handoff"]["all_written"] or run["unwritten_reads"]:
        raise ValueError(f"{path}: invalid SRAM handoff")
    if run.get("four_state", {}).get("beats") != 512:
        raise ValueError(f"{path}: missing independent boot verification")
    raw = (path / "board.json").read_bytes()
    for data, key in ((raw, "board_sha256"), ((path / "uart.log").read_bytes(), "uart_sha256")):
        if hashlib.sha256(data).hexdigest() != run[key]:
            raise ValueError(f"{path}: mismatched {key}")
    board = json.loads(raw)
    if board["clock"] != run["clock"] or board["rom_sha256"] != run["kernel_sha256"]:
        raise ValueError(f"{path}: inconsistent clock or kernel")
    for key in ("flash", "rom_sha256", "rom_bytes"):
        del board[key]
    setup = (
        board,
        run.get("check_io", False),
        run.get("sd_input_sha256"),
        run.get("ps2"),
        run.get("ps2_at"),
    )
    return setup, measure(run)


def measure(run):
    hz = run["clock"]["cpu_hz"]
    if hz <= 0 or hz != run["clock"]["timebase_hz"]:
        raise ValueError("CPU and timer must run at the same rate")
    uart = run["uart_clocks"]
    fetch, login, shell = run["first_fetch_clock"], uart["login"], uart["shell"]
    if not 0 < fetch < uart["welcome"] <= login < shell < uart["checked"] <= run["clocks"]:
        raise ValueError("inconsistent serial milestones")
    result = {
        "image_bytes": run["handoff"]["image_bytes"],
        "cpu_hz": hz,
        "shell_cycles": shell,
        "shell_seconds": round(shell / hz, 6),
        "first_fetch_seconds": round(fetch / hz, 6),
        "login_prompt_seconds": round(login / hz, 6),
        "login_to_shell_seconds": round((shell - login) / hz, 6),
    }
    # Older reports lack the /init timestamp and the IRQ subtotal at the shell.
    # Never use the full-session IRQ percentage as a startup measurement.
    if "boot_observations" in run:
        obs = run["boot_observations"]
        init = obs["init_message"]
        irq = obs["irq_clocks_at_shell"]
        if not fetch < init < login or not 0 <= irq <= shell:
            raise ValueError("inconsistent boot observations")
        result.update(
            init_message_seconds=round(init / hz, 6),
            init_to_login_seconds=round((login - init) / hz, 6),
            irq_window_percent_to_shell=round(100 * irq / shell, 3),
        )
    return result


def compare(paths):
    reference, baseline = read_run(paths[0])
    rows = [dict(path=str(paths[0]), **baseline)]
    for path in paths[1:]:
        setup, data = read_run(path)
        if setup != reference:
            raise ValueError(f"{path}: board, DTB, clock, test or external input changed")
        saved = baseline["shell_cycles"] - data["shell_cycles"]
        rows.append(
            dict(
                path=str(path),
                **data,
                seconds_saved=round(saved / data["cpu_hz"], 6),
                percent_saved=round(100 * saved / baseline["shell_cycles"], 3),
            )
        )
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "runs", type=Path, nargs="+", help="verified run directories, baseline first"
    )
    args = parser.parse_args()
    try:
        print(json.dumps(compare(args.runs), indent=2))
    except (ValueError, KeyError, OSError) as exc:
        parser.error(str(exc))
