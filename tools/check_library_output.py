"""Offline audit of isolated output capacitor banks from reviewed regulator templates.

No controller, feedback, power stage, parasitics or other branches are simulated.
The JSON contains private part IDs. Keep it outside the checkout and library.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
import tempfile

import check_library_passives as passive
from check_library_passives import require

FAMILIES = {"降压转换器": "buck", "升压转换器": "boost",
            "升降压转换器": "buck_boost", "线性稳压器": "ldo"}
INPUT = {"VIN", "INPUT", "VIN(12,13)", "AVIN", "PVIN", "VINA", "IN"}
OUTPUT = {"OUTPUT", "VOUT(7,8)", "OUT", "VOUT"}
ROLES = {"VIN": INPUT, "VOUT": OUTPUT, "SW": {"SW", "L", "LX", "PH"},
         "SW1": {"SW1", "L1"}, "SW2": {"SW2", "L2"},
         "GND": {"GND", "AGND", "PGND", "SGND"}}
PATH = {"buck": {"SW", "VOUT"}, "boost": {"VIN", "SW"}, "buck_boost": {"SW1", "SW2"}}
STEP, DELAY, RISE, STOP = 10e-9, 20e-9, 20e-9, 200e-9
POINTS = 21
TOLERANCE = 1e-7


class Skip(Exception):
    """A template cannot establish this particular test fixture."""


def eligible(ok, reason):
    if not ok:
        raise Skip(reason)


def candidate(app, parts):
    t = app["template"]
    main = parts[app["part_id"]]
    fields = main["category"].split("/")
    family = FAMILIES.get(fields[2]) if fields[:2] == ["集成电路", "电源管理"] and len(fields) > 2 else None
    eligible(main["symbol_kind"] == "ic" and family, "not_supported_regulator")
    eligible(t["state"] == "reviewed", "not_reviewed")
    eligible(not any("select" in p for p in t["parts"]), "selection_required")
    eligible({"VIN", "VOUT", "GND"} <= set(t["ports"]), "missing_power_ports")
    values = {}
    for key, unit in (("vin", "V"), ("vout", "V"), ("iout", "A")):
        entry = t["inputs"].get(key)
        eligible(entry, "missing_" + key)
        eligible(entry.get("unit") == unit and all(
            type(entry.get(k)) in (int, float) and math.isfinite(entry[k])
            for k in ("default", "min", "max")) and entry["min"] <= entry["default"] <= entry["max"]
            and entry["default"] > 0, "invalid_" + key)
        values[key] = entry["default"]
    if family != "buck_boost":
        vin, vout = values["vin"], values["vout"]
        eligible(vin < vout if family == "boost" else vin > vout, "wrong_conversion_direction")
    return family, values


def inspect(sdk, root, pin, part):
    pid = part["part_id"]
    data = json.loads(passive.run([sdk, "inspect", root, pid]), object_pairs_hook=passive.unique)
    symbol = data["part"]
    require(data["pin"] == pin and all(symbol[k] == part[k] for k in
            ("part_id", "mpn", "symbol_kind", "category", "value"))
            and len(symbol["pin_names"]) == part["pin_count"]
            and set(symbol["pin_names"]) == set(symbol["pin_pads"])
            and all(symbol["pin_pads"].values()), f"{pid}: SDK symbol or release mismatch")
    if part["symbol_kind"] in ("capacitor", "inductor"):
        nominal = data["nominal"]
        kind, value = passive.published(part)
        require(nominal["part_id"] == pid and nominal["element"] == kind
                and nominal["symbol_pins"] == ["1", "2"]
                and nominal["unit"] == ("F" if kind == "C" else "H")
                and math.isclose(nominal["value_si"], value, rel_tol=2e-15),
                f"{pid}: SDK nominal mismatch")
        symbol["nominal_si"] = nominal["value_si"]
    return pid, symbol


def extract(app, family, defaults, symbols):
    rows = app["template"]["parts"]
    main = [p for p in rows if p["part_id"] == app["part_id"]]
    eligible(len(main) == 1, "ambiguous_controller")
    u = main[0]
    names = symbols[app["part_id"]]["pin_names"]
    eligible(set(names) == set(u["pins"]), "controller_pin_mismatch")
    # A feedback pin tied high is not evidence of a power output.
    for net, roles in ROLES.items():
        # A separately filtered analog supply VINA is not the converter's VIN.
        pins = [i for i, name in names.items() if name in roles
                and not (name == "VINA" and u["pins"][i] == "VINA")]
        if net == "VIN" and family == "boost" and not pins:
            continue  # A self-powered boost can draw input solely through the inductor.
        needed = net in ("VIN", "GND") or (net == "VOUT" and family in ("ldo", "buck_boost"))
        needed |= net in PATH.get(family, set()) and net.startswith("SW")
        eligible((not needed or pins) and all(u["pins"][i] == net for i in pins),
                 "controller_" + net.lower() + "_mismatch")
    inductors, rectifiers, caps = [], [], []
    for row in rows:
        symbol = symbols.get(row["part_id"])
        if not symbol or symbol["symbol_kind"] not in ("inductor", "diode", "capacitor"):
            continue
        pins = row["pins"]
        nets = set(pins.values())
        kind = symbol["symbol_kind"]
        if kind == "inductor":
            eligible(set(pins) == {"1", "2"} and nets == PATH.get(family), "wrong_inductor_path")
            inductors.append(row["ref"])
        elif kind == "diode" and nets == {"SW", "VOUT"}:
            eligible(set(symbol["pin_names"]) == set(pins)
                     and {name: pins[k] for k, name in symbol["pin_names"].items()}
                     == {"C": "VOUT", "A": "SW"}, "wrong_rectifier_direction")
            rectifiers.append(row["ref"])
        elif kind == "capacitor" and nets == {"VOUT", "GND"}:
            eligible(set(pins) == {"1", "2"}, "wrong_capacitor_pins")
            labels = symbol["pin_names"]
            if labels != {"1": "1", "2": "2"}:
                eligible({name: pins[k] for k, name in labels.items()} == {"+": "VOUT", "-": "GND"},
                         "unsupported_capacitor_polarity")
            caps.append(dict(ref=row["ref"], part_id=row["part_id"], farads=symbol["nominal_si"],
                             vout_pin="1" if pins["1"] == "VOUT" else "2"))
    eligible(len(inductors) == int(family != "ldo"), "inductor_count")
    if family == "boost" and not set(names.values()) & OUTPUT:
        eligible(len(rectifiers) == 1, "missing_boost_rectifier")
    eligible(caps, "no_direct_output_capacitor")
    total = math.fsum(c["farads"] for c in caps)
    eligible(defaults["iout"] * (STOP - DELAY - RISE / 2) < defaults["vout"] * total,
             "would_fully_discharge")
    return dict(family=family, controller_ref=u["ref"], inductors=inductors, rectifiers=rectifiers,
                defaults=defaults, capacitors=caps, capacitance_f=total)


def expected(t, current):
    elapsed = max(0., t - DELAY)
    if elapsed < RISE:
        return current * elapsed / RISE, current * elapsed ** 2 / (2 * RISE)
    return current, current * (elapsed - RISE / 2)


def verify(result, fixture):
    v0, load = (fixture["defaults"][k] for k in ("vout", "iout"))
    total, caps = fixture["capacitance_f"], fixture["capacitors"]
    t, v, currents = result["time_s"], result["voltages_v"]["hold"], result["currents_a"]
    i = currents["Iload"]
    branches = [currents[f"C{j}"] for j in range(len(caps))]
    for trace in [t, v, i, *branches]:
        require(len(trace) == POINTS and all(math.isfinite(x) for x in trace), "invalid transient trace")
    q_end = expected(STOP, load)[1]
    integrated = max_v = max_q = max_kcl = max_branch = 0.
    for k, time in enumerate(t):
        require(math.isclose(time, k * STEP, rel_tol=1e-12), "wrong sample grid")
        ideal_i, ideal_q = expected(time, load)
        require(abs(i[k] - ideal_i) <= load * TOLERANCE, "wrong load waveform")
        if k:
            integrated += (i[k - 1] + i[k]) * (time - t[k - 1]) / 2
        max_q = max(max_q, abs(integrated - ideal_q), abs(total * (v0 - v[k]) - integrated))
        max_v = max(max_v, abs(v[k] - (v0 - ideal_q / total)))
        outgoing = i[k]
        for cap, branch in zip(caps, branches):
            current = branch[k] if cap["vout_pin"] == "1" else -branch[k]
            outgoing += current
            max_branch = max(max_branch, abs(current + ideal_i * cap["farads"] / total))
        max_kcl = max(max_kcl, abs(outgoing))
    require(max_q <= TOLERANCE * q_end and max_v <= TOLERANCE * q_end / total,
            "charge or hold voltage mismatch")
    require(max(max_kcl, max_branch) <= TOLERANCE * load, "capacitor current or KCL mismatch")
    return dict(samples=len(t), end_v=v[-1], expected_end_v=v0 - q_end / total,
                droop_v=v0 - v[-1], load_charge_c=integrated, expected_charge_c=q_end,
                max_voltage_error_v=max_v, max_charge_error_c=max_q,
                max_branch_error_a=max_branch, max_kcl_error_a=max_kcl)


def simulate(tool, fixture):
    v0, load = (fixture["defaults"][k] for k in ("vout", "iout"))
    deck = []
    for j, cap in enumerate(fixture["capacitors"]):
        nodes = "hold 0" if cap["vout_pin"] == "1" else "0 hold"
        deck.append(f"C{j} {nodes} {cap['farads']:.17g}")
    deck += [f"Iload hold 0 PWL(0 0 20n 0 40n {load:.17g} 200n {load:.17g})",
             f".ic V(hold) {v0:.17g}"]
    result, identity = passive.solve(tool, "Isolated capacitor hold", deck, "tran 10n 200n")
    return dict(identity, **verify(result, fixture))


def audit(root, sdk, tool):
    # Reuse release validation including reviewed bindings, choices, SDK netlists and SI units.
    base = passive.audit(root, sdk, tool)
    pin = base["pin"]
    catalog, digest = passive.read(root, "release/catalog.json", 96)
    manifest, _ = passive.read(root, "release/manifest.json")
    index, app_hash = passive.read(root, "release/applications.json")
    require(app_hash == base["applications_sha256"] and digest == manifest["catalog_sha256"]
            and pin["library_sha256"] == catalog["library_sha256"] == manifest["sha256"],
            "release changed after passive audit")
    parts = {row["summary"]["part_id"]: row["summary"] for row in catalog["parts"]}
    rows, candidates, needed = [], [], set()
    for app in index["items"]:
        record = dict(id=app["id"], revision=app["revision"], main_part_id=app["part_id"])
        rows.append(record)
        try:
            family, defaults = candidate(app, parts)
        except Skip as exc:
            record["skipped"] = str(exc)
            continue
        candidates.append((app, record, family, defaults))
        needed.add(app["part_id"])
        needed.update(p["part_id"] for p in app["template"]["parts"]
                      if parts[p["part_id"]]["symbol_kind"] in ("capacitor", "inductor", "diode"))
    with ThreadPoolExecutor(max_workers=4) as pool:
        symbols = dict(pool.map(lambda pid: inspect(sdk, root, pin, parts[pid]), sorted(needed)))
    tested = []
    for app, record, family, defaults in candidates:
        try:
            fixture = extract(app, family, defaults, symbols)
        except Skip as exc:
            record["skipped"] = str(exc)
            continue
        record.update(fixture)
        record["transient"] = simulate(tool, fixture)
        tested.append(record)
    require(json.loads(passive.run([sdk, "check", root]))["pin"] == pin
            and app_hash == passive.read(root, "release/applications.json")[1]
            and digest == passive.read(root, "release/catalog.json", 96)[1], "library changed during audit")
    return dict(format="circuitcraft.output-network/1", pin=pin, applications_sha256=app_hash,
                scope="Isolated nominal capacitors only. Controller and all other branches disconnected.",
                stimulus=dict(step_s=STEP, delay_s=DELAY, rise_s=RISE, stop_s=STOP,
                              relative_tolerance=TOLERANCE),
                total_templates=len(rows), isolated_banks_verified=len(tested), full_circuit_verified=0,
                capacitor_placements=sum(len(r["capacitors"]) for r in tested),
                families=dict(Counter(r["family"] for r in tested)),
                skips=dict(Counter(r["skipped"] for r in rows if "skipped" in r)), items=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("--library", "--sdk", "--bin", "--out"):
        parser.add_argument(flag, type=Path, required=True)
    args = parser.parse_args()
    root, dest = args.library.resolve(), args.out.resolve()
    require(not args.out.is_symlink() and not dest.is_relative_to(root)
            and not dest.is_relative_to(Path(__file__).resolve().parents[1]),
            "keep private reports outside both repositories and avoid symbolic links")
    report = audit(root, args.sdk.resolve(), args.bin.resolve())
    with tempfile.TemporaryDirectory(dir=dest.parent) as work:
        tmp = Path(work) / "report.json"
        tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(dest)
    print(json.dumps({key: value for key, value in report.items() if key != "items"}))
    require(report["isolated_banks_verified"], "no qualifying output networks")


if __name__ == "__main__":
    main()
