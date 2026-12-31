"""Local Rev A passive fixture extraction. Never put project text in SPICE."""
from collections import Counter, defaultdict
import math

from check_library_passives import published, require, UNITS


def inventory_row(part, result, fitted, model_key):
    """Model identity, simulator catalog eligibility and assembly are distinct."""
    kind = part["symbol_kind"]
    row = dict(fitted=fitted, part_id=part["part_id"], kind=kind, model_key=model_key,
               value=("" if fitted else "DNP ")+part["value"],
               reviewed_spice=any(e["kind"] == "spice" and e["review"]["status"] == "reviewed"
                                  for e in result["entries"]))
    m = result.get("nominal")
    if kind in UNITS:
        element, value = published(part)
        require(m and m["part_id"] == row["part_id"] and m["basis"] == "nominal"
                and m["element"] == element and m["unit"] == UNITS[kind][1]
                and m["symbol_pins"] == ["1", "2"] and set(part["pin_names"]) == {"1", "2"}
                and type(m["value_si"]) in (int, float)
                and math.isclose(m["value_si"], value, rel_tol=1e-12), "inconsistent SDK nominal")
        row.update(element=element, value_si=m["value_si"])
    else:
        require(m is None, "unsupported SDK element")
    row["scope"] = "dnp" if not fitted else row.get("element", "not_simulated")
    return row


def extract_network(links, rows):
    """Merge ideal 0 ohm straps. Keep original net labels only in the private map."""
    branches, jumpers = {}, {}
    nodes = set()
    for ref, row in sorted(rows.items()):
        if not row["fitted"] or "element" not in row:
            continue
        a, b = links[ref+".1"], links[ref+".2"]
        require(a != b, "shorted passive")
        nodes.update((a, b))
        if row["element"] == "jumper":
            jumpers[ref] = [a, b]
        else:
            branches[ref] = [a, b]
    require("GND" in nodes, "no ground return")
    alias = {n: n for n in nodes}
    for a, b in jumpers.values():
        keep, drop = sorted((alias[a], alias[b]), key=lambda n: (n != "GND", n))
        require(keep != drop, "redundant jumper loop")
        alias = {n: keep if group == drop else group for n, group in alias.items()}
    for ref, (a, b) in branches.items():
        require(alias[a] != alias[b], "jumper bypasses fitted passive")
        branches[ref] = [alias[a], alias[b]]
    return branches, jumpers, alias


def ac_fixture(branches, rows, execute):
    """Port-clamped excitation gives an independent exact prediction at every branch."""
    ports = sorted({net for pair in branches.values() for net in pair} - {"GND"})
    nodes = {net: "n"+str(i) for i, net in enumerate(ports, 1)}
    nodes["GND"] = "0"
    drive = {net: i*.001 for i, net in enumerate(ports, 1)}
    drive["GND"] = 0.
    deck = ["Clamped passive network, laboratory stimulus"]
    for net in ports:
        deck.append(f"V{nodes[net]} {nodes[net]} 0 AC {drive[net]:.17g}")
    names = {}
    for i, (ref, (a, b)) in enumerate(branches.items(), 1):
        row = rows[ref]
        name = names[ref] = row["element"]+str(i)
        deck.append(f"{name} {nodes[a]} {nodes[b]} {row['value_si']:.17g}")
    deck.extend([".ac dec 4 10k 10meg", ".end", ""])
    result = execute("passives", "solve", "\n".join(deck))
    ac, = result["analyses"]
    freq = ac["frequency_hz"]
    require(ac["kind"] == "ac" and len(freq) == 13 and
            all(math.isclose(f, 1e4*10**(i/4), rel_tol=1e-12) for i, f in enumerate(freq)),
            "wrong passive AC grid")
    volts, currents = ac["voltages_v"], ac["currents_a"]
    require(set(volts) == set(nodes.values())-{"0"}
            and set(currents) == set(names.values()) | {"V"+nodes[n] for n in ports}
            and all(len(c) == len(freq) for c in (*volts.values(), *currents.values())),
            "incomplete passive result")
    worst, kcl = 0., 0.
    for i, f in enumerate(freq):
        leaving = defaultdict(complex)
        jw = 2j*math.pi*f
        for ref, (a, b) in branches.items():
            row = rows[ref]
            value = row["value_si"]
            y = {"R": 1/value, "C": jw*value, "L": 1/(jw*value)}[row["element"]]
            expected = y*(drive[a]-drive[b])
            error = abs(complex(*currents[names[ref]][i])-expected)/abs(expected)
            require(error < 1e-8, "passive current mismatch")
            worst = max(worst, error)
            leaving[a] += expected
            leaving[b] -= expected
        for net in ports:
            name = nodes[net]
            require(abs(complex(*volts[name][i])-drive[net]) < 1e-12, "wrong AC stimulus")
            residual = abs(complex(*currents["V"+name][i])+leaving[net])
            require(residual < 1e-12+abs(leaving[net])*1e-8, "port current mismatch")
            kcl = max(kcl, residual)
    return dict(ports=nodes, names=names, branch_count=len(branches), points=len(freq),
                max_relative_error=worst, max_port_residual_a=kcl, matrix=result["matrix"])


def banks(branches, rows):
    """Group directly grounded capacitors only, after merging the fitted jumpers."""
    groups = defaultdict(list)
    for ref, (a, b) in branches.items():
        if rows[ref]["element"] == "C" and "GND" in (a, b):
            groups[b if a == "GND" else a].append(ref)
    return {net: group for net, group in groups.items() if len(group) >= 2
            and math.fsum(rows[r]["value_si"] for r in group) >= 1e-6}


