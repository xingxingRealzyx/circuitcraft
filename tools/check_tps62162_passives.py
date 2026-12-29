"""Preflight a locally supplied TPS62162_TRANS.lib and compare two passive
subcircuits against independent impedance formulas. No vendor text is distributed.
Pass --early-transient for the first 100 ns only. This does not test regulation.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess


def full_deck(library):
    """Bind the entire vendor library to a fixed illustrative test load."""
    deck = "CircuitCraft TI library check\n" + library + """
Vin vin 0 PWL(0 0 1u 5)
Xstage vin vin 0 0 0 pg 0 out sw TPS62162_TRANS
Rpg pg out 100k
Xcap out 0 CESR C=22u
Xind sw out LDCR L=2.2u
Rload out 0 11
.tran 1u 800u
.end
"""
    return deck


def early_transient(tool, library):
    deck = full_deck(library).replace(".tran 1u 800u", ".tran 10n 100n")
    run = subprocess.run([tool, "solve", "--matrix", "sparse", "-"], input=deck,
                         text=True, capture_output=True, timeout=300, check=False)
    if run.returncode:
        raise RuntimeError(run.stderr)
    report = json.loads(run.stdout)
    result, = report["analyses"]
    times = result["time_s"]
    if (len(times) != 11 or result["kind"] != "tran"
            or report["input_sha256"] != hashlib.sha256(deck.encode()).hexdigest()
            or report["matrix"]["backend"] != "sparse"):
        raise RuntimeError("Incomplete early transient")
    pins = {name: result["voltages_v"][name] for name in ("vin", "out", "sw", "pg")}
    for k, t in enumerate(times):
        if (not math.isclose(t, k * 1e-8, abs_tol=1e-19)
                or not math.isclose(pins["vin"][k], k * .05, abs_tol=1e-9)
                or any(not math.isfinite(v[k]) for v in pins.values())):
            raise RuntimeError("Unexpected drive or non-finite pin in early transient")
    return {"scope": "initial ramp only, regulation not tested", "time_s": times,
            "voltages_v": pins, "input_sha256": report["input_sha256"]}


def preflight(tool, library):
    deck = full_deck(library)
    proc = subprocess.run(
        [tool, "check", "--matrix", "sparse", "-"],
        input=deck, text=True, capture_output=True, timeout=45, check=False,
    )
    if proc.returncode:
        raise RuntimeError(proc.stderr)
    report = json.loads(proc.stdout)
    if (report.get("format") != "circuitcraft.check/1"
            or report["input_sha256"] != hashlib.sha256(deck.encode()).hexdigest()
            or report["matrix"]["backend"] != "sparse"
            or report["nodes"] < 300 or report["elements"] < 500
            or report["matrix"]["unknowns"] < 600 or report["samples"] < 801):
        raise RuntimeError("Unexpected or incomplete regulator preflight")
    return report


def passive_definitions(text):
    """Extract the original lines, leaving parameter expansion to CircuitCraft."""
    found = {}
    selected = None
    for line in text.splitlines():
        words = line.upper().split()
        if not words or words[0].startswith("*"):
            continue
        if words[0] == ".SUBCKT" and len(words) > 1 and words[1] in {"LDCR", "CESR"}:
            if selected or words[1] in found:
                raise ValueError("Duplicate or nested passive definition")
            selected = words[1]
            found[selected] = []
        if selected:
            found[selected].append(line)
            if words[0] == ".ENDS":
                selected = None
    if selected or set(found) != {"LDCR", "CESR"}:
        raise ValueError("Expected complete LDCR and CESR definitions")
    return "\n".join(found["LDCR"] + found["CESR"])


def compare(tool, definitions, backend):
    # With a unit AC current from ground to each port, V(port) equals Z.
    netlist = """Impedance of vendor passive branches
Ild 0 ld AC 1
Ilo 0 lo AC 1
Icd 0 cd AC 1
Ico 0 co AC 1
Xld ld 0 LDCR
Xlo lo 0 LDCR PARAMS: L={2.2 * 1u} DCR=36m
Xcd cd 0 CESR
Xco co 0 CESR PARAMS:
+ C=22u ESR=9m ESL=2n
""" + definitions + "\n.ac dec 10 1k 100meg\n.end\n"
    proc = subprocess.run(
        [tool, "solve", "--matrix", backend, "-"],
        input=netlist, text=True, capture_output=True, timeout=45, check=False,
    )
    if proc.returncode:
        raise RuntimeError(proc.stderr)
    report = json.loads(proc.stdout)
    result, = report["analyses"]
    if report["matrix"]["backend"] != backend or result["kind"] != "ac":
        raise RuntimeError("Unexpected matrix backend or analysis")
    if len(result["frequency_hz"]) != 51:
        raise RuntimeError("Incomplete sweep")
    maximum = 0
    count = 0
    for i, f in enumerate(result["frequency_hz"]):
        if not math.isclose(f, 1e3 * 10 ** (i / 10), rel_tol=1e-12):
            raise RuntimeError(f"Unexpected frequency at {i}")
        s = 2j * math.pi * f
        expected = {
            "ld": 20e-3 + s * 1e-6,
            "lo": 36e-3 + s * 2.2e-6,
            "cd": 2e-3 + s * 1e-9 + 1 / (s * 10e-6),
            "co": 9e-3 + s * 2e-9 + 1 / (s * 22e-6),
        }
        for port, z in expected.items():
            actual = complex(*result["voltages_v"][port][i])
            error = abs(z - actual) / abs(z)
            if not error <= 1e-8:
                raise RuntimeError(f"{backend} mismatch at {port}/{f:g} Hz, relative error {error}")
            maximum = max(maximum, error)
            count += 1
    return {"backend": backend, "impedances": count, "max_relative_error": maximum,
            "deck_sha256": report["input_sha256"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--bin", type=Path, required=True)
    parser.add_argument("--early-transient", action="store_true")
    args = parser.parse_args()
    with args.library.open("rb") as handle:
        raw = handle.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("Expected a standalone model library up to 2 MiB")
    digest = hashlib.sha256(raw).hexdigest()
    if digest != "3b45f99c732bd4f46f6ef279a404f931ff6f47d860fc4aa79257f1b8eb1d3a82":
        raise ValueError("Unrecognized TPS62162_TRANS.lib, expected SLVM430B")
    library = raw.decode("ascii").replace("\r\n", "\n")
    definitions = passive_definitions(library)
    tool = args.bin.resolve()
    print(json.dumps({
        "scope": "Full regulator preflight and LDCR/CESR AC impedance",
        "library_sha256": digest,
        "regulator_check": preflight(tool, library),
        "regulator_transient": early_transient(tool, library) if args.early_transient else "not_run",
        "runs": [compare(tool, definitions, b) for b in ("dense", "sparse")],
    }, indent=2))


if __name__ == "__main__":
    main()
