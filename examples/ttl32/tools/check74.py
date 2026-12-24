"""Pin-driven four-state evaluator, independent from the CPU instruction model."""

import argparse
import copy
import hashlib
import json
import random
from collections import Counter, defaultdict
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
MODELS = BASE / "models/74xx.json"
HC74 = BASE / "models/74hc74.json"
OUT = BASE / "hardware"
X, Z = 2, 3
MASK = (1 << 32) - 1
# Pin-compatible logic only. Identity, load and timing use the physical model.
FAST_LOGIC = {"74AC08": "74HC08", "74AC32": "74HC32", "74ACT244": "74HCT244"}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def fast_models(board):
    """Bind AC/ACT packages to the board's pinned catalog before evaluation."""
    parts = [chip for chip in board["chips"] if chip["model"] in FAST_LOGIC]
    if not parts and "fast74_sha256" not in board:
        return {}
    from hc_fast_catalog import FAST, models

    check(
        board.get("fast74_sha256") == hashlib.sha256(FAST.read_bytes()).hexdigest(),
        "fast74_sha256 missing or changed, regenerate the netlist",
    )
    library = models()
    for chip in parts:
        model, ref = chip["model"], chip["ref"]
        check(model in library, f"{ref} missing fast model {model}")
        spec = library[model]
        check(
            all(chip.get(k) == spec[k] for k in ("part_id", "mpn", "footprint")),
            f"{ref} part mismatch",
        )
        check(
            chip.get("physical") == spec["pins"] and set(chip["pins"]) == set(spec["pins"]),
            f"{ref} pin mismatch",
        )
    return library


def pins(prefix, width=32):
    return [prefix + str(index) for index in range(width)]


def drive(prefix, value, width=32):
    return {n: (value >> index) & 1 for index, n in enumerate(pins(prefix, width))}


def word(values):
    if any(v > 1 for v in values):
        raise ValueError("unresolved input: " + str(values))
    return sum(v << i for i, v in enumerate(values))


def logic(a):
    return X if a == Z else a


def add4(a, b, c):
    # Model the four one-bit slices inside a single physical 283 package.
    result = []
    for x, y in zip(a, b):
        if max(x, y, c) > 1:
            result.append(X)
            c = X
        else:
            result.append(x ^ y ^ c)
            c = (x & y) | (x & c) | (y & c)
    return (*result, c)


def mux(a, b, s):
    if s < 2:
        return logic((a, b)[s])
    return logic(a) if a == b else X


def hc74_channel():
    """One SN74HC74 section, TI SCLS094F table 8-1. No assumed power-up state."""
    q = previous_clk = X
    both_low = False

    def evaluate(clear, data, clk, preset):
        nonlocal q, previous_clk, both_low
        last, previous_clk = previous_clk, logic(clk)
        forbidden, both_low = both_low, clear == preset == 0
        if both_low:
            q = X
            return 1, 1
        if clear > 1 or preset > 1:
            q = X
        elif clear == 0:
            q = 0
        elif preset == 0:
            q = 1
        elif forbidden:
            # Releasing both asynchronous controls together has no guaranteed winner.
            q = X
        elif last == 0 and clk == 1:
            q = logic(data)
        elif (last == 0 and clk > 1) or (last == X and clk == 1):
            q = X
        return q, 1 - q if q < 2 else X

    return evaluate


class Oscillator:
    """YSO130HR. Advancing source time changes only this package's phase."""

    def __init__(self):
        self.level = 0

    def __call__(self, v):
        # The YSO130HR data sheet specifies high or floating as enabled.
        return (self.level if v[0] in (1, Z) else Z if v[0] == 0 else X,)


