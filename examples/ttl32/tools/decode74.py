#!/usr/bin/env python3
"""Generate and exhaustively validate the separate TI 74HC major opcode decoder."""
import copy
import csv
import hashlib
import io
import json
import sys

sys.dont_write_bytecode = True
from check74 import MODELS, OUT, Simulator, check, drive

# Reference RV32IMA major opcodes, independent of the pin allocation below.
CLASSES = {
    0x03: "LOAD",
    0x0F: "MISC-MEM",
    0x13: "OP-IMM",
    0x17: "AUIPC",
    0x23: "STORE",
    0x2F: "AMO",
    0x33: "OP",
    0x37: "LUI",
    0x63: "BRANCH",
    0x67: "JALR",
    0x6F: "JAL",
    0x73: "SYSTEM",
}
OUTPUTS = [f"OP{code:02X}_N" for code in CLASSES]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def build():
    catalog = MODELS.read_bytes()
    models = json.loads(catalog)["models"]
    bypass = json.loads(catalog)["passives"]["100nF"]
    board = {
        "format": "ttl32.decode-netlist/1",
        "parts_sha256": sha(catalog),
        "chips": [],
        "passives": [],
        "ports": {"inputs": [f"IR{i}" for i in range(7)], "outputs": OUTPUTS, "inout": []},
    }

    def add(num, model, pins):
        part = models[model]
        pins.update(VCC="VCC", GND="GND")
        check(set(part["pins"]) == set(pins), f"U{num} pin mismatch")
        board["chips"].append(
            {
                "ref": f"U{num}",
                "model": model,
                "section": "decode",
                "part_id": part["part_id"],
                "mpn": part["mpn"],
                "footprint": part["footprint"],
                "physical": part["pins"],
                "pins": {n: pins[n] for n in part["pins"]},
            }
        )
        board["passives"].append(
            {
                **bypass,
                "ref": f"C{num}",
                "model": "100nF",
                "section": "bypass",
                "pins": {"1": "VCC", "2": "GND"},
                "near": f"U{num}",
            }
        )

    def decoder(num, a, b, c, en, en_n, y):
        add(
            num,
            "74HC138",
            {
                "A": a,
                "B": b,
                "C": c,
                "G1": en,
                "/G2A": en_n,
                "/G2B": "GND",
                **{f"/Y{i}": y.get(i, f"NC_U{num}_Y{i}") for i in range(8)},
            },
        )

    gate = {"1A": "IR0", "1B": "IR1", "1Y": "VALID32"}
    for i in range(2, 5):
        gate.update({f"{i}A": "GND", f"{i}B": "GND", f"{i}Y": f"NC_U351_{i}Y"})
    add(351, "74HC08", gate)
    decoder(
        352, "IR5", "IR6", "GND", "VALID32", "GND", {0: "GROUP0_N", 1: "GROUP1_N", 3: "GROUP3_N"}
    )
    decoder(
        353,
        "IR2",
        "IR3",
        "IR4",
        "VCC",
        "GROUP0_N",
        {0: "OP03_N", 3: "OP0F_N", 4: "OP13_N", 5: "OP17_N"},
    )
    decoder(
        354,
        "IR2",
        "IR3",
        "IR4",
        "VCC",
        "GROUP1_N",
        {0: "OP23_N", 3: "OP2F_N", 4: "OP33_N", 5: "OP37_N"},
    )
    decoder(
        355,
        "IR2",
        "IR3",
        "IR4",
        "VCC",
        "GROUP3_N",
        {0: "OP63_N", 1: "OP67_N", 3: "OP6F_N", 4: "OP73_N"},
    )
    return board


def measure(sim, code):
    sim.step(**drive("IR", code, 7))
    return tuple(sim.v[n] for n in OUTPUTS)


def assess(serialized):
    board = json.loads(serialized)
    check(board["ports"]["outputs"] == OUTPUTS, "output order mismatch")
    sim = Simulator(board)
    expected = [tuple(int(op != code) for op in CLASSES) for code in range(128)]
    rows = [["Opcode", "Class", *OUTPUTS]]
    for code in range(128):
        values = measure(sim, code)
        check(values == expected[code], f"opcode 0x{code:02X}: {values}")
        rows.append([f"0x{code:02X}", CLASSES.get(code, "-"), *values])

    # Check history independence at stable outputs, including the same opcode repeated.
    for before in range(128):
        for after in range(128):
            check(
                measure(sim, before) == expected[before] and measure(sim, after) == expected[after],
                f"opcode transition 0x{before:02X} -> 0x{after:02X}",
            )

    # Force each used logic input individually to both rails in an in-memory copy.
    faults = []
    for i, chip in enumerate(board["chips"]):
        for pin, net in chip["pins"].items():
            if net in ("VCC", "GND") or pin.endswith("Y") or pin.startswith("/Y"):
                continue
            for rail in ("GND", "VCC"):
                damaged = copy.deepcopy(board)
                damaged["chips"][i]["pins"][pin] = rail
                bad_sim = Simulator(damaged)
                bad = [code for code in range(128) if measure(bad_sim, code) != expected[code]]
                check(bad, f'undetected fault {chip["ref"]}.{pin} -> {rail}')
                faults.append(
                    {
                        "ref": chip["ref"],
                        "pin": pin,
                        "net": net,
                        "forced": rail,
                        "wrong_cases": len(bad),
                        "first_opcode": f"0x{bad[0]:02X}",
                    }
                )

    return {
        "format": "ttl32.decode-report/1",
        "netlist_sha256": sha(serialized),
        "parts_sha256": board["parts_sha256"],
        "status": "pass",
        "model": "four-state pin simulation, settled outputs only",
        "packages": len(board["chips"]),
        "ic_pins": sum(len(x["pins"]) for x in board["chips"]),
        "opcodes_checked": 128,
        "one_active_low": sum(row[2:].count(0) == 1 for row in rows[1:]),
        "all_high": sum(all(row[2:]) for row in rows[1:]),
        "ordered_transitions": 128**2,
        "max_delta_cycles": sim.delta_max,
        "package_evaluations_without_faults": sim.ops_run,
        "faults_detected": len(faults),
        "pin_faults": faults,
    }, rows


def csv_file(rows):
    stream = io.StringIO(newline="")
    csv.writer(stream, lineterminator="\n").writerows(rows)
    return stream.getvalue().encode()


def main():
    data = (OUT / "decode.json").read_bytes()
    check(json.loads(data) == build(), "decoder differs from design")
    report, truth = assess(data)
    results = OUT.parent / "results"
    results.mkdir(exist_ok=True)
    (results / "decode-truth.csv").write_bytes(csv_file(truth))
    (results / "decode-report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(
        f"PASS 128 opcodes, 16384 transitions, {report['faults_detected']} detected input faults."
    )


if __name__ == "__main__":
    main()
