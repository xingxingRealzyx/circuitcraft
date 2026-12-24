"""State-conditioned maximum-delay screen of a pinned HC board, in ns.

No board extraction and no invented minimum delays. All timing below is a
conditional engineering budget, including the discrete clock selection.
"""

import csv
import json
from collections import Counter, defaultdict
from functools import lru_cache

from check74 import check, fast_models
from hc_clock import CLOCK, verify_clock
from hc_compile import Netlist, Phase
from hc_fast_catalog import FAST
from pins74 import LIB, G, V, digest

WIRE = 2  # unextracted point-to-point flight-time allowance per net
RESERVE = 0.20
TABLES = [LIB / "timing74.json", LIB / "timing_hc_extra.json", CLOCK]


def choose(source, ppm, period_ns):
    divider = 2
    while source * (1 + ppm / 1e6) * period_ns > (1 - RESERVE) * 1e9 * divider:
        divider *= 2
    check(source % divider == 0, "no supported integral clock within timing budget")
    return divider


class Screen:
    def __init__(self, board, load):
        self.board = board
        self.config = verify_clock(board)
        self.net = Netlist(board)
        self.tables = {}
        for path in TABLES:
            self.tables.update(json.loads(path.read_bytes())["models"])
        self.fast = fast_models(board)
        self.tables.update({m: part["timing"] for m, part in self.fast.items()})
        self.arcs = defaultdict(list)
        self.side_inputs = {}
        self.derived_sides = {}
        self.quiet = {}
        self.regs = []
        self.launch = defaultdict(list)
        self.mem = []
        self.timing = {}
        self.strobes = set()
        self.asynchronous = set()
        self.net_pf = load["net_pf"]
        for model, spec in load["sources"].items():
            alternate = spec.get("alternate", {})
            if "max_ns" in alternate:
                self.tables[model]["alternate_load"] = alternate
        self.worst = {}
        self.conditioned = {}
        self.tests = Counter()
        self.hold = {}
        self.release = []
        self.turnaround = {}
        self.recovery = {}
        self.ports = board["ports"]["outputs"] + board["ports"]["inout"]
        for part in board["chips"]:
            self.expand(part)

    def expand(self, chip):
        p, m, ref = chip["pins"], chip["model"], chip["ref"]
        table = self.tables[m]
        check(chip["part_id"] == table["part_id"], f"unqualified timing part {ref}")
        if chip["section"] == "clock" and m not in ("74HCT244", "74ACT244"):
            return  # fixed XO and divider checked separately
        max_ns = table.get("max_ns", {})

        def pin(n):
            return ref + "." + n

        def delay(y, k):
            if m == "74HCT244":
                key = (
                    "tpd_max_ns_at_150pf" if self.net_pf.get(p[y], 0) > 50 else "tpd_max_ns_at_50pf"
                )
                return table["timing"][key]
            if self.net_pf.get(p[y], 0) > 50 and "alternate_load" in table:
                return table["alternate_load"]["max_ns"].get(k, max_ns[k])
            return max_ns[k]

        def arc(a, y, k, conditions=(), side=None):
            if p[a] in (V, G) or p[y].startswith("NC_"):
                return
            hop = pin(a) + ">" + y
            self.arcs[p[y]].append((p[a], delay(y, k) + WIRE, hop, conditions))
            if side is not None:
                controls = self.side_inputs if p[side] in self.net.states else self.derived_sides
                controls[hop] = (p[side], int(m.endswith("08")))

        def ff(i, clk, oe):
            d, q = i + "D", i + "Q"
            if p[clk] == G:
                return
            req = table["required_ns"]
            self.regs.append((p[clk], p[d], pin(d), req))
            self.strobes.add(p[clk])
            for y in [q] if m == "74HC574" else [q, "/" + q]:
                if p[y].startswith("NC_"):
                    continue
                self.launch[p[y]].append((p[clk], delay(y, "clk_q") + WIRE, pin(y), oe))
                if m == "74HC574":
                    arc("/OE", y, "enable")
                    if p["/OE"] not in (G, V):
                        self.release.append((ref, p["/OE"], max_ns["disable"]))
                else:
                    for a in ("/" + i + "CLR", "/" + i + "PRE"):
                        if p[a] not in (V, G):
                            self.asynchronous.add(p[a])
                            arc(a, y, "async_q")

        if m == "74HC74":
            for i in "12":
                ff(i, i + "CLK", G)
        elif m == "74HC574":
            for i in "12345678":
                ff(i, "CLK", p["/OE"])
        elif m in ("74HCT244", "74ACT244"):
            check(p["/OE1"] == p["/OE2"] == G, f"switched tree buffer {ref}")
            for i in range(8):
                arc(f"A{i}", f"Y{i}", "data")
        elif m in ("74HC245", "74HCT245"):
            if p["/OE"] not in (G, V):
                self.release.append((ref, p["/OE"], max_ns["disable"]))
            for a, y, d in (("A", "B", 1), ("B", "A", 0)):
                if p["DIR"] == (G if d else V):
                    continue
                for i in "12345678":
                    arc(a + i, y + i, "data", ((p["DIR"], d), (p["/OE"], 0)))
                    for control in ("DIR", "/OE"):
                        arc(control, y + i, "enable")
        elif m == "74HC283":
            for i in range(4):
                arc("CIN", f"S{i}", f"cin_s{i}")
                for ab in "AB":
                    arc(f"{ab}{i}", "COUT", "ab_cout")
                    for j in range(i + 1):
                        arc(f"{ab}{j}", f"S{i}", "ab_s")
            arc("CIN", "COUT", "cin_cout")
        elif m == "74HC138":
            for i in range(8):
                for a in ("A", "B", "C", "G1", "/G2A", "/G2B"):
                    arc(a, f"/Y{i}", "abc_y" if a in "ABC" else "enable_y")
        elif m in ("FLASH512K", "SRAM512K"):
            self.mem.append((ref, p, m))
            for pin_name in ("CE", "OE", "WE"):
                if p["/" + pin_name] not in (G, V):
                    self.release.append(
                        (ref, p["/" + pin_name], max_ns[pin_name.lower() + "_disable"])
                    )
            if m == "SRAM512K":
                self.strobes.add(p["/WE"])
            active = ((p["/CE"], 0), (p["/OE"], 0), (p["/WE"], 1))
            for i in range(8):
                for j in range(19):
                    arc(f"A{j}", f"DQ{i}", "address", active)
                for pin_name, k in (("/CE", "ce"), ("/OE", "oe")):
                    arc(pin_name, f"DQ{i}", k, active)
        elif m in ("74AC08", "74AC32", "74HC04", "74HC08", "74HC32", "74HC86", "74HC157"):
            for i in range(1, 7 if m == "74HC04" else 5):
                y = f"{i}Y"
                if m == "74HC04":
                    arc(f"{i}A", y, "a_y")
                else:
                    for j, n in enumerate("AB"):
                        cond = ((p["SEL"], j),) if m == "74HC157" else ()
                        side = (
                            f"{i}{'BA'[j]}"
                            if m in ("74HC08", "74HC32", "74AC08", "74AC32")
                            else None
                        )
                        arc(f"{i}{n}", y, "ab_y", cond, side)
                    if m == "74HC157":
                        arc("SEL", y, "sel_y")
                        arc("/G", y, "g_y")
        else:
            raise ValueError(f"no delay arcs for {ref}/{m}")

    def predecessors(self):
        """Over-approximate every transition from the pinned state register bank.

        A symbolic D may be high. Even unreachable states remain in the screen.
        Without clean one-hot Q sources, unconditional rising clocks and inactive
        async controls, retain structural timing for the entire board.
        """
        states = self.net.states
        cells = [
            (q, d, clk, clear, preset)
            for (clk, clear, preset), group in self.net.groups
            for q, d in group
            if q in states
        ]
        pred = {q: set() for q in states}
        if (
            len(states) != len(pred)
            or len(cells) != len(pred)
            or {q for q, *_ in cells} != set(pred)
        ):
            return {}
        if any(self.net.sources[q] != [("ff", q, G, False)] for q in states):
            return {}
        for state in states:
            p = Phase(self.net, state)
            possible = set()
            asserted = 0
            for q, d, clk, clear, preset in cells:
                if any(
                    p.get(clk, level) != level
                    or p.get(clear, level) != 1
                    or p.get(preset, level) != 1
                    for level in (0, 1)
                ):
                    return {}
                value = p.get(d, 0)
                if value != 0:
                    possible.add(q)
                    asserted += value == 1
            if p.errors or not possible or asserted > 1:
                return {}
            for q in possible:
                pred[q].add(state)
        return pred

    def clocks(self):
        # Only paths from CLK through combinational pins, never through Q.
        # Walk backwards from actual strobe inputs, regardless of enables.
        @lru_cache(None)
        def visit(wire):
            if wire == "CLK":
                return (WIRE, ("CLK",))
            best = (0, ())
            for src, delay, hop, _ in self.arcs.get(wire, ()):
                t, path = visit(src)
                if t and t + delay > best[0]:
                    best = (t + delay, path + (hop,))
            return best

        self.tree = {clk: visit(clk) for clk in sorted(self.strobes)}
        self.release = sorted(set(self.release))
        check(all(t for t, path in self.tree.values()), "untraced clock")
        self.edges = defaultdict(set)
        self.cases = []
        try:
            self.pred = self.predecessors()
        except ValueError:
            # Phase may not support a D cone. Do not suppress normal clock
            # and data path validation below, or assume an absent transition.
            self.pred = {}
        self.active_by_state = {}
        for state in self.net.states:
            phase = Phase(self.net, state)
            for level in (0, 1):
                active = set()
                for clk in self.tree:
                    old = phase.get(clk, level)
                    new = phase.get(clk, 1 - level)
                    if phase.and_(phase.inv(old), new):
                        self.edges[clk].add(level)
                        active.add(clk)
                self.cases.append((state, level, active))
                self.active_by_state[state, level] = active
            if phase.errors:
                self.pred = {}
        check(all(self.edges[clk] for clk in self.tree), "unreachable clock")
        self.quiet = {state: self.stable_cones(state) for state in self.pred}
        visit.cache_clear()

    def stable_cones(self, state):
        """Prove constants across the entire rising transition, including skew.

        Start with the direct Q pins that have the same value in *all*
        predecessors and the capture state. Treat each other input as X,
        even if evaluating both settled modes would produce the same result.
        An OR of the outgoing and incoming one-hot bits can dip during skew.
        Only a permanently enabled buffer, inverter, or controlling input to
        an AND/OR can carry a proof. Unrecognized drivers stay unknown.
        """
        previous = self.pred.get(state)
        if not previous:
            return set(), set()
        constant = {
            q: int(q == state)
            for q in self.net.states
            if all((q == state) == (q == old) for old in previous)
        }

        @lru_cache(None)
        def fixed(wire):
            if wire in constant:
                return constant[wire]
            if wire in (G, V):
                return int(wire == V)
            sources = self.net.sources.get(wire, ())
            if len(sources) != 1:
                return None
            kind, *args = sources[0]
            if kind == "tri":
                data, direction, active, oe = args
                if oe == G and direction == (V if active else G):
                    return fixed(data)
            elif kind in ("74HC04", "74HC08", "74AC08", "74HC32", "74AC32"):
                pins, i = args
                a = fixed(pins[i + "A"])
                if kind == "74HC04":
                    return None if a is None else 1 - a
                b = fixed(pins[i + "B"])
                control = int(kind.endswith("32"))
                if control in (a, b):
                    return control
                if a == b:
                    return a
            return None

        blocked = {
            hop for hop, (wire, passing) in self.derived_sides.items() if fixed(wire) == 1 - passing
        }
        fixed.cache_clear()
        return set(constant), blocked

    def constraints(self, state, level):
        """Return the possible preceding half-cycle strobes and blocked data arcs.

        Sampling on a rise follows a fall within this state. Sampling on a
        fall follows the rise *entering* it, enabled in a predecessor state.
        A controlling side input must persist across all such transitions.
        """
        previous = self.pred.get(state)
        if previous is None:
            return self.strobes, set()
        if not previous:
            # Without a predecessor we cannot prune a gate or infer the
            # entering rise. The fall before a rise is still in this state.
            return (self.strobes if level else self.active_by_state[state, 1]), set()
        sources = previous if level else {state}
        immediate = set().union(*(self.active_by_state[s, 1 - level] for s in sources))
        window = previous | {state}
        blocked = {
            hop
            for hop, (q, value) in self.side_inputs.items()
            if all(int(s == q) != value for s in window)
        }
        return immediate, blocked

    def measure(self, state, level, active):
        """level=0 samples the next rising edge. level=1 samples falling.

        Keep structural and mode-constrained arrivals separately. A missing
        opposite-edge strobe allows one period at most, never an unlimited
        exception. Keep this bucket distinct from live half-cycle paths.
        """
        p = Phase(self.net, state)
        p.level = level
        immediate, blocked = self.constraints(state, level)
        unchanged, derived = self.quiet.get(state, (set(), set()))
        blocked.update(derived)

        def possible(name, value):
            return p.get(name) != 1 - value

        @lru_cache(None)
        def eligible(conditions):
            return all(possible(*pair) for pair in conditions)

        @lru_cache(None)
        def arrival(wire, conditioned=False):
            best = {}
            if wire == "CLK":
                return {(e, False): (WIRE, ("CLK",)) for e in (0, 1)}
            for clk, delay, pin, oe in self.launch.get(wire, ()):
                if possible(oe, 0):
                    t, path = self.tree[clk]
                    for edge in self.edges[clk]:
                        # A state flop clocked at the entering rise cannot
                        # launch new data on a provably unchanged Q. Earlier
                        # data retains a full-period check, including the
                        # original clock tree, Q delay and uncertainty.
                        deferred = (
                            conditioned
                            and edge != level
                            and (clk not in immediate or (edge == 0 and wire in unchanged))
                        )
                        key = edge, deferred
                        if t + delay > best.get(key, (0,))[0]:
                            best[key] = (t + delay, path + (pin,))
            for src, delay, hop, conditions in self.arcs.get(wire, ()):
                if (conditioned and hop in blocked) or not eligible(conditions):
                    continue
                for key, (t, path) in arrival(src, conditioned).items():
                    if t + delay > best.get(key, (0,))[0]:
                        best[key] = (t + delay, path + (hop,))
            return best

        def sample(kind, endpoint, wire, setup, target=level):
            self.tests[kind] += 1
            # The setup before /WE assertion refers to the other edge.
            # Its state window is not the one used for this capture.
            for conditioned in (False, True) if target == level else (False,):
                for (edge, deferred), (delay, path) in arrival(wire, conditioned).items():
                    self.record(
                        kind,
                        endpoint,
                        state,
                        edge,
                        target,
                        delay,
                        setup,
                        path,
                        conditioned=conditioned,
                        deferred=deferred,
                    )

        for clk, d, sink, req in self.regs:
            if clk not in active:
                continue
            sample("register", sink, d, req["setup"])
            if (level, False) in arrival(d):
                # No minimum-delay guarantees. Assume zero contamination
                # delay and no common-path credit. A negative result is
                # unproven, not a measured hold failure.
                self.hold[sink] = {
                    "clock": clk,
                    "hold_ns": req["hold"],
                    "conservative_slack_ns": -self.tree[clk][0] - req["hold"],
                }
        # Include the gating logic from the non-clock inputs of each
        # strobe. Ignore the intended clock transition itself in this check.
        for clk in sorted(active):
            for (edge, _), (delay, path) in arrival(clk).items():
                if path != self.tree[clk][1]:
                    self.record("gate_control", clk, state, edge, level, delay, 0, path)
        for ref, control, off in self.release:
            # This bounds when a release request from an internal launch
            # could reach Z at the catalog test load. It cannot prove a
            # break-before-make interval without the other driver's tEN(min).
            key = ref + "@" + control
            for delay, _ in arrival(control).values():
                release_ns = delay + off + WIRE
                if release_ns > self.turnaround.get(key, {}).get("to_z_ns", 0):
                    self.turnaround[key] = {
                        "state": state,
                        "to_z_ns": release_ns,
                        "control_ns": delay,
                        "disable_ns": off,
                    }
        for name in self.asynchronous:
            for delay, _ in arrival(name).values():
                if delay > self.recovery.get(name, 0):
                    self.recovery[name] = delay
        for ref, pins, model in self.mem:
            if model != "SRAM512K" or pins["/WE"] not in active or not possible(pins["/CE"], 0):
                continue
            req = self.tables[model]["required_ns"]
            sample("sram_select", ref + "./CE", pins["/CE"], req["ce_to_end"])
            for i in range(19):
                a = f"A{i}"
                sample("sram_address", ref + "." + a, pins[a], req["address_to_end"])
                sample("sram_before_write", ref + "." + a, pins[a], req["address_setup"], 1 - level)
            for i in range(8):
                d = f"DQ{i}"
                sample("sram_data", ref + "." + d, pins[d], req["setup"])
        for name in self.ports:
            for delay, _ in arrival(name).values():
                if delay > self.timing.get(name, 0):
                    self.timing[name] = delay
        arrival.cache_clear()
        eligible.cache_clear()

    def record(
        self,
        kind,
        endpoint,
        state,
        edge,
        target,
        delay,
        setup,
        path,
        *,
        conditioned=False,
        deferred=False,
    ):
        bank = self.conditioned if conditioned else self.worst
        factor = 1 if edge == target or deferred else 2
        required = (delay + setup + self.uncertainty) * factor
        key = kind, endpoint
        if required > bank.get(key, {}).get("period_ns", 0):
            bank[key] = {
                "kind": kind,
                "sink": endpoint,
                "state": state,
                "launch": ("rise", "fall")[edge],
                "capture": ("rise", "fall")[target],
                "cycles": 1 / factor,
                "deferred": deferred,
                "arrival_ns": delay,
                "requirement_ns": setup,
                "period_ns": required,
                "path": path,
            }

    def evaluate(self):
        self.clocks()
        cfg = self.config
        ff = self.tables["74HC74"]
        xo = self.tables["OSC"]
        fast = 1 + cfg["tolerance_ppm"] / 1e6
        xo_ns = 1e9 / cfg["source_hz"] / fast
        div_delay = ff["max_ns"]["clk_q"] + WIRE
        # Worst difference from an arbitrarily early downstream edge.
        self.uncertainty = div_delay * (cfg["divider"].bit_length() - 1)
        xo_pulse = xo_ns * min(xo["duty_cycle_pct"][0], 100 - xo["duty_cycle_pct"][1]) / 100
        check(
            xo_pulse >= max(ff["required_ns"][k] for k in ("clock_high", "clock_low")),
            "XO pulse width",
        )
        check(
            cfg["reset_ms"] >= xo["startup_max_ms"]
            and cfg["reset_ms"] * 1e6 >= self.tables["FLASH512K"]["required_ns"]["powerup_read"],
            "short reset",
        )
        div_slack = min(
            xo_ns * 2**i - i * div_delay - div_delay - ff["required_ns"]["setup"]
            for i in range(cfg["divider"].bit_length() - 1)
        )
        check(div_slack > 0, "divider feedback setup")
        for state, level, active in self.cases:
            self.measure(state, level, active)
        writes = {p["/WE"] for _, p, m in self.mem if m == "SRAM512K"}
        for clk, (delay, path) in self.tree.items():
            width = (
                self.tables["SRAM512K"]["required_ns"]["write_pulse"]
                if clk in writes
                else max(
                    max(r["clock_high"], r["clock_low"]) for c, d, s, r in self.regs if c == clk
                )
            )
            self.record(
                "write_pulse" if clk in writes else "clock_pulse",
                clk,
                "*",
                0,
                1,
                delay,
                width,
                path,
            )
        for ref, pins, model in self.mem:
            req = self.tables[model]["required_ns"]
            self.record(
                "memory_cycle",
                ref,
                "*",
                0,
                0,
                0,
                max(req.get("write_cycle", 0), req["read_cycle"]),
                (),
            )
        period = 1e9 / cfg["cpu_hz"] / fast

        def summary(rows):
            endpoints = sorted(rows, key=lambda x: (-x["period_ns"], x["kind"], x["sink"]))
            for row in endpoints:
                row["slack_ns"] = round((period - row["period_ns"]) * row["cycles"], 2)
            need = endpoints[0]["period_ns"]
            return {
                "critical": endpoints[0],
                "period_ns": need,
                "fmax_mhz": round(1000 / need, 6),
                "recommended_divider": choose(cfg["source_hz"], cfg["tolerance_ppm"], need),
                "negative_slack": sum(x["slack_ns"] < 0 for x in endpoints),
                "endpoints": endpoints,
            }

        structural = summary(self.worst.values())
        # Never lose coverage, even for an endpoint with no sensitized data
        # arcs. Clock, gate, pulse and memory-cycle checks always use the
        # structural result, as do hold, asynchronous and bus release checks.
        refined = summary(self.conditioned.get(k, row) for k, row in self.worst.items())
        endpoints = refined["endpoints"]
        screened = {r["sink"] for r in endpoints if r["kind"] == "register"}
        excluded = Counter(d for clk, d, sink, req in self.regs if sink not in screened)
        external = {G, V, "RX"}
        if self.board.get("expansion"):
            import hc_io

            hc_io.check_ports(self.board)
            external.update(hc_io.INPUTS)
        check(set(excluded) <= external, "internal register input without timing coverage")
        tree_depth = len(cfg["levels"])
        buffer_ns = (
            self.tables["74ACT244"]["max_ns"]["data"]
            if self.fast
            else self.tables["74HCT244"]["timing"]["tpd_max_ns_at_50pf"]
        )
        tree_skew_bound_ns = tree_depth * (buffer_ns + WIRE)
        check(
            all(self.net_pf[net] <= 50 for net in self.tree if net.startswith("CT_")),
            "clock output load",
        )
        divider_pulse = min(
            xo_ns * (2**i) - (i + 1) * div_delay for i in range(cfg["divider"].bit_length() - 1)
        )
        check(
            divider_pulse >= max(ff["required_ns"]["clock_high"], ff["required_ns"]["clock_low"]),
            "divider pulse width",
        )
        return dict(
            clock=cfg,
            clock_nets=len(self.tree),
            clock_paths=self.tree,
            strobes_with_gates=sum(not name.startswith("CT_") for name in self.tree),
            async_controls=sorted(self.asynchronous),
            divider_uncertainty_ns=self.uncertainty,
            divider_setup_slack_ns=round(div_slack, 2),
            xo_min_pulse_ns=round(xo_pulse, 2),
            state_count=len(self.net.states),
            divider_min_pulse_ns=round(divider_pulse, 2),
            screened_register_inputs=len(screened),
            excluded_register_inputs=excluded,
            skew_budget_ns=tree_skew_bound_ns,
            hold_unproven=self.hold,
            release_to_z=self.turnaround,
            async_arrival_ns=dict(sorted(self.recovery.items())),
            register_inputs=len(self.regs),
            memory_packages=len(self.mem),
            packages=len(self.board["chips"]),
            io_max_ns=self.timing,
            checks=self.tests,
            reserve=RESERVE,
            state_refinement=bool(self.pred),
            state_predecessors={q: sorted(states) for q, states in self.pred.items()},
            state_strobes={
                state: {
                    "rise": sorted(self.active_by_state[state, 0]),
                    "fall": sorted(self.active_by_state[state, 1]),
                }
                for state in self.net.states
            },
            side_inputs={
                hop: {"state_q": q, "passing_value": value}
                for hop, (q, value) in self.side_inputs.items()
            },
            state_guards={
                state: {"unchanged_q": sorted(unchanged), "blocked_derived_arcs": sorted(blocked)}
                for state, (unchanged, blocked) in self.quiet.items()
            },
            structural=structural,
            **refined,
        )


