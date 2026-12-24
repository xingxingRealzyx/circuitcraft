"""Compile a settled 74HC clocked netlist to a two-level native evaluator.

Specialize the combinational cones on each legal one-hot state, then
evaluate the D inputs on each clock edge in parallel. State transitions
come from the physical D pins. There is no RV32 decoder or guest CPU here.
"""

from collections import defaultdict

from check74 import FAST_LOGIC, check, fast_models, pins


class Netlist:
    def __init__(self, board):
        fast_models(board)
        self.board = board
        self.states = board["states"]
        self.sources = defaultdict(list)
        self.seq = defaultdict(list)
        self.mem = []
        self.flash = []
        self.adders = {}
        self.bits = {}
        self.packages = {}
        self.weak = {p["pins"]["1"] for p in board["passives"] if p["section"] == "weak_low"}
        if "clock" in board:
            from hc_clock import verify_clock

            verify_clock(board)
        for part in board["chips"]:
            # A free-running verified divider has exactly one CPU edge pair
            # per N oscillator periods. Keep all downstream gates in the DAG.
            if (
                "clock" in board
                and part["section"] == "clock"
                and part["model"] in ("OSC", "74HC74")
            ):
                continue
            self.attach(part)
        self.groups = []
        for controls, cells in self.seq.items():
            for i in range(0, len(cells), 32):
                group = cells[i : i + 32]
                for j, (name, _) in enumerate(group):
                    self.bits[name] = (len(self.groups), j)
                self.groups.append((controls, group))

    def attach(self, part):
        p, m, ref = part["pins"], part["model"], part["ref"]
        self.packages[ref] = part

        def add(name, kind, *args):
            self.sources[p[name]].append((kind, *args))

        def ff(q, d, clk, reset="VCC", preset="VCC", en="GND", nq=None):
            key = ref + "." + q
            if p[q] in self.states:
                key = p[q]
            self.seq[clk, reset, preset].append((key, p[d]))
            add(q, "ff", key, en, False)
            if nq:
                add(nq, "ff", key, "GND", True)

        if m == "74HC74":
            for i in "12":
                ff(
                    i + "Q",
                    i + "D",
                    p[i + "CLK"],
                    p["/" + i + "CLR"],
                    p["/" + i + "PRE"],
                    nq="/" + i + "Q",
                )
        elif m == "74HC574":
            for i in "12345678":
                ff(i + "Q", i + "D", p["CLK"], en=p["/OE"])
        elif m in ("74HC245", "74HCT245"):
            for i in "12345678":
                for a, b, dir in [("A", "B", 1), ("B", "A", 0)]:
                    if p["DIR"] != ("GND" if dir else "VCC"):
                        add(b + i, "tri", p[a + i], p["DIR"], dir, p["/OE"])
        elif FAST_LOGIC.get(m, m) == "74HCT244":
            for i in range(8):
                add(f"Y{i}", "tri", p[f"A{i}"], "VCC", 1, p["/OE1" if i < 4 else "/OE2"])
        elif m == "74HC283":
            self.adders[p["COUT"]] = p
            for i, out in enumerate(pins("S", 4) + ["COUT"]):
                add(out, "sum", p, i)
        elif m == "74HC138":
            for i, name in enumerate(pins("/Y", 8)):
                add(name, "decode", p, i)
        elif m in ("SRAM512K", "FLASH512K"):
            arr = self.mem if m == "SRAM512K" else self.flash
            idx = len(arr)
            arr.append(part)
            for i, name in enumerate(pins("DQ", 8)):
                add(name, "mem", p, idx, i, m == "FLASH512K")
        else:
            for i in range(1, 7 if m == "74HC04" else 5):
                add(f"{i}Y", m, p, str(i))


