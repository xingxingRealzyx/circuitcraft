#!/usr/bin/env python3
"""Exercise TTL32 offline or additionally boot the pinned Linux test system."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "results"
DEFAULT_CLI = ROOT.parents[1] / "target/release/circuitcraft"


def check(test, why):
    if not test:
        raise ValueError(why)


def load(path):
    return json.loads(path.read_bytes())


def sha(b):
    return hashlib.sha256(b).hexdigest()


def save(path, obj):
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


def child(*cmd, cwd=ROOT):
    print("+", *cmd, flush=True)
    subprocess.run(cmd, cwd=cwd, check=True)


def boot(cli, project, result):
    start = time.monotonic()
    p = subprocess.run([cli, "rv32", ROOT / project], capture_output=True, timeout=360)
    if p.returncode:
        if p.stdout:
            (OUT / ("failed-" + result)).write_bytes(p.stdout)
        raise RuntimeError(p.stderr.decode(errors="replace"))
    elapsed = time.monotonic() - start
    r = json.loads(p.stdout)
    check(r["passed"] and r["halt"] == "poweroff" and r["power"] == 0x5555, project)
    (OUT / result).write_bytes(p.stdout)
    print(f"{project}   {r['retired']:,} retired   {elapsed:.2f} s host", flush=True)
    return r


def corruptions(cli):
    original = load(ROOT / "smoke.json")
    # Provide valid file hashes even for the bad circuits: reject the wiring itself.
    cases = [
        (x["ref"], x["pin"], x["forced"])
        for x in load(OUT / "pin-report.json")["negative_tests"]["pin_changes_detected"]
    ]
    cases += [
        ("U351", "1A", "GND"),
        ("U41", "6Y", "D0"),
        ("U150", "A", "WA3"),
        ("U339", "A1", "B0"),
    ]
    log = []
    with tempfile.TemporaryDirectory(prefix="ttl32-") as temp:
        folder = Path(temp)
        for ref, pin, level in cases:
            req = copy.deepcopy(original)
            req["max_steps"] = 1
            for f in [req["library"], req["image"], *req["wiring"].values()]:
                f["file"] = str((ROOT / f["file"]).resolve())
            item = req["wiring"]["decoder" if ref == "U351" else "netlist"]
            net = load(Path(item["file"]))
            chip = next(c for c in net["chips"] if c["ref"] == ref)
            old = chip["pins"][pin]
            check(old != level, "mutation must change wiring")
            chip["pins"][pin] = level
            data = json.dumps(net).encode()
            (folder / "fault.json").write_bytes(data)
            item.update(file="fault.json", sha256=sha(data))
            save(folder / "test.json", req)
            p = subprocess.run([cli, "rv32", folder / "test.json"], capture_output=True, timeout=30)
            check(p.returncode == 1 and not p.stdout, f"undetected fault {ref}.{pin}")
            message = json.loads(p.stderr)["error"]
            check(
                any(
                    t in message
                    for t in [
                        "ALU pin test failed",
                        "missing ",
                        "duplicate path",
                        "active output shorts",
                        "opcode pin test failed",
                        "row decoder failed",
                    ]
                ),
                message,
            )
            log.append(dict(ref=ref, pin=pin, original=old, forced=level, error=message))
    return log


def bus_vcd(trace):
    # Index = sample index. Do not invent activity during gaps. The explicit
    # beat_number and step vectors preserve each sample's true position.
    lines = [
        "$version CircuitCraft RV32 sampled bus $end",
        "$comment Horizontal axis = sample index, NOT physical time. No interpolation. $end",
        "$scope module rv32 $end",
    ]
    cols = [
        ("step", 64),
        ("beat_number", 64),
        ("addr", 32),
        ("db_driver", 32),
        ("byte_enable", 4),
        ("write", 1),
        ("fetch", 1),
    ]
    for j, (name, width) in enumerate(cols):
        lines.append(f"$var wire {width} v{j} {name} $end")
    lines.extend(["$upscope $end", "$enddefinitions $end"])
    for index, t in enumerate(trace):
        be = t["byte_enable"]
        bits = "".join(
            f"{(t['data']>>(i*8))&255:08b}" if be & (1 << i) else "z" * 8 for i in range(3, -1, -1)
        )
        lines += [
            f"#{index}",
            f"b{t['step']:064b} v0",
            f"b{t['number']:064b} v1",
            f"b{t['address']:032b} v2",
            f"b{bits} v3",
            f"b{be:04b} v4",
            f"{int(t['write'])}v5",
            f"{int(t['fetch'])}v6",
        ]
    (OUT / "bus.vcd").write_text("\n".join(lines) + "\n")


def verify_linux(name, result, wiring):
    check(result["wiring"] == wiring, "inconsistent Linux wiring")
    check(result["profile"]["alu"] == "pin-netlist", "expected the wired ALU")
    check(result["cpu"]["illegal"] == 0, "illegal instruction")
    check(sha(result["uart"].encode()) == result["uart_sha256"], "UART digest mismatch")
    fields = ("retired", "interrupts", "bus_sha256", "ram_sha256", "uart_sha256")
    actual = {k: result[k] for k in fields}
    actual.update(bus_beats=result["bus"]["beats"], user_retired=result["cpu"]["user_retired"])
    expected = load(ROOT / "linux/expected.json")[name]
    for key, value in actual.items():
        check(value == expected[key], f"{name}: {key} differs from baseline")
    return actual


def linux_tests(cli, wiring):
    child(sys.executable, "linux/fetch.py")
    table = boot(cli, "linux.json", "boot.json")
    pins = boot(cli, "linux-pins.json", "boot-pins.json")
    check(table["profile"]["alu"] == "table" and table["wiring"] is None, "expected table ALU")
    keys = sorted((table.keys() | pins.keys()) - {"profile", "wiring"})
    for key in keys:
        check(table[key] == pins[key], f"ALU modes disagree on {key}")
    for key in ("harts", "data_bus_bits", "mmu", "ram_bytes", "isa", "steps_per_virtual_us"):
        check(table["profile"][key] == pins["profile"][key], f"profile mismatch {key}")
    normal = verify_linux("boot-pins", pins, wiring)
    (OUT / "uart.log").write_text(pins["uart"].replace("\r", "").replace("\0", ""))
    bus_vcd(pins["trace"])
    child(sys.executable, "tools/boot74.py")
    window = load(OUT / "boot74.json")
    check(window["passed"] and window["comparison"]["matching_prefix"] == 512, "boot prefix")
    stress = boot(cli, "timer-stress.json", "timer-stress.json")
    check(
        pins["inputs"] == stress["inputs"] and stress["interrupts"] > pins["interrupts"],
        "timer stress",
    )
    return {
        "equal_fields": keys,
        "boot": normal,
        "timer": verify_linux("timer-stress", stress, wiring),
        "pin_instructions": window["instructions"],
        "pin_beats": window["comparison"]["matching_prefix"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cli",
        type=Path,
        default=Path(os.environ.get("CIRCUITCRAFT", DEFAULT_CLI)),
        help="path to a built CircuitCraft executable",
    )
    parser.add_argument(
        "--linux", action="store_true", help="include three Linux runs, downloading missing inputs"
    )
    args = parser.parse_args()
    cli = args.cli.resolve()
    if not cli.is_file():
        parser.error("Build with cargo build --release --locked or specify --cli PATH")
    os.environ["CIRCUITCRAFT"] = str(cli)
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    OUT.mkdir(exist_ok=True)
    summary = OUT / "summary.json"
    save(summary, {"functional_pass": False, "status": "incomplete"})
    child(sys.executable, "tools/pins74.py", "--check")
    # The autonomous board runs first. The CLI result only reaches this
    # independent post-run comparison, never the connector or the netlist.
    child(sys.executable, "hardware.py")
    hc = load(OUT / "hc/report.json")
    smoke = boot(cli, "smoke.json", "smoke.json")
    fields = ["halt", "pc", "uart", "trace", "registers", "retired"]
    for field in fields:
        check(hc[field] == smoke[field], f"autonomous 74HC mismatch: {field}")
    check(
        smoke["uart"] == "TTL32_OK\n"
        and smoke["retired"] == 63
        and smoke["bus"]["split"] == 2
        and smoke["registers"][28] == 2368,
        "smoke test failed",
    )
    wiring = smoke["wiring"]
    check(wiring and smoke["profile"]["alu"] == "pin-netlist", "missing wiring")
    linux = linux_tests(cli, wiring) if args.linux else None
    trace_args = ["--trace", "results/boot-pins.json"] if linux else []
    child(sys.executable, "tools/check74.py", *trace_args)
    for tool in ["decode74", "timing", "wave74", "bare"]:
        child(sys.executable, f"tools/{tool}.py")
    pins = load(OUT / "pin-report.json")
    decoder = load(OUT / "decode-report.json")
    timing = load(OUT / "timing.json")
    bare = load(OUT / "bare/report.json")
    check(
        pins["passed"]
        and decoder["status"] == "pass"
        and bare["passed"]
        and bare["negative_control"]["detected"]
        and bare["wiring"] == wiring,
        "pin or guest checks failed",
    )
    check(
        pins["netlist_sha256"] == wiring["netlist_sha256"] == timing["inputs"]["pin-netlist.json"]
        and decoder["netlist_sha256"] == wiring["decoder_sha256"],
        "mixed hardware revisions",
    )
    faults = corruptions(cli)
    report = {
        "functional_pass": True,
        "physical_signoff": False,
        "autonomous_74hc": {
            "board_sha256": hc["board_sha256"],
            "inputs": hc["inputs"],
            "chips": hc["inventory"]["chips"],
            "clocks": hc["clocks"],
            "beats": len(hc["trace"]),
            "equal_fields": fields,
        },
        "linux": linux,
        "wiring": wiring,
        "bare_checks": bare["checks"],
        "pin_alu_cases": pins["alu"]["checks"],
        "register_pairs": pins["registers"]["ordered_pairs"],
        "decoder_faults": decoder["faults_detected"],
        "rejected_wiring": faults,
        "critical_writeback_ns": timing["paths"][timing["critical_writeback"]]["required_ns"],
        "unclosed": timing["unclosed"],
    }
    save(summary, report)
    print(f"PASS  {bare['checks']:,} bare checks, {len(faults)} rejected netlists. See {summary}")
    print("Functional checks only. See results/timing.md for timing limitations.")


if __name__ == "__main__":
    main()
