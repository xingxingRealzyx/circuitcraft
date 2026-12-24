"""Elaborate named wires into fully pinned SOIC packages, with no executable HDL."""

from __future__ import annotations

import copy
import itertools
import json

from check74 import HC74, pin_function
from pins74 import LIB, Board, G, V, bank, digest, nets


class Circuit(Board):
    """A build-time library of gates. Outputs are net names, never logic values."""

    def __init__(self, base=None):
        super().__init__()
        self.parts["74HC74"] = json.loads(HC74.read_bytes())
        if base is not None:
            self.netlist = copy.deepcopy(base)
            if self.netlist["parts_sha256"] != digest(LIB / "74xx.json"):
                raise ValueError("base catalog mismatch")
        self.netlist.update(format="ttl32.hc-board/1", hc74_sha256=digest(HC74))
        self.section = "glue"
        self.serial = itertools.count()
        self.pack = {}
        self.cache = {}
        self.first_new = len(self.netlist["chips"])

    def wire(self):
        return "HC_W" + str(next(self.serial))

    @staticmethod
    def bus(prefix, n=32):
        return nets(prefix, n)

    @staticmethod
    def const(value, width=32):
        return [V if (value >> i) & 1 else G for i in range(width)]

    def _slot(self, model, width, common, fields, used):
        # A 157 shares SEL and /G across its four data lanes. Unused inputs
        # must be tied; each unused output has its own unconnected net.
        key = (self.section, model, tuple(sorted(common.items())))
        if key not in self.pack:
            pins = dict(common)
            ref = len(self.netlist["chips"]) + 1
            for i in range(1, width + 1):
                for f in fields:
                    pin = f.format(i)
                    pins[pin] = (
                        f"NC_U{ref}_{pin.replace('/', 'N')}"
                        if f.endswith(("Y", "Q"))
                        else (V if f.endswith(("PRE", "CLR")) else G)
                    )
            self.chip(model, pins)
            self.pack[key] = (self.netlist["chips"][-1]["pins"], 1)
        pins, i = self.pack[key]
        for f, net in used.items():
            if f not in fields or not isinstance(net, str) or not net:
                raise ValueError(f"invalid pin {model} {f} {net}")
            pins[f.format(i)] = net
        if i == width:
            del self.pack[key]
        else:
            self.pack[key] = pins, i + 1

    def dff(self, name, d, clk, reset="RESET_N", preset=V):
        self._slot(
            "74HC74",
            2,
            {},
            ("{}D", "{}CLK", "/{}CLR", "/{}PRE", "{}Q", "/{}Q"),
            {"{}D": d, "{}CLK": clk, "/{}CLR": reset, "/{}PRE": preset, "{}Q": name},
        )
        return name

    def reg(self, prefix, src, clk):
        dest = nets(prefix, len(src))
        extra = -len(src) % 8
        self.register(
            list(src) + [G] * extra, dest + ["NC_" + self.wire() for _ in range(extra)], clk
        )
        return dest

    def _gate(self, model, a, b=None, sel=None, out=None):
        key = model, a, b, sel
        if out is None and key in self.cache:
            return self.cache[key]
        y = out or self.wire()
        pins = {"{}A": a, "{}Y": y}
        if b is not None:
            pins["{}B"] = b
        common = {"SEL": sel, "/G": G} if sel is not None else {}
        self._slot(model, 6 if model == "74HC04" else 4, common, tuple(pins), pins)
        if out is None:
            self.cache[key] = y
        return y

    def drive(self, dest, src):
        return self._gate("74HC32", src, G, out=dest)

    def not_(self, a):
        if a in (G, V):
            return V if a == G else G
        return self._gate("74HC04", a)

    def xor(self, a, b):
        if a in (G, V):
            return b if a == G else self.not_(b)
        if b in (G, V):
            return a if b == G else self.not_(a)
        return self._gate("74HC86", a, b)

    def _tree(self, model, args, neutral, dominant):
        if dominant in args:
            return dominant
        row = list(dict.fromkeys(x for x in args if x != neutral))
        while len(row) > 1:
            row = [self._gate(model, a, b) for a, b in zip(row[::2], row[1::2])] + (
                row[-1:] if len(row) % 2 else []
            )
        return row[0] if row else neutral

    def and_(self, *args):
        return self._tree("74HC08", args, V, G)

    def or_(self, *args):
        return self._tree("74HC32", args, G, V)

    def sel(self, s, low, high):
        if s == G or low == high:
            return low
        if s == V:
            return high
        if (low, high) == (G, V):
            return s
        if (low, high) == (V, G):
            return self.not_(s)
        return self._gate("74HC157", low, high, s)

    def mux(self, s, low, high):
        if len(low) != len(high):
            raise ValueError("different mux widths")
        return [self.sel(s, a, b) for a, b in zip(low, high)]

    def eq(self, bits, value):
        if not 0 <= value < 1 << len(bits):
            raise ValueError("constant too wide")
        return self.and_(*(b if value >> i & 1 else self.not_(b) for i, b in enumerate(bits)))

    def add(self, a, b, cin=G):
        if len(a) != len(b) or len(a) % 4:
            raise ValueError("74HC283 chains need equal widths divisible by four")
        result = []
        for i in range(0, len(a), 4):
            y = [self.wire() for _ in range(4)]
            nxt = self.wire()
            self.chip(
                "74HC283",
                {
                    **bank(nets("A", 4), a[i : i + 4]),
                    **bank(nets("B", 4), b[i : i + 4]),
                    **bank(nets("S", 4), y),
                    "CIN": cin,
                    "COUT": nxt,
                },
            )
            cin = nxt
            result.extend(y)
        return result, cin

    def tri(self, src, dest, enable):
        self.transceiver(src, dest, self.not_(enable))

    def distribute(self, net, limit=8):
        """Equal-depth pairs of inverters on a unidirectional, high-load signal.

        Use an explicit package per section as needed. Do not touch output
        pins or break a bidirectional bus. The choice of eight receiver pins
        per branch is a layout budget, not a device timing specification.
        """
        sinks = []
        for chip in self.netlist["chips"]:
            pins = chip["pins"]
            if net not in pins.values():
                continue
            if chip["model"] in ("SRAM512K", "FLASH512K"):
                ins = [p for p in pins if p not in (G, V)]
                outs = self.bus("DQ", 8)
            else:
                ins, outs, _ = pin_function(chip["model"], chip["ref"])
            for pin in ins:
                if pins[pin] == net:
                    if pin in outs:
                        raise ValueError(f"cannot distribute a shared net {net}")
                    sinks.append((pins, pin))
        if len(sinks) <= limit:
            return
        section, self.section = self.section, "distribution"
        # Each leaf drives <= limit, and each root inverter drives <= limit leaves.
        leaves = (len(sinks) + limit - 1) // limit
        roots = (leaves + limit - 1) // limit
        if roots > limit:
            raise ValueError(f"two-stage buffer capacity exceeded for {net}")
        mid = nets(net + "_INV_", roots)
        leaf = nets(net + "_BUF_", leaves)
        self.gates("74HC04", [net] * roots, mid)
        self.gates("74HC04", [mid[i % roots] for i in range(leaves)], leaf)
        for i, (pins, pin) in enumerate(sinks):
            pins[pin] = leaf[i // limit]
        self.section = section

    def finish(self, inputs, outputs):
        board = copy.deepcopy(self.netlist)
        board["ports"] = dict(inputs=list(inputs), outputs=list(outputs), inout=[])
        for i, chip in enumerate(board["chips"][self.first_new :], self.first_new + 1):
            board["passives"].append(
                dict(
                    self.catalog["passives"]["100nF"],
                    ref=f"C{i}",
                    model="100nF",
                    section="bypass",
                    pins={"1": V, "2": G},
                    near=chip["ref"],
                )
            )
        return board