class Phase:
    """Hash-consed bit expressions, with common subexpressions shared across packages."""

    def __init__(self, net, state):
        self.net = net
        self.state = state
        self.nodes = [("lit", 0), ("lit", 1)]
        self.cache = {}
        self.errors = set()
        self.settle = {}
        self.paths = set()
        self.level = 1
        self.start = {k: int(k == state) for k in net.states}
        self.start.update(GND=0, VCC=1, RESET_N=1, RX=self.node("rx"))
        # Small timing subgraphs may have no physical connector list.
        self.expansion = getattr(net, "board", {}).get("expansion", False)
        if self.expansion:
            from hc_io import INPUTS

            self.start.update({pin: self.node("pad", pin) for pin in INPUTS})

    def node(self, *entry):
        if entry not in self.cache:
            self.cache[entry] = len(self.nodes)
            self.nodes.append(entry)
        return self.cache[entry]

    def inv(self, a):
        if a <= 1:
            return 1 - a
        op = self.nodes[a]
        return op[1] if op[0] == "!" else self.node("!", a)

    def and_(self, a, b):
        if a == 0 or b == 0:
            return 0
        if a == 1 or a == b:
            return b
        if b == 1:
            return a
        if self.inv(a) == b:
            return 0
        return self.node("&", min(a, b), max(a, b))

    def or_(self, a, b):
        if a == 1 or b == 1:
            return 1
        if a == 0 or a == b:
            return b
        if b == 0:
            return a
        if self.inv(a) == b:
            return 1
        return self.node("|", min(a, b), max(a, b))

    def xor(self, a, b):
        if a == b:
            return 0
        if a == 0 or b == 0:
            return a + b
        if a == 1:
            return self.inv(b)
        if b == 1:
            return self.inv(a)
        return self.node("^", min(a, b), max(a, b))

    def mux(self, sel, low, high):
        if sel == 0 or low == high:
            return low
        if sel == 1:
            return high
        if high == 0:
            return self.and_(self.inv(sel), low)
        if low == 0:
            return self.and_(sel, high)
        if high == 1:
            return self.or_(sel, low)
        if low == 1:
            return self.or_(self.inv(sel), high)
        return self.node("mux", sel, low, high)

    def pack(self, bits):
        if all(b <= 1 for b in bits):
            value = sum(b << i for i, b in enumerate(bits))
            return value if value <= 1 else self.node("lit", value)
        return self.node("pack", *bits)

    def bit(self, x, i):
        if x <= 1:
            return x if not i else 0
        return self.node("bit", x, i)

    def ff(self, name):
        if name in self.start:
            return self.start[name]
        group, j = self.net.bits[name]
        return self.bit(self.node("q", group), j)

    def bus(self, names, level=None):
        return self.pack([self.get(n, level) for n in names])

    def led_word(self, row):
        """Resolve physical LED outputs, including their enable and bit order."""
        check(len(row["nets"]) == 32, "LED rows must contain 32 signals")
        bits = [self.get(net) for net in row["nets"]]
        # A bank of always-enabled 574 outputs often matches one whole Q
        # group. Reuse it only when every physical output is in that order.
        first = self.nodes[bits[0]]
        if first[0] == "bit" and self.nodes[first[1]][0] == "q":
            if all(self.nodes[b] == ("bit", first[1], i) for i, b in enumerate(bits)):
                return first[1]
        return self.pack(bits)

    def get(self, name, level=None):
        if name in self.start:
            return self.start[name]
        level = self.level if level is None else level
        if name == "CLK":
            return level
        key = name, level
        if key in self.settle:
            return self.settle[key]
        if key in self.paths:
            raise ValueError(f"combinational loop at {name} in {self.state}")
        self.paths.add(key)
        enables = []
        value = 0
        for source in self.net.sources[name]:
            en, y = self.expr(source, level)
            if en:
                enables.append(en)
                value = self.or_(value, self.and_(en, y))
        if not enables and name not in self.net.weak:
            raise ValueError(f"{name} has no driver in {self.state}")
        if len(enables) > 1:
            self.errors.add(tuple(enables))
        self.paths.remove(key)
        self.settle[key] = value
        return value

    def expr(self, source, level):
        kind, *args = source
        kind = FAST_LOGIC.get(kind, kind)

        def w(n):
            return self.get(n, level)

        if kind == "ff":
            key, oe, invert = args
            en = self.inv(w(oe))
            return en, self.inv(self.ff(key)) if invert else self.ff(key)
        if kind == "tri":
            a, dir_pin, dir, oe = args
            en = self.inv(w(oe))
            if en:
                en = self.and_(en, w(dir_pin) if dir else self.inv(w(dir_pin)))
            return en, w(a) if en else 0
        if kind == "mem":
            p, idx, i, flash = args
            en = self.inv(w(p["/OE"]))
            if en:
                en = self.and_(en, self.inv(w(p["/CE"])))
            if en:
                en = self.and_(en, w(p["/WE"]))
            if not en:
                return 0, 0
            address = self.bus([p[n] for n in pins("A", 19)], level)
            read = self.node("read", en, idx, address, flash)
            return en, self.bit(read, i)
        p, i = args
        if kind == "sum":
            # Fuse only chains connected by physical CIN/COUT nets.
            chain = [p]
            while chain[0]["CIN"] in self.net.adders and len(chain) < 16:
                chain.insert(0, self.net.adders[chain[0]["CIN"]])
            x, y = (self.pack([w(d[n]) for d in chain for n in pins(side, 4)]) for side in "AB")
            carry = w(chain[0]["CIN"])
            return 1, self.bit(self.node("add", x, y, carry), i + 4 * (len(chain) - 1))
        if kind == "decode":
            hit = w(p["G1"])
            for n in ("/G2A", "/G2B"):
                if hit:
                    hit = self.and_(hit, self.inv(w(p[n])))
            for j, n in enumerate("ABC"):
                if hit:
                    hit = self.and_(hit, self.xor(w(p[n]), 1 - ((i >> j) & 1)))
            return 1, self.inv(hit)
        if kind == "74HC157":
            if w(p["/G"]) != 0:
                raise ValueError("dynamic 157 disable unsupported")
            sel = w(p["SEL"])
            if sel < 2:
                return 1, w(p[i + ("B" if sel else "A")])
            return 1, self.mux(sel, w(p[i + "A"]), w(p[i + "B"]))
        a = w(p[i + "A"])
        if kind == "74HC04":
            return 1, self.inv(a)
        if kind == "74HC08" and not a:
            return 1, 0
        if kind == "74HC32" and a == 1:
            return 1, 1
        b = w(p[i + "B"])
        fn = {"74HC08": self.and_, "74HC32": self.or_, "74HC86": self.xor}[kind]
        return 1, fn(a, b)

    def evaluate(self, level):
        # Each call starts after the previous transition has settled. Capture
        # the entire D bank before committing any Q. Async resets, including
        # CSR event latches, take precedence on the incoming edge.
        self.level = level
        self.next = []
        self.write = []
        self.change = []
        self.observe = []
        changes = {}
        for index, ((clk, clr, pre), group) in enumerate(self.net.groups):
            old = self.get(clk, level)
            new = self.get(clk, 1 - level)
            edge = self.and_(self.inv(old), new)
            clear = self.inv(self.get(clr, 1 - level))
            preset = self.inv(self.get(pre, 1 - level))
            if not (clear or preset or edge):
                continue
            if any(q in self.net.states for q, d in group):
                check(not level and edge == 1 and not (clear or preset), "unclocked state")
                for name, d in group:
                    check(name in self.net.states, "mixed state registers")
                    u = self.get(d)
                    if u:
                        self.next.append((u, self.net.states.index(name)))
            else:
                if edge:
                    changes[index] = self.bus([d for q, d in group])
                self.change.append((index, edge, clear, preset, changes.get(index, 0), len(group)))
        if not level:
            for i, part in enumerate(self.net.mem):
                p = part["pins"]
                we = self.inv(self.get(p["/WE"]))
                if not we:
                    continue
                en = self.and_(we, self.inv(self.get(p["/CE"])))
                if not en:
                    continue
                check(self.get(p["/WE"], 1) == 1, "write strobe must end on rising CLK")
                check(self.get(p["/OE"]) == 1, "SRAM read during write")
                self.write.append(
                    (
                        en,
                        i,
                        self.bus([p[n] for n in pins("A", 19)]),
                        self.bus([p[n] for n in pins("DQ", 8)]),
                    )
                )
        if level:
            p = self.net.board["probes"]
            self.drop = self.get(p["irq"]) if self.state == "S_PREFETCH" else 0
            if self.state in ("S_PREFETCH", "S_FETCH_DATA", "S_W0", "S_W1", "S_R0", "S_R1"):
                self.observe = [
                    self.bus(p["address"]),
                    self.bus(p["lanes"]),
                    self.bus(pins("DB")),
                    self.get(p["fetch"]),
                    self.get(p["write"]),
                ]
        self.commit = (
            [(self.bus(pins("PC")), self.bus(pins("IR")))]
            if (level and self.state in ("S_RETIRE", "S_TRAP", "S_UNHANDLED"))
            else []
        )
        if level and self.state == "S_TRAP":
            self.fault = (self.bus(self.net.board["probes"]["cause"]), self.bus(pins("TVAL_Q")))
        else:
            self.fault = None
        # Observe the actual write strobe, including conditional load completion.
        self.write_enable = self.get("WCLK", 0) if level else 0
        if self.write_enable:
            self.wb = (self.bus(pins("WA", 5)), self.bus(pins("D")))
        else:
            self.wb = None
        if level and self.state == "S_STOP":
            self.power = (self.get("POWER_OFF"), self.get("REBOOT"))
        else:
            self.power = None
        if level:
            self.tx = (self.get("TX"), self.get(self.net.board["probes"]["rx_ready"]))

    def emit(self, level):
        self.evaluate(level)
        leds = self.net.board.get("leds")
        snapshot = []
        if leds and level and (self.observe or self.power or self.state in ("S_OPA", "S_WB")):
            snapshot = [self.led_word(row) for row in leds["rows"]]
        lines = []
        emitted = {0: "0u", 1: "1u"}

        def render(i):
            if i in emitted:
                return emitted[i]
            op, *a = self.nodes[i]

            def x(k):
                return render(a[k])

            if op == "q":
                return f"q[{a[0]}]"
            if op == "pad":
                return {
                    "SPI_MISO": "sd_card.miso",
                    "I2C_SCL_IN": "true",
                    "I2C_SDA_IN": "true",
                    "PS2_CLK": "keyboard.clk",
                    "PS2_DATA": "keyboard.data",
                }[a[0]]
            if op == "rx":
                return "uart.rx"
            if op == "lit":
                return str(a[0]) + "ull"
            if op == "bit":
                expr = f"(({x(0)}>>{a[1]})&1u)"
            elif op == "pack":
                expr = (
                    " | ".join(f"(uint64_t({render(bit)})<<{k})" for k, bit in enumerate(a) if bit)
                    or "0"
                )
            elif op == "read":
                name = "flash" if a[3] else "sram"
                expr = f"({x(0)} ? {name}.get({a[1]},{x(2)}) : 0u)"
            elif op == "add":
                expr = f"(__uint128_t({x(0)})+{x(1)}+{x(2)})"
            elif op == "!":
                expr = f"!{x(0)}"
            elif op == "mux":
                expr = f"({x(0)} ? {x(2)} : {x(1)})"
            elif op in ("&", "|", "^"):
                expr = f"({x(0)}{op}{x(1)})"
            else:
                raise ValueError(op)
            var = "v" + str(i)
            lines.append(f"const auto {var}={expr};")
            emitted[i] = var
            return var

        actions = []
        for e in sorted(self.errors):
            vals = [render(x) for x in e]
            actions.append("if((" + " + ".join(vals) + ')>1) fail("two active drivers");')
        if self.observe:
            action = "observe(" + ",".join(map(render, self.observe)) + ");"
            if self.state == "S_PREFETCH":
                actions.append(
                    f"++prefetches; if ({render(self.drop)}) ++discarded; else " + action
                )
            else:
                actions.append(action)
        if self.wb:
            actions.append(
                f"if ({render(self.write_enable)}) log_wb(" + ",".join(map(render, self.wb)) + ");"
            )
        if self.commit:
            pc, ir = map(render, self.commit[0])
            if self.fault:
                cause, value = map(render, self.fault)
                actions.append(f"trap({pc},{ir},{cause},{value});")
            if self.state == "S_RETIRE":
                actions.append(f"retire({pc},{ir});")
            if self.state == "S_UNHANDLED":
                actions.append('fail("unhandled trap");')
        if self.power:
            actions.append("stop(" + ",".join(map(render, self.power)) + ");")
        if level:
            actions.append("uart.tick(" + ",".join(map(render, self.tx)) + ",clocks);")
        if self.expansion:
            if level:
                signals = [self.get(name) for name in ("SD_CS_N", "SPI_SCK", "SPI_MOSI")]
                actions.append("sd_card.tick(" + ",".join(map(render, signals)) + ");")
                actions.append("keyboard.advance(clocks);")
            else:
                from hc_io import VIDEO

                actions.append(f"pixel_enable({render(self.get('VGA_EN'))});")
                actions.append(
                    f"if ({render(self.get('VGA_WR'))}) pixel_write({render(self.bus(VIDEO[:16]))});"
                )
        if self.next:
            if len(self.next) == 1 and self.next[0][0] == 1:
                actions.append("state=" + str(self.next[0][1]) + ";")
            else:
                ts = [render(cond) for cond, to in self.next]
                actions.append("if((" + " + ".join(ts) + ')!=1) fail("one-hot");')
                for t, (_, to) in zip(ts, self.next):
                    actions.append(f"if({t}) state={to};")
        elif not level:
            raise ValueError(f"no transition from {self.state}")
        for enable, i, addr, data in self.write:
            actions.append(f"if({render(enable)}) sram.set({i},{render(addr)},{render(data)});")
        for idx, en, clr, pre, value, width in self.change:
            if en:
                # Read through a temporary even for direct Q -> D wiring.
                lines.append(f"const auto next{idx}={render(value)};")
                actions.append(f"if({render(en)}) q[{idx}]=next{idx};")
            if clr:
                actions.append(f"if({render(clr)}) q[{idx}]=0;")
            if pre:
                actions.append(f"if({render(pre)}) q[{idx}]={(1 << width) - 1}u;")
        if snapshot:
            # Evaluate LED-only expressions inside the guard, after emitting
            # shared combinational logic but BEFORE any active edge or UART tick.
            if self.observe:
                guard = f"{render(self.observe[1])} && !{render(self.drop)} && led_bus.due(16)"
            else:
                guard = {
                    "S_OPA": "led_operands.due(2)",
                    "S_WB": "led_writeback.due(2)",
                    "S_STOP": "retired != 0",
                }[self.state]
            lines.append(f"if ({guard}) {{")
            words = ",".join(f"uint32_t({render(node)})" for node in snapshot)
            lines.append(f"const uint32_t leds[] = {{{words}}};")
            lines.append(f'capture_leds("{self.state}", leds);')
            lines.append("}")
        return lines + actions


