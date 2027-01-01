"""Read-only R30 application binding and averaged engineering fixtures.

No vendor model, SPICE fragment or expression from a library is executed.
The released pin maps and nominal external network are inputs. The active
device hypotheses are confined to this module. See docs/power-catalog.md.
"""
import math
import re

from check_library_passives import require
from check_power_templates import category
from check_power_tree import M27_PIN, PIN

CLASSES = {
    "降压转换器": "buck", "升压转换器": "boost", "升降压转换器": "buck_boost", "线性稳压器": "ldo",
    "USB配电开关": "usb", "负载开关": "load", "电子保险丝": "fuse", "电源多路复用器": "mux",
    "USB-PD受电控制": "pd", "电量计": "gauge",
}
REGULATORS = {"buck", "boost", "buck_boost", "ldo"}
INTERFACES = {"pd", "gauge"}
KINDS = {"U": "ic", "C": "capacitor", "R": "resistor", "L": "inductor", "D": "diode"}
STOP_US = 4100
STEP_NS = 1000


def select(row, pid, inputs):
    if "select" not in row:
        return row
    choice = row["select"]
    require(pid == "C82161" and row["ref"] == "R1" and choice["target"] == "rtop",
            "unresolved passive selection")
    expected = 200000 * (inputs["vout"] / .6 - 1)
    matches = [p for p in choice["choices"] if math.isclose(
        p["nominal"], expected, rel_tol=choice["tolerance"])]
    require(len(matches) == 1, "selection requires a unique match")
    return {**row, **matches[0], "derived_ohm": expected}


def bind_part(row, inspect):
    pid, ref, pins = row["part_id"], row["ref"], row["pins"]
    raw = inspect(pid)
    p = raw["part"]
    pads, names = p["pin_pads"], p["pin_names"]
    require(re.fullmatch(r"[URCLD][1-9][0-9]*", ref) and raw["pin"] in (PIN, M27_PIN)
            and p["part_id"] == pid and p["mpn"] == row["mpn"] and p["symbol_kind"] == KINDS[ref[0]]
            and set(pins) == set(names) == set(pads)
            and all(pads[k] == ([k, k+"@2"] if pid == "C2870148" and k in ("1", "4", "7", "10")
                                 else [k]) for k in pins)
            and all(v is None or re.fullmatch("[A-Z][A-Z0-9_]*", v) for v in pins.values()),
            "invalid symbol/pad binding " + ref)
    part = dict(part_id=pid, mpn=row["mpn"], revision=p["revision"], pins=pins, pin_names=names,
                pin_pads=pads, symbol_sha256=p["symbol_sha256"], land_sha256=p["land_sha256"])
    if ref[0] == "U":
        require(ref == "U1" and "GND" in pins.values(), "unexpected controller")
        part["reviewed_spice_binding"] = any(e["kind"] == "spice" and e["review"]["status"] == "reviewed"
                                             for e in raw["entries"])
        return part
    require(set(pins) == {"1", "2"} and None not in pins.values()
            and pins["1"] != pins["2"], "invalid two-terminal part")
    if ref[0] == "D":
        require(names["1"] in ("K", "C") and names["2"] == "A"
                and (pins["1"], pins["2"]) in (("SW", "GND"), ("VOUT", "SW")),
                "unexpected rectifier polarity")
        return part
    n = raw["nominal"]
    value = n["value_si"]
    require(n["basis"] == "nominal" and n["part_id"] == pid and n["symbol_pins"] == ["1", "2"]
            and math.isfinite(value) and ((n["element"] == ref[0] and value > 0) or
                (ref.startswith("R") and n["element"] == "jumper" and value == 0))
            and (names == {"1": "1", "2": "2"} or ref.startswith("C")
                 and names == {"1": "+", "2": "-"} and pins["2"] == "GND"), "invalid passive " + ref)
    if "derived_ohm" in row:
        require(value == row["nominal"], "selected part nominal mismatch")
        part["selected_for_ohm"] = row["derived_ohm"]
    part["value_si"] = value
    return part