def pin_function(model, ref):
    model = FAST_LOGIC.get(model, model)

    def lanes(prefix, n):
        return [f"{i + 1}{prefix}" for i in range(n)]

    if model == "OSC":
        return ["OE"], ["OUT"], Oscillator()
    if model == "74HCT244":

        def buffer(v):
            result = []
            for i in range(8):
                disable = v[8 + i // 4]
                result.append(logic(v[i]) if disable == 0 else Z if disable == 1 else X)
            return tuple(result)

        return pins("A", 8) + ["/OE1", "/OE2"], pins("Y", 8), buffer
    if model in ("74HC08", "74HC32", "74HC86", "74HC04", "74HC157"):
        count = 6 if model == "74HC04" else 4
        ins = lanes("A", count)
        if model != "74HC04":
            ins += lanes("B", count)
        if model == "74HC157":
            ins.extend(["SEL", "/G"])
        if model == "74HC04":

            def eval_fn(v):
                return tuple(1 - i if i < 2 else X for i in v)

        elif model == "74HC157":

            def eval_fn(v):
                if v[9] == 1:
                    return (0,) * 4
                if v[9] != 0:
                    return (X,) * 4
                return tuple(mux(v[i], v[i + 4], v[8]) for i in range(4))

        else:
            table = {
                "74HC08": ((0, 0, 0), (0, 1, X), (0, X, X)),
                "74HC32": ((0, 1, X), (1, 1, 1), (X, 1, X)),
                "74HC86": ((0, 1, X), (1, 0, X), (X, X, X)),
            }[model]

            def eval_fn(v):
                return tuple(table[logic(v[i])][logic(v[i + 4])] for i in range(4))

        return ins, lanes("Y", count), eval_fn
    if model == "74HC283":
        return (
            pins("A", 4) + pins("B", 4) + ["CIN"],
            pins("S", 4) + ["COUT"],
            lambda v: add4(v[:4], v[4:8], v[8]),
        )
    if model == "74HC138":

        def decode(v):
            if v[3] == 0 or v[4] == 1 or v[5] == 1:
                return (1,) * 8
            if max(v) > 1:
                return (X,) * 8
            selected = word(v[:3])
            return tuple(int(i != selected) for i in range(8))

        return ["A", "B", "C", "G1", "/G2A", "/G2B"], pins("/Y", 8), decode
    if model == "74HC74":
        a, b = hc74_channel(), hc74_channel()
        return (
            ["/1CLR", "1D", "1CLK", "/1PRE", "/2CLR", "2D", "2CLK", "/2PRE"],
            ["1Q", "/1Q", "2Q", "/2Q"],
            lambda v: a(*v[:4]) + b(*v[4:]),
        )
    if model == "74HC574":
        state = (X,) * 8
        prev = X

        def latch(v):
            nonlocal prev, state
            if prev == 0 and v[8] == 1:
                state = tuple(map(logic, v[:8]))
            elif (prev == 0 and v[8] > 1) or (prev > 1 and v[8] == 1):
                state = (X,) * 8
            prev = v[8]
            return (Z,) * 8 if v[9] == 1 else state if v[9] == 0 else (X,) * 8

        return lanes("D", 8) + ["CLK", "/OE"], lanes("Q", 8), latch
    if model in ("74HC245", "74HCT245"):
        io = [f"{prefix}{i + 1}" for prefix in "AB" for i in range(8)]

        def transfer(v):
            if v[17] == 1:
                return (Z,) * 16
            if v[16] > 1:
                return (X,) * 16
            if v[17] != 0:
                return (Z,) * 8 + (X,) * 8 if v[16] else (X,) * 8 + (Z,) * 8
            if v[16]:
                return (Z,) * 8 + tuple(map(logic, v[:8]))
            return tuple(map(logic, v[8:16])) + (Z,) * 8

        return io + ["DIR", "/OE"], io, transfer
    raise ValueError(f"Unsupported IC at {ref}: {model}")


class Simulator:
    """Resolve independent outputs before updating the next wave of listeners."""

    def __init__(self, board):
        self.listeners = defaultdict(set)
        self.drivers = defaultdict(dict)
        self.weak = set()
        self.v = defaultdict(lambda: Z)
        self.ops = []
        self.active = set()
        self.contention = set()
        self.cycles = self.waves = self.ops_run = 0
        self.clock_edges = Counter()
        self.oscillator = None
        self.source_ticks = 0
        self.delta_max = 0
        models = json.loads(MODELS.read_text())["models"]
        check(
            board["parts_sha256"] == hashlib.sha256(MODELS.read_bytes()).hexdigest(),
            "component library changed, regenerate the netlist",
        )
        if any(chip["model"] == "74HC74" for chip in board["chips"]):
            raw = HC74.read_bytes()
            check(
                board.get("hc74_sha256") == hashlib.sha256(raw).hexdigest(),
                "74HC74 pin description missing or changed, regenerate the netlist",
            )
            models["74HC74"] = json.loads(raw)
        if "storage_sha256" in board:
            from hc_storage import STORAGE

            raw = STORAGE.read_bytes()
            check(
                board["storage_sha256"] == hashlib.sha256(raw).hexdigest(),
                "storage catalog changed",
            )
            models.update(json.loads(raw)["models"])
        if "clock" in board or any(c["model"] in ("OSC", "74HCT244") for c in board["chips"]):
            from hc_clock import CLOCK

            raw = CLOCK.read_bytes()
            check(
                board.get("clock_sha256") == hashlib.sha256(raw).hexdigest(),
                "clock catalog changed",
            )
            models.update(json.loads(raw)["models"])
        models.update(fast_models(board))
        refs = set()
        for chip in board["chips"]:
            ref, model, p = chip["ref"], chip["model"], chip["pins"]
            check(ref not in refs, "repeated reference")
            refs.add(ref)
            m = models[model]
            check(
                all(m[k] == chip[k] for k in ["part_id", "mpn", "footprint"]),
                f"{ref} part mismatch",
            )
            check(m["pins"] == chip["physical"] and set(p) == set(m["pins"]), f"{ref} pin mismatch")
            check(p["VCC"] == "VCC" and p["GND"] == "GND", f"{ref} supplies")
            if model in ("SRAM512K", "FLASH512K"):
                from hc_storage import storage_function

                ins, outs, fn = storage_function(chip, board)
            else:
                ins, outs, fn = pin_function(model, ref)
            check(set(ins + outs + ["VCC", "GND"]) == set(p), f"{ref} terminal mapping")
            idx = len(self.ops)
            if model == "OSC":
                check("clock" in board and self.oscillator is None, f"{ref} unexpected oscillator")
                check(p["OUT"] == "XO_OUT" and p["OE"] == "VCC", f"{ref} oscillator wiring")
                self.oscillator, self.oscillator_index = fn, idx
            for n in ins:
                self.listeners[p[n]].add(idx)
            # A fixed DIR=VCC leaves each A pin permanently in receive mode.
            if model in ("74HC245", "74HCT245") and p["DIR"] == "VCC":
                outs = outs[8:]

                def drive_b(values, device=fn):
                    return device(values)[8:]

                fn = drive_b
            for n in outs:
                self.drivers[p[n]][ref + "." + n] = Z
            self.ops.append(([p[n] for n in ins], [(p[n], ref + "." + n) for n in outs], fn))
        self.valid = False
        self.controls = set(board["ports"]["inputs"] + board["ports"]["inout"])
        if "clock" in board:
            extra = set()
            if board.get("expansion"):
                from hc_io import check_ports

                extra = check_ports(board)
            check(self.oscillator is not None, "missing oscillator")
            check(
                (self.controls - extra) in ({"RESET_N"}, {"RESET_N", "RX"})
                and set(board["ports"]["inout"]) <= extra,
                "unexpected stimulus port for onboard clock",
            )
            cfg = board["clock"]
            source = models["OSC"]
            self.divider = cfg["divider"]
            check(
                type(self.divider) is int
                and self.divider >= 2
                and not self.divider & (self.divider - 1)
                and cfg["source_hz"] == source["frequency_hz"]
                and cfg["cpu_hz"] * self.divider == cfg["source_hz"],
                "invalid oscillator frequency or divider",
            )
            check(
                cfg["reset_ms"] >= source["startup_max_ms"],
                "reset shorter than oscillator startup",
            )
        self.external = self.controls | {"VCC", "GND"}
        for name in self.external:
            self.drivers[name]["TB"] = Z
        for item in board["passives"]:
            if item["section"] == "weak_low":
                check(item["pins"]["2"] == "GND", "bad pull")
                self.weak.add(item["pins"]["1"])
        check(set(self.listeners) <= set(self.drivers), "floating inputs in netlist")
        check(set(board["ports"]["outputs"]) <= set(self.drivers), "undriven outputs")
        for net, drivers in self.drivers.items():
            if len(drivers) > 1:
                check(net in self.weak, f"unexpected shared output {net}")
        self.active.update(range(len(self.ops)))
        for net in self.weak:
            self.v[net] = 0
        self.drivers["GND"]["TB"] = self.v["GND"] = 0
        self.drivers["VCC"]["TB"] = self.v["VCC"] = 1
        initial = {n: int(n.endswith("_N")) for n in board["ports"]["inputs"]}
        # Assert only the external reset pin. Internal state is determined by wiring.
        if board.get("expansion"):
            from hc_io import INPUTS

            initial.update(dict.fromkeys(INPUTS, 1))
        if "RESET_N" in initial:
            initial["RESET_N"] = 0
        # No reset is assumed for 574 storage. Resolve the initial unknown
        # decoder outputs before measuring any driven bus or sampling edge.
        self.step(allow_fault=True, **initial)
        self.contention.clear()
        self.resolve(self.drivers)
        check(not self.contention, "unsafe initial conditions")
        if self.oscillator is not None:
            check(self.v["XO_OUT"] == self.v["CLK"] == 0, "clock not low in reset")
        self.valid = True

    def resolve(self, updated):
        for n in updated:
            drivers = self.drivers[n]
            if len(drivers) == 1:
                level = next(iter(drivers.values()))
                if level == Z and n in self.weak:
                    level = 0
            else:
                levels = [v for v in drivers.values() if v != Z]
                if len(levels) > 1:
                    self.contention.add(n)
                if not levels:
                    level = 0 if n in self.weak else Z
                elif len(set(levels)) == 1:
                    level = levels[0]
                else:
                    level = X
            old = self.v[n]
            if level != old:
                if (
                    old == 0
                    and level == 1
                    and (
                        n.endswith("_CLK")
                        or (self.oscillator is not None and n in ("XO_OUT", "CLK"))
                    )
                ):
                    self.clock_edges[n] += 1
                self.v[n] = level
                self.active.update(self.listeners[n])

    def step(self, allow_fault=False, **changes):
        for n, level in changes.items():
            check(n in self.controls, f"not a testbench port: {n}")
            check(level in (0, 1, X, Z), "invalid logic level")
        self.cycles += 1
        self.contention.clear()
        if self.valid:
            if any(k.startswith("RSEL") for k in changes):
                check(
                    not self.v["READ_EN"] and not changes.get("READ_EN"),
                    "read address changed when enabled",
                )
            if changes.get("WADDR_CLK"):
                check(
                    not self.v["WCLK"] and not changes.get("WCLK"),
                    "write selector sampled during strobe",
                )
            if "DIR" in changes:
                check(
                    all(self.v[f"OE{i}_N"] == 1 for i in range(4)),
                    "direction changed before release",
                )
            if changes.get("WCLK"):
                check(self.v["WEN_Q"] in (0, 1), "uninitialized write request")
                self.drivers_on("D", 15)
        if self.oscillator is not None and changes.get("RESET_N") == 0:
            # Skip unobservable source cycles while asynchronous reset holds
            # every divider clear. Resume at the low phase after startup.
            self.oscillator.level = self.source_ticks = 0
            self.active.add(self.oscillator_index)
        for n, level in changes.items():
            self.drivers[n]["TB"] = level
        self.resolve(changes)
        delta = 0
        while self.active:
            delta += 1
            check(delta <= 96, "feedback did not settle")
            updated = set()
            self.ops_run += len(self.active)
            for idx in self.active:
                ins, outs, fn = self.ops[idx]
                result = fn([self.v[n] for n in ins])
                for (n, name), val in zip(outs, result):
                    if self.drivers[n][name] != val:
                        self.drivers[n][name] = val
                        updated.add(n)
            self.active = set()
            self.resolve(updated)
        self.waves += delta
        self.delta_max = max(delta, self.delta_max)
        if not allow_fault:
            check(not self.contention, f"unexpected simultaneous drivers: {self.contention}")

    def clock(self, level):
        """Advance to a CPU edge, driving only the crystal on an onboard clock tree."""
        check(level in (0, 1), "invalid clock level")
        if self.oscillator is None:
            self.step(CLK=level)
            return
        check(self.v["RESET_N"] == 1, "divider is held in reset")
        check(self.v["CLK"] == 1 - level, "expected a clock transition")
        # All stages clock from Q. The first rising edge ripples through
        # the cleared stages. Subsequent edges must match the divider.
        ticks = self.divider if self.source_ticks else 1
        for i in range(ticks):
            self.oscillator.level ^= 1
            self.active.add(self.oscillator_index)
            self.step()
            self.source_ticks += 1
            check(self.v["XO_OUT"] == self.oscillator.level, "oscillator output mismatch")
            expected = level if i + 1 == ticks else 1 - level
            check(self.v["CLK"] == expected, "unexpected CPU edge from oscillator and divider")

    def bus(self, name):
        return word([self.v[n] for n in pins(name)])

    def drivers_on(self, name, mask):
        for bit, net in enumerate(pins(name)):
            count = sum(v != Z for v in self.drivers[net].values())
            check(count == (mask >> (bit // 8)) & 1, f"{net} driven {count} times")

    def pulse(self, name):
        check(self.v[name] == 0, "clock not initially low")
        if name == "CLK" and self.oscillator is not None:
            self.clock(1)
            self.clock(0)
            return
        self.step(**{name: 1})
        self.step(**{name: 0})


def lane_en(mask):
    return {f"OE{i}_N": 1 - ((mask >> i) & 1) for i in range(4)}


def word_mask(mask):
    return sum(255 << (i * 8) for i in range(4) if (mask >> i) & 1)


def signed(i):
    return i - (1 << 32) if i >> 31 else i


def release(sim):
    store_active = sim.v["STORE_OE_N"] == 0
    sim.step(**lane_en(0))
    sim.step(ALU_OE_N=1, STORE_OE_N=1, PC_OE_N=1, **dict.fromkeys(pins("DB"), Z))
    sim.drivers_on("D", 0)
    sim.drivers_on("DB", 0)
    if store_active:
        sim.step(READ_EN=0)


def read_bus(sim, data, mask=15):
    wires = drive("DB", data)
    for i in range(32):
        if not (mask >> (i // 8)) & 1:
            wires["DB" + str(i)] = Z
    sim.step(DIR=0, **wires)
    sim.step(**lane_en(mask))
    sim.drivers_on("D", mask)
    check(sim.bus("D") == data & word_mask(mask), "data ingress mismatch")


def load_pc(sim, data):
    read_bus(sim, data)
    sim.pulse("PC_CLK")
    release(sim)
    check(sim.bus("PC") == data, "PC capture")


def set_ab(sim, a, b):
    load_pc(sim, a)
    sim.step(ASRC_PC=1, BSRC_IMM=1, **drive("IMM", b))
    sim.pulse("A_CLK")
    sim.pulse("B_CLK")
    check(sim.bus("A") == a and sim.bus("B") == b, "ALU operand capture")


def write_bus(sim, data, mask):
    # Prepare a data source independent of the address ALU. Hold RB valid
    # until the 245 outputs have been released in release().
    write_reg(sim, 29, data)
    sim.step(**drive("RSEL", 29, 5))
    sim.step(READ_EN=1)
    sim.drivers_on("RB", 15)
    check(sim.bus("RB") == data, "store source mismatch")
    sim.step(DIR=1, STORE_OE_N=0)
    sim.step(**lane_en(mask))
    sim.drivers_on("D", 15)
    sim.drivers_on("DB", mask)
    check(sim.bus("DB") == data & word_mask(mask), "data egress mismatch")


def capture_address(sim, address, enable):
    check(sim.v["WCLK"] == 0, "write pulse active during address capture")
    sim.step(WRITE_EN=enable, **drive("WSEL", address, 5))
    sim.pulse("WADDR_CLK")


def write_reg(sim, address, data, enable=1):
    capture_address(sim, address, enable)
    read_bus(sim, data)
    before = sim.clock_edges.copy()
    sim.step(WCLK=1)
    # Even malicious raw WSEL/WRITE_EN transitions can't change the latched row.
    sim.step(WRITE_EN=1 - enable, **drive("WSEL", address ^ 31, 5))
    sim.step(WCLK=0)
    expected = Counter({f"X{address}_CLK": 1}) if enable and address else Counter()
    check(sim.clock_edges - before == expected, "spurious write clock edge")
    release(sim)


def read_reg(sim, address, latch, value):
    sim.drivers_on("RB", 0)
    sim.step(ASRC_PC=0, BSRC_IMM=0, **drive("RSEL", address, 5))
    sim.step(READ_EN=1)
    sim.drivers_on("RB", 15)
    check(sim.bus("RB") == value, f"x{address} wrong data")
    check(sum(sim.v[f"ROW{i}_N"] == 0 for i in range(32)) == 1, "read decode")
    sim.pulse(latch + "_CLK")
    sim.step(READ_EN=0)
    sim.drivers_on("RB", 0)
    check(sim.bus(latch) == value, f"x{address} latch {latch}")


def verify_registers(s, rng, report):
    # Unknown just-powered flops must stay unknown until externally initialized.
    s.step(**drive("RSEL", 7, 5))
    s.step(READ_EN=1)
    check(all(s.v[n] == X for n in pins("RB")), "574 incorrectly initialized")
    s.step(READ_EN=0)
    words = [0] + [rng.getrandbits(32) for _ in range(31)]
    for index in range(32):
        write_reg(s, index, MASK if index == 0 else words[index])
        write_reg(s, index, words[index] ^ MASK, enable=0)
    # Every ordered pair uses two time slots and shares the same physical port.
    # Make sure each D input was captured on the rising edge by comparing
    # every register to its pre-toggle pattern before any further writes.
    for left in range(32):
        for right in range(32):
            read_reg(s, left, "A", words[left])
            read_reg(s, right, "B", words[right])
            check(s.bus("A") == words[left], "second read corrupted A")
    read_reg(s, 3, "A", words[3])
    read_reg(s, 6, "B", words[6])
    s.step(SUB=0, **drive("OP", 0, 3))
    capture_address(s, 12, 1)
    s.step(ALU_OE_N=0)
    s.drivers_on("D", 15)
    s.pulse("WCLK")
    release(s)
    words[12] = (words[3] + words[6]) & MASK
    for n in range(32):
        read_reg(s, n, "A", words[n])
    s.step(ASRC_PC=1, BSRC_IMM=1)
    for k in range(32):
        value = 1 << k
        load_pc(s, value)
        s.step(**drive("IMM", value ^ MASK))
        s.step(A_CLK=1, B_CLK=1)
        check(s.bus("A") == value and s.bus("B") == value ^ MASK, "rising-edge capture")
        load_pc(s, value ^ MASK)
        s.step(**drive("IMM", value))
        s.step(A_CLK=0, B_CLK=0)
        check(s.bus("A") == value and s.bus("B") == value ^ MASK, "falling edge or level capture")
    report["registers"] = {
        "ordered_pairs": 1024,
        "enable_and_disable_tests": 64,
        "walking_operand_edge_tests": 32,
        "writeback_x12": words[12],
        "power_on_unknown": True,
        "raw_address_change_during_strobe_cases": 64,
        "post_edge_data_change_cases": 64,
        "unintended_write_edges": 0,
        "x0_remained_zero": True,
    }


def verify_alu(s, rng, report, rounds):
    edges = [
        0,
        1,
        2,
        15,
        16,
        31,
        32,
        0x7FFFFFFF,
        0x80000000,
        0xFFFFFFFE,
        MASK,
        0x55555555,
        0xAAAAAAAA,
        0x01010101,
    ]
    cases = [(a, b) for a in edges for b in edges]
    cases += [(a, b) for a in (0x80000001, 0x7FFFFFFC) for b in range(32)]
    edge_count = len(cases)
    cases += [(rng.getrandbits(32), rng.getrandbits(32)) for _ in range(rounds)]
    observations = hashlib.sha256()
    per_op = Counter()
    # Host arithmetic is exclusively the oracle. The DUT is evaluated by pin changes.
    for a, b in cases:
        set_ab(s, a, b)
        for name, code, sub, left, arith, expect in [
            ("ADD", 0, 0, 0, 0, a + b),
            ("SUB", 0, 1, 0, 0, a - b),
            ("SLT", 2, 1, 0, 0, int(signed(a) < signed(b))),
            ("SLTU", 3, 1, 0, 0, int(a < b)),
            ("XOR", 4, 0, 0, 0, a ^ b),
            ("OR", 6, 0, 0, 0, a | b),
            ("AND", 7, 0, 0, 0, a & b),
            ("SRL", 1, 0, 0, 0, a >> (b & 31)),
            ("SRA", 1, 0, 0, 1, signed(a) >> (b & 31)),
            ("SLL", 1, 0, 1, 0, a << (b & 31)),
        ]:
            s.step(SUB=sub, LEFT=left, ARITH=arith, **drive("OP", code, 3))
            val = s.bus("RESULT")
            check(
                val == (expect & MASK), f"{name} {a:x} {b:x}: got {val:x}, wanted {expect & MASK:x}"
            )
            if name in ("ADD", "SUB"):
                check(
                    s.v["COUT"] == int(a >= b if sub else (a + b) > MASK), "carry/borrow mismatch"
                )
            per_op[name] += 1
            observations.update(val.to_bytes(4, "little"))
    s.step(**drive("OP", 5, 3))
    check(s.bus("RESULT") == 0, "reserved opcode")
    report["alu"] = {
        "edge_pairs": edge_count,
        "random_pairs": rounds,
        "checks_per_op": dict(per_op),
        "checks": sum(per_op.values()),
        "results_le_sha256": observations.hexdigest(),
    }


def verify_bus(s, rng, report, trace):
    for mask in range(16):
        data = rng.getrandbits(32) | 0x01010101
        write_bus(s, data, mask)
        release(s)
        read_bus(s, data, mask)
        release(s)
    # Two intentional overlap tests. Equal levels are still double driving.
    for data in [0, MASK]:
        write_bus(s, 0, 15)
        s.step(allow_fault=True, **drive("DB", data))
        check(s.contention == set(pins("DB")), "missed external bus conflict")
        check(all(s.v[n] == (X if data else 0) for n in pins("DB")), "resolved bus level")
        active = dict.fromkeys(pins("DB"), Z)
        s.step(**active)
        release(s)
    load_pc(s, 0x80000000)
    s.step(PC_OE_N=0)
    check(s.bus("D") == 0x80000000, "PC writeback bus")
    release(s)
    s.step(FETCH=1)
    check(s.bus("ADDR") == 0x80000000, "fetch mux")
    s.step(FETCH=0)
    check(s.bus("ADDR") == s.bus("RESULT"), "data address mux")
    read_bus(s, 0xB5368021)
    s.pulse("IR_CLK")
    release(s)
    check(s.bus("IR") == 0xB5368021, "IR capture")
    report["bus"] = {
        "byte_masks_per_direction": 16,
        "forced_double_driver_tests": 2,
        "unexpected_driver_faults": 0,
        "undriven_lanes_checked": True,
    }
    if trace is None:
        return
    boot = json.loads(trace.read_text())
    check(boot["passed"] and boot["trace"], "replay requires a passed boot with sampled beats")
    expected = (boot.get("wiring") or {}).get("netlist_sha256")
    if expected:
        check(report["netlist_sha256"] == expected, "boot used a different physical netlist")
    beats = Counter()
    for t in boot["trace"]:
        mask, data = t["byte_enable"], t["data"]
        if t["write"]:
            write_bus(s, data, mask)
            beats["store"] += 1
        else:
            read_bus(s, data, mask)
            if t["fetch"]:
                s.pulse("IR_CLK")
                check(s.bus("IR") == data, "IR mismatch")
            beats["fetch" if t["fetch"] else "load"] += 1
        release(s)
    report["trace_replay"] = {
        "beats": sum(beats.values()),
        "by_direction": dict(beats),
        "source": trace.name,
        "trace_sha256": hashlib.sha256(
            json.dumps(boot["trace"], sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        "scope": "sampled data lanes and IR capture only, no external bus device timing",
    }


def run(rounds=256, trace=None, netlist=OUT / "pin-netlist.json"):
    raw = netlist.read_bytes()
    board = json.loads(raw)
    check(board["format"] == "ttl32.pin-netlist/1", "unsupported format")
    s = Simulator(board)
    seed = 0x74157283
    rng = random.Random(seed)
    report = {
        "format": "ttl32.pin-report/1",
        "netlist_sha256": hashlib.sha256(raw).hexdigest(),
        "parts_sha256": board["parts_sha256"],
        "random_seed": seed,
        "chips": len(board["chips"]),
        "passives": len(board["passives"]),
        "by_section": dict(Counter(c["section"] for c in board["chips"])),
        "by_model": dict(Counter(c["model"] for c in board["chips"])),
        "ic_pin_count": sum(len(c["physical"]) for c in board["chips"]),
        "ideal_delta_simulation": True,
    }
    verify_registers(s, rng, report)
    verify_alu(s, rng, report, rounds)
    verify_bus(s, rng, report, trace)
    report["events"] = {
        "stimuli": s.cycles,
        "delta_steps": s.waves,
        "ic_evaluations": s.ops_run,
        "maximum_delta_steps": s.delta_max,
    }
    report["negative_tests"] = verify_faults(board)
    report["passed"] = True
    return report


def verify_faults(board):
    """Alter one physical pin per section in memory. Check that the fault is observable."""

    def observe(s, label):
        if label in ("alu", "result", "writeback"):
            set_ab(s, 15, 2)
            s.step(ALU_OE_N=0)
            return s.bus("D")
        if label == "regfile":
            write_reg(s, 1, 0x55555555)
            s.step(**drive("RSEL", 1, 5))
            s.step(READ_EN=1)
            return s.bus("RB")
        if label == "control_regs":
            read_bus(s, 0x5C0006F)
            s.pulse("IR_CLK")
            return s.bus("IR")
        if label == "bus":
            s.step(**drive("DB", 0x80808081))
            s.step(**lane_en(1))
            return s.bus("D")
        raise ValueError(label)

    records = []
    for ref, pin, replacement, expected in [
        ("U10", "CIN", "GND", 17),
        ("U142", "1A", "GND", 17),
        ("U171", "1D", "GND", 0x55555555),
        ("U319", "1D", "GND", 0x5C0006F),
        ("U335", "A1", "GND", 17),
        ("U347", "/OE", "VCC", 0x81),
    ]:
        faulty = copy.deepcopy(board)
        device = next(c for c in faulty["chips"] if c["ref"] == ref)
        label = device["section"]
        good_value = observe(Simulator(board), label)
        check(good_value == expected, f"baseline {label} invalid")
        original = device["pins"][pin]
        device["pins"][pin] = replacement
        bad_value = observe(Simulator(faulty), label)
        check(bad_value != good_value, f"insensitive test {ref}.{pin}")
        records.append(
            {
                "ref": ref,
                "section": label,
                "physical_pin": device["physical"].index(pin) + 1,
                "pin": pin,
                "original": original,
                "forced": replacement,
                "baseline": f"0x{good_value:08x}",
                "fault": f"0x{bad_value:08x}",
            }
        )
    rejected_protocols = []
    for bad_sequence, expected in [
        ([{"READ_EN": 1}, {"RSEL0": 1}], "read address changed when enabled"),
        ([{"WADDR_CLK": 1, "WCLK": 1}], "write selector sampled during strobe"),
        ([{"OE2_N": 0}, {"DIR": 1}], "direction changed before release"),
        ([{"WCLK": 1}], "uninitialized write request"),
    ]:
        s = Simulator(board)
        try:
            for change in bad_sequence:
                s.step(**change)
        except ValueError as exc:
            check(str(exc) == expected, str(exc))
            rejected_protocols.append(expected)
        else:
            raise ValueError("guard missed: " + expected)
    return {"pin_changes_detected": records, "invalid_sequences_rejected": rejected_protocols}


def main():
    parser = argparse.ArgumentParser(description="Verify the serialized TTL32 physical netlist")
    parser.add_argument("--rounds", type=int, default=1024)
    parser.add_argument("--trace", type=Path, help="CircuitCraft JSON containing sampled bus beats")
    parser.add_argument(
        "--check", action="store_true", help="compare rather than replace the checked report"
    )
    args = parser.parse_args()
    if not 1 <= args.rounds <= 100000:
        parser.error("rounds must be 1..100000")
    report = run(args.rounds, args.trace)
    result = BASE / "results/pin-report.json"
    result.parent.mkdir(exist_ok=True)
    if args.check:
        check(
            report == json.loads(result.read_text()),
            "saved pin report differs from current simulation",
        )
    else:
        result.write_text(json.dumps(report, indent=2) + "\n")
    print(
        "PASS:",
        report["chips"],
        "ICs,",
        report["alu"]["checks"],
        "operations,",
        report["registers"]["ordered_pairs"],
        "register pairs,",
        report.get("trace_replay", {}).get("beats", 0),
        "sampled Linux bus beats,",
        len(report["negative_tests"]["pin_changes_detected"]),
        "faults detected",
    )


if __name__ == "__main__":
    main()
