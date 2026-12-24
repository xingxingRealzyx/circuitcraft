#!/usr/bin/env python3
"""Generate the TTL32 datapath, major opcode decoder, and bill of materials."""
from __future__ import annotations
import argparse
import csv
import io
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "models"
OUT = ROOT / "hardware"
V, G = "VCC", "GND"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def nets(name, width=32):
    return [name + str(i) for i in range(width)]


def bank(names, wires):
    assert len(names) == len(wires)
    return dict(zip(names, wires))


class Board:
    def __init__(self):
        path = LIB / "74xx.json"
        self.catalog = json.loads(path.read_bytes())
        self.parts = self.catalog["models"]
        self.netlist = {
            "format": "ttl32.pin-netlist/1",
            "parts_sha256": digest(path),
            "chips": [],
            "passives": [],
            "ports": {},
        }
        self.section = "alu"

    def chip(self, model, pins):
        m = self.parts[model]
        chips = self.netlist["chips"]
        ref = f"U{len(chips) + 1}"
        pins = dict(pins, VCC=V, GND=G)
        if set(m["pins"]) != set(pins):
            raise ValueError((ref, model, set(m["pins"]) ^ set(pins)))
        chips.append(
            {
                "ref": ref,
                "model": model,
                "section": self.section,
                "part_id": m["part_id"],
                "mpn": m["mpn"],
                "footprint": m["footprint"],
                "physical": m["pins"],
                "pins": {n: pins[n] for n in m["pins"]},
            }
        )

    def gates(self, model, a, y, b=None, sel=None, disable=G):
        """Pack vector lanes into real packages. Tie every unused input low."""
        width = 6 if model == "74HC04" else 4
        assert len(a) == len(y) and (b is None or len(a) == len(b))
        for base in range(0, len(a), width):
            p = {"SEL": sel, "/G": disable} if sel is not None else {}
            for j in range(width):
                i = base + j
                n = str(j + 1)
                p[n + "A"] = a[i] if i < len(y) else G
                if b is not None:
                    p[n + "B"] = b[i] if i < len(y) else G
                p[n + "Y"] = y[i] if i < len(y) else f"NC_U{len(self.netlist['chips'])+1}_{n}Y"
            self.chip(model, p)

    def mux(self, out, sel, a, b):
        self.gates("74HC157", a, out, b, sel)

    def alu(self):
        self.section = "alu"
        a, b = nets("A"), nets("B")
        self.gates("74HC86", b, nets("ADDB"), ["SUB"] * 32)
        carry = "SUB"
        for base in range(0, 32, 4):
            carry_out = f"CARRY{base+4}" if base < 28 else "COUT"
            self.chip(
                "74HC283",
                {
                    **bank(nets("A", 4), a[base : base + 4]),
                    **bank(nets("B", 4), nets("ADDB")[base : base + 4]),
                    **bank(nets("S", 4), nets("SUM")[base : base + 4]),
                    "CIN": carry,
                    "COUT": carry_out,
                },
            )
            carry = carry_out
        for model, name in [("86", "XOR"), ("08", "AND"), ("32", "OR")]:
            self.gates("74HC" + model, a, nets(name), b)
        self.gates("74HC04", ["COUT", "LEFT"], ["SLTU", "RIGHT"])
        self.mux(["SLT"], "XOR31", ["SUM31"], ["A31"])
        self.gates("74HC08", ["A31"], ["SIGNED_FILL"], ["ARITH"])
        self.gates("74HC08", ["SIGNED_FILL"], ["FILL"], ["RIGHT"])
        # Reverse before and after a five-stage right barrel to implement SLL.
        signals = nets("SH0_")
        self.mux(signals, "LEFT", a, a[::-1])
        for level in range(5):
            shifted = nets(f"SH{level+1}_")
            count = 1 << level
            self.mux(shifted, b[level], signals, signals[count:] + ["FILL"] * count)
            signals = shifted
        self.mux(nets("SHIFT"), "LEFT", signals, signals[::-1])

    def result(self):
        self.section = "result"
        # The three-bit OP uses the RISC-V funct3 position, except all shifts
        # use 001. SUB, LEFT and ARITH come from the external control unit.
        self.mux(["LESS"], "OP0", ["SLT"], ["SLTU"])
        self.mux(nets("R01_"), "OP0", nets("SUM"), nets("SHIFT"))
        self.mux(nets("R03_"), "OP1", nets("R01_"), ["LESS"] + [G] * 31)
        self.mux(nets("R45_"), "OP0", nets("XOR"), [G] * 32)
        self.mux(nets("R67_"), "OP0", nets("OR"), nets("AND"))
        self.mux(nets("R47_"), "OP1", nets("R45_"), nets("R67_"))
        self.mux(nets("RESULT"), "OP2", nets("R03_"), nets("R47_"))

    def register(self, src, dest, clk, oe=G):
        assert len(src) == len(dest) and len(src) % 8 == 0
        for base in range(0, len(src), 8):
            self.chip(
                "74HC574",
                {
                    "/OE": oe,
                    "CLK": clk,
                    **bank([f"{j+1}D" for j in range(8)], src[base : base + 8]),
                    **bank([f"{j+1}Q" for j in range(8)], dest[base : base + 8]),
                },
            )

    def transceiver(self, a, b, oe, direction=V):
        assert len(a) == len(b) == 32
        for j in range(4):
            self.chip(
                "74HC245",
                {
                    "DIR": direction,
                    "/OE": oe if isinstance(oe, str) else oe[j],
                    **bank([f"A{k+1}" for k in range(8)], a[8 * j : 8 * j + 8]),
                    **bank([f"B{k+1}" for k in range(8)], b[8 * j : 8 * j + 8]),
                },
            )

    def decode(self, addr, prefix, enable, pulse):
        # Only the second level sees WCLK. When low, each output stays high
        # while write address and enable are being captured and decoded.
        self.chip(
            "74HC138",
            {
                "A": addr[3],
                "B": addr[4],
                "C": G,
                "G1": enable,
                "/G2A": G,
                "/G2B": G,
                **{
                    f"/Y{i}": f"{prefix}BANK{i}_N" if i < 4 else f"NC_{prefix}BANK{i}"
                    for i in range(8)
                },
            },
        )
        for group in range(4):
            self.chip(
                "74HC138",
                {
                    "A": addr[0],
                    "B": addr[1],
                    "C": addr[2],
                    "G1": pulse,
                    "/G2A": f"{prefix}BANK{group}_N",
                    "/G2B": G,
                    **{f"/Y{i}": f"{prefix}{8*group+i}_N" for i in range(8)},
                },
            )

    def regfile(self):
        self.section = "regfile"
        self.decode(nets("RSEL", 5), "ROW", "READ_EN", V)
        self.register(
            nets("WSEL", 5) + ["WRITE_EN", G, G],
            nets("WA", 5) + ["WEN_Q", "NC_W6", "NC_W7"],
            "WADDR_CLK",
        )
        self.decode(nets("WA", 5), "WRITE", "WEN_Q", "WCLK")
        self.gates(
            "74HC04", [f"WRITE{i}_N" for i in range(1, 32)], [f"X{i}_CLK" for i in range(1, 32)]
        )
        # x0 = 0 is another tri-state source. No physical write clock exists.
        self.transceiver([G] * 32, nets("RB"), "ROW0_N")
        for i in range(1, 32):
            self.register(nets("D"), nets("RB"), f"X{i}_CLK", f"ROW{i}_N")
        self.mux(nets("ALATCH"), "ASRC_PC", nets("RB"), nets("PC"))
        self.mux(nets("BLATCH"), "BSRC_IMM", nets("RB"), nets("IMM"))
        self.register(nets("ALATCH"), nets("A"), "A_CLK")
        self.register(nets("BLATCH"), nets("B"), "B_CLK")

    def control(self):
        self.section = "control_regs"
        for reg in ("IR", "PC"):
            self.register(nets("D"), nets(reg), reg + "_CLK")
        self.mux(nets("ADDR"), "FETCH", nets("RESULT"), nets("PC"))

    def buses(self):
        self.section = "writeback"
        for bus, oe in [("RESULT", "ALU_OE_N"), ("RB", "STORE_OE_N"), ("PC", "PC_OE_N")]:
            self.transceiver(nets(bus), nets("D"), oe)
        self.section = "bus"
        self.transceiver(nets("D"), nets("DB"), [f"OE{i}_N" for i in range(4)], "DIR")
        self.netlist["ports"] = {
            "inputs": [
                "SUB",
                "LEFT",
                "ARITH",
                *nets("OP", 3),
                *nets("RSEL", 5),
                *nets("WSEL", 5),
                "READ_EN",
                "WRITE_EN",
                "WADDR_CLK",
                "WCLK",
                "A_CLK",
                "B_CLK",
                "ASRC_PC",
                "BSRC_IMM",
                *nets("IMM"),
                "IR_CLK",
                "PC_CLK",
                "FETCH",
                "ALU_OE_N",
                "STORE_OE_N",
                "PC_OE_N",
                "DIR",
                *[f"OE{i}_N" for i in range(4)],
            ],
            "outputs": nets("ADDR") + nets("IR") + ["COUT", "SLT", "SLTU"],
            "inout": nets("DB"),
        }

    def passives(self):
        bypass = self.catalog["passives"]["100nF"]
        bias = self.catalog["passives"]["10k"]
        passives = self.netlist["passives"]
        for n, chip in enumerate(self.netlist["chips"], 1):
            passives.append(
                {
                    **bypass,
                    "ref": f"C{n}",
                    "model": "100nF",
                    "section": "bypass",
                    "pins": {"1": V, "2": G},
                    "near": chip["ref"],
                }
            )
        for n, wire in enumerate(nets("RB") + nets("D") + nets("DB"), 1):
            passives.append(
                {
                    **bias,
                    "ref": f"R{n}",
                    "model": "10k",
                    "section": "weak_low",
                    "pins": {"1": wire, "2": G},
                }
            )