def bind(app, inspect):
    t, pid = app["template"], app["part_id"]
    require(t["id"] == app["id"] and t["state"] == "reviewed"
            and t["revision"] == app["revision"] == 1 and t["format"] == "pcbcraft.application/1",
            "unreviewed application")
    inputs = {key: item["default"] for key, item in t["inputs"].items()}
    parts = {r["ref"]: bind_part(select(r, pid, inputs), inspect) for r in t["parts"]}
    require(len(parts) == len(t["parts"]) and parts["U1"]["part_id"] == pid, "duplicate or wrong part")
    nets = {n for p in parts.values() for n in p["pins"].values() if n}
    require(set(t["ports"]) <= nets, "missing application port")
    kind = CLASSES[category(inspect(pid)["part"])]
    if kind in ("buck", "buck_boost", "boost"):
        pair = tuple(parts["L1"]["pins"][k] for k in ("1", "2"))
        expected = {"buck": (("SW", "VOUT"), ("LX", "VOUT")),
                    "boost": (("VIN", "SW"),), "buck_boost": (("SW1", "SW2"),)}
        require(pair in expected[kind], "unexpected inductor path")
    params = dict(inputs)
    extension = 0
    eq = {e["key"]: e["expr"] for e in t["equations"]}
    if kind in REGULATORS:
        if "FB" in nets:
            if pid == "C7722":
                # No vset equation. Infer the requested reference from the
                # nominal divider. This cannot verify an IC reference voltage.
                r1, r2 = (parts[k]["value_si"] for k in ("R1", "R2"))
                params.update(reference_v=inputs["vout"]*r2/(r1+r2), reference_source="inferred_divider")
            else:
                ref, sep, _ = eq["vset"].partition("*(1+")
                require(sep and re.fullmatch(r"[0-9]+\.[0-9]+", ref), "unknown feedback expression")
                params.update(reference_v=float(ref), reference_source="vset_equation")
        else:
            params.update(reference_v=inputs["vout"], reference_source="fixed_template_target")
        # Reserve at least six upper-leg RC constants for long feedforward
        # settling. C16430 is the only such network on this snapshot.
        if pid == "C16430":
            cap = parts["C4"]
            require(cap["pins"] == {"1": "VOUT", "2": "FB"}, "missing feedforward capacitor")
            rtop = sum(parts[r]["value_si"] for r in ("R1", "R2", "R3"))
            extension = math.ceil(6e3*rtop*cap["value_si"])*1000
        if "iout" not in params:
            require(pid in ("C178240", "C2845237"), "missing load")
            params.update(iout=.05, load_assumption="50_mA_engineering")
    elif kind not in INTERFACES:
        params["vout"] = inputs["vin"]
        if kind == "mux":
            params["backup_v"] = 3.3 if pid == "C130052" else 4.85
        limit = eq.get("ilim", eq.get("ilim_typ"))
        if limit:
            m = re.fullmatch(r"([0-9]+)/([0-9]+)(?:\+([0-9.]+))?", limit)
            require(m is not None, "unknown current-limit expression")
            num, den, offset = m.groups()
            setting = [p for r, p in parts.items() if r.startswith("R")
                       and p["pins"]["1"] in ("ILIM", "ILM", "ISET") and p["pins"]["2"] == "GND"]
            require(len(setting) == 1, "ambiguous current setting")
            pin, ohm = setting[0]["pins"]["1"], setting[0]["value_si"]
            scale = 1000 if pid in ("C207623", "C3030895") else 1
            require(float(den)*scale == ohm, "wrong current setting")
            params.update(limit_pin=pin, limit_factor=float(num)*scale, limit_offset=float(offset or 0),
                          limit_a=float(num)*scale/ohm+float(offset or 0))
    if kind not in INTERFACES:
        params["line_test_v"] = {"mux": 0., "buck_boost": 2.7}.get(kind, .92*params["vin"])
        if kind not in REGULATORS and "limit_a" not in params:
            params.update(limit_a=3*params["iout"], limit_assumption="3x_load")
    return dict(stop_us=STOP_US+extension, application=t["id"], part_id=pid,
                mpn=parts["U1"]["mpn"], kind=kind, ports=t["ports"],
                scope="interface" if kind in INTERFACES else "engineering",
                parameters=params, parts=parts, nets=sorted(nets))


def network(case):
    """One explicit voltage short per jumper, one ammeter in series with L1."""
    lines = []
    for ref, p in case["parts"].items():
        if ref == "U1":
            continue
        a, b = [p["pins"][k].lower() if p["pins"][k] != "GND" else "0" for k in ("1", "2")]
        if ref == "D1":
            # Averaged branch from anode to cathode. Forward drop enters
            # volt-second balance in converter(), below.
            fraction = "V(q)" if b == "sw" else "(1-V(duty))"
            lines.append(f"Gd1 {b} {a} VALUE={{{fraction}*V(amps)}}")
        elif p["value_si"] == 0:
            lines.append(f"Vshort{ref} {a} {b} 0")
        else:
            if ref == "L1":
                lines += [f"Vmeter {a} meter 0", "Hmeter amps 0 Vmeter 1"]
                a = "meter"
            lines.append(f"{ref} {a} {b} {p['value_si']:.12g}")
    return lines