def generate(board):
    net = Netlist(board)
    check(len(net.mem) == 128 and len(net.flash) == 8, "wrong memory geometry")
    check(len(set(net.states)) == len(net.states), "duplicate state net")
    init = []
    reset_state = None
    rst = Phase(net, "S_RESET")
    rst.start["RESET_N"] = 0
    rst.level = 0
    for idx, ((clk, clr, pre), group) in enumerate(net.groups):
        clear, preset = rst.get(clr), rst.get(pre)
        if any(q in net.states for q, d in group):
            if preset == 0:
                check(reset_state is None and len(group) == 1, "ambiguous reset")
                reset_state = net.states.index(group[0][0])
            else:
                check(clear == 0, "missing state reset")
        if preset == 0:
            init.append(f"q[{idx}]={(1 << len(group)) - 1}u;")
        if clear == 0:
            init.append(f"q[{idx}]=0;")
    check(reset_state is not None, "no reset vector")
    out = [
        f"uint32_t q[{len(net.groups)}]={{}}; int state={reset_state};",
        "void reset_pins(){",
        *init,
        "}",
    ]
    for j, s in enumerate(net.states):
        high = Phase(net, s)
        low = Phase(net, s)
        a, b = high.emit(1), low.emit(0)
        out.extend([f"static void step{j}(){{", "{", *a, "}", "{", *b, "}", "}"])
    out.extend(
        [
            "void step(){",
            "static void (*const funcs[])()={"
            + ",".join("step" + str(i) for i in range(len(net.states)))
            + "};",
            "funcs[state]();",
            "}",
        ]
    )
    return "\n".join(out)