def analyze(board):
    from hc_load import loads

    load = loads(board)
    screen = Screen(board, load)
    result = screen.evaluate()
    result.update(
        format="ttl32.hc-timing/1",
        physical_signoff=False,
        tables_sha256={x.name: digest(x) for x in TABLES + ([FAST] if screen.fast else [])},
        voltage_v=4.5,
        ambient_c=[0, 70],
        wire_ns=WIRE,
        loads=load,
        limitations=[
            "Stable one-hot modes only. The structural comparison includes launches from all states. It is not a physical delay guarantee.",
            "Only data setup uses predecessor and immediate-strobe constraints. Deferred opposite-edge launches retain a full-period check. A stable one-hot Q may suppress the nearest launch. AND/OR side inputs must be proven controlling over all preceding transitions with all changing sources unknown.",
            "Transitions may have skew, glitches, temporary bus contention or violations of one-hot encoding. Neither timing screen proves transient behavior.",
            "Above the largest characterized load, table delays remain placeholders, not upper bounds. No extracted wiring or measured parasitics.",
            "Hold uses zero minimum data delay, maximum clock latency and no shared-clock credit. Negative lower bounds are unproven, not measured failures.",
            "Output release uses catalog disable delays. Driver handoffs, dynamic asynchronous controls and gated-clock hazards require minimum delays and skew measurement.",
            "Reset must stay low for 5 ms after stable supply and be released away from the first oscillator edge. External synchronous RX must meet setup/hold.",
            "Digital execution checks connectivity and cycle counts, not analog or physical timing.",
        ],
    )
    if screen.fast:
        counts = Counter(chip["model"] for chip in board["chips"] if chip["model"] in screen.fast)
        logic = [chip for chip in board["chips"] if chip["section"] == "logic_distribution"]
        overloaded = load["summary"]["overloaded_by_model"]
        result["fast_logic"] = {
            "quantities": dict(sorted(counts.items())),
            "distribution_packages": len(logic),
            "distribution_channels": sum(
                chip["pins"][f"A{i}"] != G for chip in logic for i in range(8)
            ),
            "overloaded_by_model": {m: overloaded[m] for m in counts if m in overloaded},
        }
    return result