def converter(case, enable):
    p, kind = case["parameters"], case["kind"]
    ref, target, load = p["reference_v"], p["vout"], p["iout"]
    sense = "fb" if "FB" in case["nets"] else "vout"
    # Dimension the hypothetical error amplifier and current ceiling from
    # nominal load and output charge. No industrial loop-gain claim.
    cout = sum(c["value_si"] for r, c in case["parts"].items() if r[0] == "C"
               and c["pins"] == {"1": "VOUT", "2": "GND"})
    gain = 100*load/ref
    limit = 2*load + cout*target/.0005
    lines = ["Vsoft soft 0 PWL(0 0 150u 0 1050u 1)",
             f"Ecmd cmd 0 VALUE={{{enable}*LIMIT({gain}*({ref}*V(soft)-V({sense})),0,{limit})}}"]
    if kind == "ldo":
        return lines + ["Gpass vin vout VALUE={MIN(V(cmd),MAX(0,V(vin,vout)/.2))}"]
    # Current-mode averaged bridge. The simulated inductor and feedback
    # divider close the loop. Duty and q are input/output conduction fractions.
    vf = .25 if "D1" in case["parts"] else 0.
    boost = kind != "buck"
    buck = kind != "boost"
    ratio = "MAX(1,V(vout)/MAX(.5,V(vin)))" if boost else "1"
    lines += [f"Edelta delta 0 VALUE={{4*({ratio}*V(cmd)-V(amps))+.08*V(amps)}}"]
    if buck:
        switch = case["parts"]["L1"]["pins"]["1"].lower()
        lines += [f"Eduty duty 0 VALUE={{LIMIT((V(vout)+V(delta)+{vf})/MAX(.1,V(vin)+{vf}),0,1)}}",
                  f"Edrive {switch} 0 VALUE={{(V(vin)+{vf})*V(duty)-{vf}-.08*V(amps)-MIN(V(amps),0)*100}}",
                  "Gsource vin 0 VALUE={V(duty)*V(amps)}"]
    if boost:
        switch = case["parts"]["L1"]["pins"]["2"].lower()
        loss = "" if buck else "+.08*V(amps)+MIN(V(amps),0)*100"
        lines += [f"Eq q 0 VALUE={{LIMIT((V(vin)-V(delta))/MAX(.1,V(vout)+{vf}),0,1)}}",
                  f"Erect {switch} 0 VALUE={{V(q)*(V(vout)+{vf}){loss}}}"]
        if not vf:
            lines += [f"Grect {switch} vout VALUE={{V(q)*V(amps)}}"]
    return lines


def path(case, enable):
    p = case["parameters"]
    lines = []
    if "limit_pin" in p:
        pin = p["limit_pin"].lower()
        lines += [f"Itest 0 {pin} 10u",
                  f"Elimit maxa 0 VALUE={{{p['limit_factor']*1e-5}/MAX(.001,V({pin}))+{p['limit_offset']}}}"]
    else:
        lines += [f"Vlimit maxa 0 {p['limit_a']}"]
    extra = (2*p["limit_a"]-p["iout"])/p["vin"]
    lines += [f"Vstress stress 0 PWL(0 0 1350u 0 1370u {extra} 1500u {extra} 1520u 0)",
              "Gstress vout 0 VALUE={V(stress)*V(vout)}"]
    if case["kind"] == "mux":
        lines += ["Eselect sel 0 VALUE={LIMIT((V(vin,in2)+.01)/.02,0,1)}",
                  "Gbackup in2 vout VALUE={(1-V(sel))*LIMIT(V(in2,vout)/.08,0,V(maxa))}"]
        enable = "V(sel)"
    lines += [f"Gpass vin vout VALUE={{{enable}*LIMIT(V(vin,vout)/.08,0,V(maxa))}}"]
    return lines