def load_step(groups, rows, execute):
    """Start at 1 V and draw 1 mA for 20 us with linear 1 us edges."""
    require(groups, "no decoupling banks")
    deck = ["Isolated capacitor banks", "Vbias bias 0 1"]
    selected = {}
    for i, (net, refs) in enumerate(sorted(groups.items()), 1):
        node = "n"+str(i)
        deck.extend([f"R{i} bias {node} 100meg",
                     f"I{i} {node} 0 PWL(0 0 1u 1m 21u 1m 22u 0)"])
        for j, ref in enumerate(refs):
            deck.append(f"C{i}_{j} {node} 0 {rows[ref]['value_si']:.17g}")
        selected[net] = dict(node=node, refs=refs, farads=math.fsum(rows[r]["value_si"] for r in refs))
    deck.extend([".tran 100n 24u", ".end", ""])
    trace, = execute("banks", "solve", "\n".join(deck))["analyses"]
    time = trace["time_s"]
    require(trace["kind"] == "tran" and len(time) == 241 and
            all(abs(t-i*1e-7) < 1e-15 for i, t in enumerate(time)), "wrong capacitor trace grid")
    for bank in selected.values():
        samples = trace["voltages_v"][bank["node"]]
        c = bank["farads"]
        require(len(samples) == len(time), "missing bank samples")
        # The 100 MΩ bias return fixes DC. Its contribution is bounded by
        # peak displacement times elapsed / RC, even after the pulse.
        peak = 21e-9/c
        error = 0.
        for t, voltage in zip(time, samples):
            u = t*1e6
            q_nc = .5*u*u if u <= 1 else u-.5 if u <= 21 else 21-.5*max(0., 22-u)**2
            diff = abs(voltage-(1-q_nc*1e-9/c))
            require(diff < 1e-9+peak*t/(1e8*c), "load step voltage mismatch")
            error = max(error, diff)
        bank.update(peak_drop_v=1-min(samples), max_error_v=error)
    return selected


def filters(branches, rows, groups, execute):
    """Open-loop passive transfer from the switch nodes to the output and FB."""
    stages = [("BUCK_SW", "3V3", "BUCK_FB", "L1", "R12", "R13", None),
              ("HP_SW", "HP_CORE", "HP_FB", "L2", "R14", "R15", "C52")]
    deck = ["Output filters, AC 1 V through 200 mohm", "Vin in 0 AC 1"]
    for i, (sw, out, fb, ind, top, low, lead) in enumerate(stages):
        require(branches[ind] == [sw, out] and branches[top] == [out, fb] and branches[low] == [fb, "GND"]
                and (not lead or branches[lead] == [out, fb]), "changed feedback or filter topology")
        deck.append(f"Rsource{i} in {sw} .2")
        for ref in [ind, top, low, *groups[out]] + ([lead] if lead else []):
            a, b = ["0" if n == "GND" else n for n in branches[ref]]
            require(a in (sw, out, fb, "0") and b in (sw, out, fb, "0"), "unexpected filter node")
            # All names are fixed constants or generated from an integer index.
            deck.append(f"{rows[ref]['element']}f{len(deck)} {a} {b} {rows[ref]['value_si']:.17g}")
    deck.extend([".ac dec 20 100 1meg", ".end", ""])
    ac, = execute("filters", "solve", "\n".join(deck))["analyses"]
    freq = ac["frequency_hz"]
    require(ac["kind"] == "ac" and len(freq) == 81 and
            all(math.isclose(f, 100*10**(i/20), rel_tol=1e-12) for i, f in enumerate(freq)),
            "wrong filter frequency grid")
    results = {}
    for sw, out, fb, ind, top, low, lead in stages:
        values = ac["voltages_v"]
        require(all(len(values[n]) == len(freq) for n in (out, fb)), "incomplete filter response")
        capacitance = math.fsum(rows[r]["value_si"] for r in groups[out])
        l, a, b = [rows[r]["value_si"] for r in (ind, top, low)]
        c = rows[lead]["value_si"] if lead else 0.
        worst = 0.
        for i, f in enumerate(freq):
            jw = 2j*math.pi*f
            divider = b + 1/(1/a+jw*c)
            voltage = 1/(1+(.2+jw*l)*(jw*capacitance+1/divider))
            for net, target in ((out, voltage), (fb, voltage*b/divider)):
                err = abs(complex(*values[net][i])-target)
                require(err < 1e-8, "complex filter response mismatch")
                worst = max(worst, err)
        results[out] = dict(lc_hz=1/(math.tau*math.sqrt(l*capacitance)),
                            max_complex_error=worst, ac_points=len(freq))
    return results


def exercise(links, rows, testpoints, execute):
    branches, jumpers, alias = extract_network(links, rows)
    ac = ac_fixture(branches, rows, execute)
    groups = banks(branches, rows)
    step = load_step(groups, rows, execute)
    transfer = filters(branches, rows, groups, execute)
    counts = Counter(r["scope"] for r in rows.values())
    active = {ref: r for ref, r in rows.items() if r["fitted"]}
    attached = {n for n, group in alias.items() if group in ac["ports"]}
    numbers = Counter(links.values())+Counter(testpoints.values())
    assigned = {n for n, count in numbers.items() if count > 1}
    require(attached <= assigned, "unassigned passive terminal")
    return dict(scopes=dict(counts), fitted_reviewed_spice=sum(r["reviewed_spice"] for r in active.values()),
                not_simulated=dict(Counter(r["kind"] for r in active.values() if r["scope"] == "not_simulated")),
                branches=branches, jumpers=jumpers, merged=alias, ac=ac, banks=step, filters=transfer,
                touched_nets=sorted(attached), other_nets=sorted(assigned-attached))
