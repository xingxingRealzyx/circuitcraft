"""Discrete, library-bound edits to a reviewed TPS63000 test fixture."""
from dataclasses import dataclass
from itertools import combinations_with_replacement, product
import math

from check_library_passives import require
from power_sweep import CAPACITORS, stimulus

# Values in uH, uF, kohms and pF. Confirm each pin and value against the SDK.
INDUCTORS = {1.5: "C167217", 2.2: "C2683174"}
OUTPUT_CAPS = {10: "C380331", 22: "C380338", 47: "C5596752"}
RESISTORS = {10: "C25804", 22.1: "C25961", 56: "C23206", 91: "C23265",
             124: "C22788", 150: "C25755", 160: "C22813", 178: "C22823",
             511: "C23194", 887: "C246015", 900: "C407504", 1000: "C22935"}
ORIGINAL = ((887, 10), (150, 10))


def inspect_options(inspect):
    result = {}
    for element, unit, scale, table in (("L", "H", 1e-6, INDUCTORS), ("C", "F", 1e-6, OUTPUT_CAPS),
                                       ("R", "Ω", 1e3, RESISTORS), ("C", "F", 1e-12, CAPACITORS)):
        for value, pid in table.items():
            row = inspect(pid)
            part, n = row["part"], row["nominal"]
            require(part["part_id"] == n["part_id"] == pid and n["basis"] == "nominal"
                    and n["element"] == element and n["unit"] == unit and n["symbol_pins"] == ["1", "2"]
                    and part["pin_pads"] == {"1": ["1"], "2": ["2"]}
                    and math.isclose(n["value_si"], value*scale, rel_tol=1e-12),
                    f"incorrect optimizer part {pid}")
            result[pid] = dict(mpn=part["mpn"], revision=part["revision"], value_si=n["value_si"], unit=unit)
    return result


@dataclass(frozen=True)
class Design:
    uh: float
    uf: tuple
    high: tuple
    low: tuple
    pf: float

    @property
    def key(self):
        return f"l{self.uh:g}-c{sum(self.uf):g}-r{sum(self.high):g}-{sum(self.low):g}-f{self.pf:g}"

    def parts(self):
        items = dict(L1=INDUCTORS[self.uh], C2=OUTPUT_CAPS[self.uf[0]], C3=OUTPUT_CAPS[self.uf[1]])
        for index, parts in ((1, self.high), (3, self.low)):
            for i, ohms in enumerate(parts, index):
                items[f"R{i}"] = RESISTORS[ohms]
        if self.pf:
            items["C5"] = CAPACITORS[self.pf]
        return items

    def request(self, ports, model, corner, step=20, drive=0):
        # Edit the fixture only. Keep the model, chip pinout, VINA filter, load,
        # measurement intervals and correlated stresses from power_sweep.
        req = stimulus(ports, model, self.pf, *corner, step, drive)
        prefix, tail = req["netlist"].rsplit("\nV1 in 0 PWL(", 1)
        group = corner[-1]
        sense = "sense" if drive else "out"
        parts = {"C2": f"C2 out 0 {self.uf[0]*(1-.1*group):.12g}u",
                 "C3": f"C3 out 0 {self.uf[1]*(1-.1*group):.12g}u",
                 "L1": f"L1 sw1 sw2 {self.uh*(1-.2*group):.12g}u"}
        for i, nodes, values, scale in ((1, (sense, "divh", "fb"), self.high, 1+.01*group),
                                        (3, ("fb", "divl", "0"), self.low, 1-.01*group)):
            parts[f"R{i+1}"] = None
            for j, v in enumerate(values):
                ref = f"R{i+j}"
                end = nodes[-1] if j == len(values)-1 else nodes[1]
                parts[ref] = f"{ref} {nodes[j]} {end} {v*scale:.12g}k"
        lines = []
        for line in tail.splitlines():
            replacement = parts.pop(line.partition(" ")[0], line)
            if replacement is not None:
                lines.append(replacement)
        require(not parts, "incomplete editable fixture")
        req["netlist"] = prefix + "\nV1 in 0 PWL(" + "\n".join(lines) + "\n"
        return req


BASELINE = Design(2.2, (10, 10), *ORIGINAL, 0)
PREVIOUS = Design(2.2, (10, 10), *ORIGINAL, 47)


def estimates(design):
    """TI SLVS520C §8.2.2.1. The two grouped stresses are engineering assumptions."""
    high, low = sum(design.high), sum(design.low)
    vout = [.5*(1+high*(1+.01*g)/(low*(1-.01*g))) for g in (-1, 0, 1)]
    return dict(vout_v=vout, divider_ua=500/low, feedforward_target_pf=2200/high,
                output_uf=sum(design.uf), peak_stress_uh=design.uh*.8)


def allowed(design):
    e = estimates(design)
    lo, nominal, hi = e["vout_v"]
    return (e["divider_ua"] >= 1 and abs(nominal-3.3) <= .0165 and 3.201 <= lo <= hi <= 3.399
            and e["output_uf"]*.9 >= 15 and e["peak_stress_uh"] >= 1. and design.pf > 0)


def candidates():
    # Evaluate both the reviewed two-resistor arms and the simpler single parts.
    # Reject dividers before expanding the LC combinations.
    dividers = [ORIGINAL, *[((a,), (b,)) for a, b in product(RESISTORS, repeat=2)]]
    for high, low in dividers:
        if allowed(Design(2.2, (10, 10), high, low, 47)):
            for uh, uf, pf in product(INDUCTORS, combinations_with_replacement(OUTPUT_CAPS, 2), CAPACITORS):
                d = Design(uh, uf, high, low, pf)
                if d != PREVIOUS and allowed(d):
                    yield d


def seeds(options):
    """Stratify low/high divider current and try both nearby Cff and earlier winners."""
    def distance(d, uh, uf, lower, pf):
        # Multiplicative distances make the terms dimensionless.
        return sum(abs(math.log(x/y)) for x, y in ((d.uh, uh), (sum(d.uf), uf), (sum(d.low), lower),
                                                  (d.pf, pf or estimates(d)["feedforward_target_pf"])))

    # Start with increased Cout on the earlier 47 pF winner. Try a smaller
    # increase with 33 pF, a smaller L, and the TI feedforward time constant.
    targets = ((2.2, 44, 160, 47), (2.2, 32, 178, 33), (1.5, 44, 91, 47), (2.2, 44, 10, None))
    return list(dict.fromkeys(min(options, key=lambda d: (distance(d, *target), d.key)) for target in targets))


def neighbors(center, options, seen, faults):
    """One edit per axis around the best joint candidate. Bias direction by failure type."""
    axes = ("uf", "pf", "uh", "divider")
    prefer_larger = {"uf": "ripple" in faults or "excursion" in faults,
                     "pf": "peak" in faults, "uh": "ripple" in faults, "divider": "peak" not in faults}
    def values(d):
        return (sum(d.uf), d.pf, d.uh, sum(d.low))

    result = []
    origin = values(center)
    for i, axis in enumerate(axes):
        choices = []
        for d in options:
            if d in seen:
                continue
            v = values(d)
            if [k for k in range(4) if origin[k] != v[k]] != [i]:
                continue
            mismatch = (v[i] > origin[i]) != prefer_larger[axis]
            choices.append((mismatch, abs(math.log(v[i]/origin[i])), d.key, d))
        if choices:
            result.append(min(choices)[-1])
    return result