def netlist_bytes(net):
    # Keep one package per line for readable wiring changes in git diff.
    return (
        "{\n"
        + ",\n".join(
            "  "
            + json.dumps(k)
            + ": "
            + (
                "[\n    " + ",\n    ".join(json.dumps(x) for x in rows) + "\n  ]"
                if k in ("chips", "passives")
                else json.dumps(rows)
            )
            for k, rows in net.items()
        )
        + "\n}\n"
    ).encode()


def bom(*boards):
    groups = {}
    refs = set()
    for net in boards:
        for item in net["chips"] + net["passives"] + net.get("connectors", []):
            ref = item["ref"]
            if ref in refs:
                raise ValueError(f"duplicate reference {ref}")
            refs.add(ref)
            k = tuple(item[x] for x in ("model", "part_id", "mpn", "footprint"))
            groups.setdefault(k, []).append(ref)
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["Model", "LCSC", "MPN", "Package", "Quantity", "References"])
    for k, group in sorted(groups.items()):
        writer.writerow([*k, len(group), " ".join(group)])
    return out.getvalue().encode()


def generate():
    board = Board()
    board.alu()
    board.result()
    board.regfile()
    board.control()
    board.buses()
    board.passives()
    return board.netlist


if __name__ == "__main__":
    from decode74 import build

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="verify tracked netlists without rewriting"
    )
    args = parser.parse_args()
    datapath, decoder = generate(), build()
    files = {
        "pin-netlist.json": netlist_bytes(datapath),
        "decode.json": netlist_bytes(decoder),
        "bom.csv": bom(datapath, decoder),
    }
    for name, data in files.items():
        path = OUT / name
        if args.check:
            if path.read_bytes() != data:
                raise SystemExit(f"stale wiring or BOM: {name}")
        else:
            path.write_bytes(data)
        print(name, hashlib.sha256(data).hexdigest())