def supply(case):
    p, kind, nets = case["parameters"], case["kind"], case["nets"]
    vin, load = p["vin"], p["iout"]/p["vout"]
    excursion = p["line_test_v"]
    delta = case["stop_us"] - STOP_US
    lines = [f"Vdrive vin 0 PWL(0 0 100u {vin} {3100+delta}u {vin} {3150+delta}u {excursion} "
             f"{3600+delta}u {excursion} {3650+delta}u {vin})",
             f"Rbase vout 0 {2/load}", f"Vbase gbase 0 {load/2}",
             f"Vload conductance 0 PWL(0 {load} {1950+delta}u {load} {2000+delta}u {load/2} "
             f"{2450+delta}u {load/2} {2500+delta}u {load})",
             "Gload vout 0 VALUE={(V(conductance)-V(gbase))*V(vout)}"]
    voltages, currents = ["vin", "vout", "conductance"], ["Vdrive"]
    if kind == "mux":
        lines += [f"Vbackup in2 0 PWL(0 0 100u {p['backup_v']})"]
        voltages += ["in2"]
        currents += ["Vbackup"]
    enable = "1"
    for node in ("EN", "ON", "EN_N", "EN_BIAS", "ENABLE"):
        if node in nets:
            n = node.lower()
            if node in case["ports"]:
                levels = "0 3.3 110u 3.3 120u 0" if node == "EN_N" else "0 0 110u 0 120u 3.3"
                lines.append(f"Venable {n} 0 PWL({levels})")
            enable = f"LIMIT((V({n})-.4)/.6,0,1)"
            if node == "EN_N":
                enable = f"(1-{enable})"
    for node in ("VIO", "VLOGIC", "VBIAS"):
        if node in nets:
            v = 5. if case["part_id"] == "C122837" else 3.3
            lines.append(f"V{node} {node.lower()} 0 PWL(0 0 100u {v})")
    # Keep all external branches. Auxiliary pin terminations give defined
    # operating points without attributing internal timing or logic to U1.
    for node in ("BOOT", "BST", "VCC", "VAUX"):
        if node in nets:
            b = "sw" if node in ("BOOT", "BST") else "0"
            lines += [f"Ebias{node} bias{node} {b} VALUE={{MIN(3.3,V(vin))}}",
                      f"Rbias{node} bias{node} {node.lower()} 10"]
    passive_only = {"NR", "VCP", "COMP", "PG", "PGDL", "SS", "SST", "DVDT", "ILIM"} & set(nets)
    lines.extend(f"Rbleed{n} {n.lower()} 0 1G" for n in sorted(passive_only))
    if kind in REGULATORS:
        lines += converter(case, enable)
        if "FB" in nets:
            voltages += ["fb"]
        if kind != "ldo":
            currents += ["L1"]
    else:
        lines += path(case, enable)
        voltages += ["maxa", "stress"]
    return lines, voltages, currents


def interface(case):
    """Electrical loads only. No USB negotiation, I2C or SoC algorithm."""
    if case["kind"] == "gauge":
        lines = ["Vdrive vbat 0 PWL(0 0 100u 4.2 1600u 4.2 1800u 3.4)",
                 "Vio vio 0 PWL(0 0 100u 3.3)", "Vpull pull 0 PWL(0 0 900u 0 910u 1 1300u 1 1310u 0)"]
        for pin in ("scl", "sda", "alrt_n"):
            lines += [f"Cbus{pin} {pin} 0 100p", f"Gpull{pin} {pin} 0 VALUE={{V(pull)*V({pin})/50}}"]
        return lines, ["vbat", "scl", "sda", "alrt_n"], ["Vdrive", "Vio"]
    lines = ["Vdrive vbus 0 PWL(0 0 100u 5 1500u 5 1700u 9 3000u 9 3200u 5)",
             "Vcc ccsrc 0 PWL(0 0 100u 5)", "Rplug ccsrc cc1 56k"]
    volts = ["vbus", "vdd", "cc1", "cc2"]
    if case["part_id"] == "C970725":
        lines += ["Vio vio 0 PWL(0 0 100u 3.3)", "Rd1 cc1 0 5100", "Rd2 cc2 0 5100",
                  "Gclamp vdd 0 VALUE={MAX(0,(V(vdd)-3.3)/10)}", "Rsense sense 0 10meg"]
        volts += ["sense", "pg_n"]
    else:
        lines += ["Gaux vbus vdd VALUE={MAX(0,(MIN(3.3,V(vbus))-V(vdd))/50)}",
                  "Ridle vdd 0 10k", "Itest 0 cfg 100u"]
        volts += ["cfg"]
    return lines, volts, ["Vdrive"]


def step_limit_ns(case):
    # Input rectifiers and abrupt current limiting have fast current edges.
    return 125 if case["kind"] in {"boost", "mux", "load", "fuse", "usb"} else STEP_NS


def decks(case, fine=False):
    lines, volts, amps = (interface if case["kind"] in INTERFACES else supply)(case)
    body = ["Averaged engineering fixture", *network(case), *lines]
    step = STEP_NS//2 if fine else STEP_NS
    limit = step_limit_ns(case)
    tran = f".tran {step}n {case['stop_us']}u"
    probes = [*(f"v({n})" for n in volts), *(f"i({n})" for n in amps)]
    deck = "\n".join([*body, ".options method=trap reltol=.0001 klu itl4=150",
                      ".save "+" ".join(probes), tran + f" 0 {limit/2:g}n", ".end", ""]).encode("ascii")
    request = dict(netlist="\n".join([*body, tran, ".end", ""]), voltages=volts, currents=amps,
                   integration="gear")
    if limit < STEP_NS:
        request["max_internal_step_s"] = limit * (5e-10 if fine else 1e-9)
    return request, deck