def write_timing(result, out, raw):
    import hashlib

    result["board_sha256"] = hashlib.sha256(raw).hexdigest()
    (out / "timing.md").write_text(markdown(result))
    (out / "timing.json").write_text(json.dumps(result, indent=2) + "\n")
    with (out / "paths.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=result["critical"].keys())
        writer.writeheader()
        for row in result["endpoints"]:
            writer.writerow(dict(row, path=" ".join(row["path"])))
    cfg = result["clock"]
    print(
        f"{cfg['source_hz']} Hz / {cfg['divider']} = {cfg['cpu_hz']} Hz, "
        f"max-delay estimate {result['fmax_mhz']:.4f} MHz, "
        f"{result['loads']['summary']['overloaded']} nets above base test load. No physical sign-off."
    )
    print(out / "timing.json", flush=True)


def markdown(r):
    """Short report with the assumptions next to the candidate frequency."""
    c = r["clock"]
    load = r["loads"]
    stats = load["summary"]
    critical = r["critical"]
    structural = r["structural"]
    lines = [
        "# TTL32 板载时钟与全板时序初筛",
        "",
        f"网表 SHA-256 `{r['board_sha256']}`",
        "",
        (
            f"在 4.5 V、0–70 °C 的器件表条件下，最长路径折算周期为 **{r['period_ns']} ns**，对应 **{r['fmax_mhz']:.5f} MHz**。"
            "这是稳定独热状态下的估计。最小延迟、偏斜、负载和布线尚未验证，无法据此保证实板频率。"
        ),
        "",
        (
            f"同一网表原结构初筛为 {structural['period_ns']} ns，{structural['negative_slack']} 个负余量端点。"
            f"按状态与实际时钟脚复核后有 {r['negative_slack']} 个负余量端点。"
            "仅对有证据的数据建立时间区分半拍和整拍。紧邻反相边沿不能发射时仍按一整拍检查。"
            "所有可能前驱与本状态间不变的独热 Q 不产生新数据。对可能翻转的信号按未知值传播，"
            "只有能证明 AND/OR 旁路输入持续封锁数据时，才排除相应输入路径。"
            "门控、脉宽、保持和负载检查沿用原条件。状态切换毛刺、偏斜和三态冲突仍需动态验证。"
        ),
        "",
        (
            f"晶振 {c['source_hz'] / 1e6:g} MHz，±{c['tolerance_ppm']} ppm。当前 {c['divider']} 分频，CPU 和 mtime 均为 **{c['cpu_hz']} Hz**。"
            f"仿真以电源稳定后保持复位 {c['reset_ms']} ms 为前提。复位释放需满足异步恢复时间。"
        ),
        "",
        (
            f"全板 {r['packages']} 个器件封装，{r['state_count']} 个控制状态，{r['memory_packages']} 片存储器，"
            f"{r['clock_nets']} 条时钟或写脉冲网。{r['register_inputs']} 个有效时钟下的 D 端中，"
            f"{r['screened_register_inputs']} 个有内部路径，其余接固定电平或外部输入，详见 `excluded_register_inputs`。"
        ),
        "",
    ]
    if not r["state_refinement"]:
        lines += ["本次无法确认状态转移或时钟条件，所有端点保留原结构初筛结果。", ""]
    if "fast_logic" in r:
        fast = r["fast_logic"]
        counts = "、".join(f"{v} 片 {k}" for k, v in fast["quantities"].items())
        lines += [
            (
                f"R14 高速器件共 {counts}。其中 {fast['distribution_packages']} 片 ACT244 用于逻辑分配，"
                f"使用 {fast['distribution_channels']} 路，已计入路径。超过 50 pF 的高速器件输出网数按型号合计为 {sum(fast['overloaded_by_model'].values())}。"
            ),
            "AC/ACT 输入负载按每脚 10 pF 估算。延迟表采用 50 pF 负载、输入上升和下降时间不超过 2.5 ns 的测试条件，实际输入边沿仍需核实。",
            "",
        ]
    lines += [
        "## 分频选择",
        "",
        f"逐级分频到满足 {r['reserve']:.0%} 频率余量。表中余量按最快晶振计算，未扣除预留比例。负值表示未满足所用路径模型。",
        "",
    ]
    if r.get("trials"):
        lines += [
            "| 分频 | CPU（MHz） | 最长路径余量（ns） | 负余量端点数 | 通过预留要求 |",
            "|---:|---:|---:|---:|:---:|",
        ]
        for t in r["trials"]:
            lines.append(
                f"| {t['divider']} | {t['cpu_hz'] / 1e6:g} | {t['slack_ns']} | {t['violations']} | {'是' if t['meets_budget'] else '否'} |"
            )
    lines += [
        "",
        "## 最长路径与未闭合项",
        "",
        (
            f"- 状态 `{critical['state']}`，{critical['launch']} → {critical['capture']}，"
            f"按 {critical['cycles']:g} 个周期检查，终点 `{critical['sink']}`（{critical['kind']}）。"
            f"到达时间 {critical['arrival_ns']} ns，端点要求 {critical['requirement_ns']} ns，分频延迟差按 {r['divider_uncertainty_ns']} ns 计。"
            f"每段连线预留 {r['wire_ns']} ns，捕获时钟按最早到达估算。跨状态发射可能包含实际有多个周期的路径。"
        ),
        (
            f"- 分配树各层使用 {c['levels']} 个缓冲通道，末端共 {c['sinks']} 个输入脚。缓冲树全延迟预算 {r['skew_budget_ns']} ns。"
            f"没有实测偏斜，按最小数据延迟取零且不抵消公共路径，{len(r['hold_unproven'])} 个端点的保持余量尚未证明。"
        ),
        (
            f"- {stats['nets']} 条信号网中 {stats['overloaded']} 条超过基础负载表，{stats['above_largest']} 条超过已收录的最大表值。"
            f"最大估算为 `{stats['max_net']}` 的 {stats['max_pf']} pF。{stats['unknown_nets']} 条含估计电容或外部端口。"
            "超范围时沿用最重一档可用延迟做筛查，缺少上界保证。"
        ),
        "- 晶振到首级的布线与焊盘合计预算 5 pF，其余网预留 10 pF。请结合实际布线复核。",
        "- `release_to_z` 按手册测试条件列出关闭驱动的时间预算。三态交接、动态异步控制与门控时钟毛刺均需进一步测量。",
    ]
    for model, m in load["memory_buses"].items():
        lines.append(
            f"- {model} 共 {m['nets']} 条数据网，最高 {m['max_load_pf']} pF，读取测试条件 {m['access_limit_pf']} pF，{m['access_overloaded']} 条超过该条件。"
        )
    lines += [
        "",
        (
            "逐端点时序见 [paths.csv](paths.csv)，原结构端点 `structural`、状态前驱 `state_predecessors`、"
            "各状态时钟 `state_strobes`、门输入条件 `side_inputs`、不变状态与阻断引脚 `state_guards`、负载和假设见 [timing.json](timing.json)。"
        ),
        "",
        "### 最长路径引脚顺序",
        "",
        " → ".join(f"`{hop}`" for hop in critical["path"]),
        "",
    ]
    return "\n".join(lines)
