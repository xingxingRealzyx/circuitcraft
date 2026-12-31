"""Local P4-C6-Uno Rev A regression. No board or model payloads are distributed."""
import argparse
from collections import Counter
import csv
from hashlib import sha256
import io
import json
import math
from pathlib import Path

from board_coverage import exercise, inventory_row
from check_preview import invoke, verification_summary
from check_library_passives import read, require, unique
from power_run import PIN, bindings, save

# PCB nets are the PCBCraft export from this specific schematic. Do not reuse
# stale connectivity after a schematic edit, even one retaining the design ID.
SHEET = "6766a431084b94de19e752e2bc0a872847432a1a6e6f06712b58a4e72e5ff834"
CATALOG = "edfa31cb1bee8da1a9ae6ad15281a130649d437f8df2470762dda7f76ef1fc30"
ENDPOINTS = {
    "BUCK_SW": "L1.1 U5.1 U5.2 U5.3", "HP_SW": "L2.1 U6.3",
    "RESET": "C3.1 J4.3 J6.5 R3.1 SW1.1 U1.103",
    "C6_EN": "C55.1 R16.1 U1.98 U2.4",
    "CC1": "J1.A5 R8.1",
    "CC2": "J1.B5 R9.1",
    "BUCK_FB": "R12.2 R13.1 U5.5",
    "HP_FB": "C52.2 R14.2 R15.1 U1.78 U6.5",
}
RAILS = {"3V3": "R3.2 R16.2 R12.1", "GND": "C3.2 C55.2 R13.2 R15.2 R8.2 R9.2 SW1.2",
         "HP_CORE": "C52.1 R14.1"}
INPUTS = {"U1.103": "CHIP_PU", "U1.98": "GPIO54", "U2.4": "CHIP_PU",
          "U5.1": "SW", "U5.2": "SW", "U5.3": "SW", "U6.3": "SW",
          "U5.5": "FB", "U1.78": "FB_DCDC", "U6.5": "FB"}
TESTPOINTS = dict(zip(("TP"+str(n) for n in range(1, 9)),
                      "C6_TX C6_RX C6_BOOT C6_EN 3V3 GND P4_TX P4_RX".split()))


def index(items, key):
    return unique([(item[key], item) for item in items])


def topology(pcb, components, footprints, parts):
    nets = index(pcb["nets"], "name")
    connected = Counter({name: len(row["pins"]) for name, row in nets.items()})
    pads = {}
    extra = []
    for obj in pcb["objects"]:
        if obj["type"] != "pad":
            continue
        if obj.get("parent") is None:
            if obj.get("net"):
                extra.append((obj["name"], obj["net"]))
                connected[obj["net"]] += 1
            continue
        key = (footprints[obj["parent"]]["name"], obj["land_id"])
        require(key not in pads, "duplicate land")
        pads[key] = obj.get("net", "")
    require(unique(extra) == TESTPOINTS, "different test point wiring")
    links = []
    for name, net in nets.items():
        for pin in net["pins"]:
            ref, number = pin["reference"], pin["pin"]
            require(pin["object_id"] == components[ref]["id"]
                    and pin["name"] == parts[ref]["pin_names"][number], "stale pin binding")
            links.append((ref+"."+number, name))
    links = unique(links)
    expected = {}
    for ref, part in parts.items():
        for number, lands in part["pin_pads"].items():
            name = links[ref+"."+number]
            for land in lands:
                key = (ref, land)
                require(key not in expected, "ambiguous symbol binding")
                expected[key] = name if connected[name] > 1 else ""
    require(all(pads.get(k) == v for k, v in expected.items())
            and all(not v or k in expected for k, v in pads.items()), "pad and net disagree")
    return links, dict(pins=len(links), assigned_nets=sum(n > 1 for n in connected.values()),
                       assigned_pads=sum(map(bool, pads.values()))+len(extra), test_points=len(extra))


def selection(links, parts, fitted, nominal):
    for name, group in ENDPOINTS.items():
        require({pin for pin, net in links.items() if net == name} == set(group.split()),
                "changed topology on "+name)
    for name, group in RAILS.items():
        require(all(links.get(pin) == name for pin in group.split()), "changed rail "+name)
    for endpoint, role in INPUTS.items():
        ref, pin = endpoint.split(".")
        require(parts[ref]["pin_names"][pin] == role, "unexpected input function")
    refs = {pin.split(".")[0] for group in ENDPOINTS.values() for pin in group.split()}
    require(refs <= fitted, "DNP in selected circuit")
    values = {}
    for ref in sorted(refs):
        if ref[0] not in "RC":
            continue
        m = nominal[ref]
        require(m["element"] == ref[0] and m["basis"] == "nominal"
                and m["symbol_pins"] == ["1", "2"] and m["part_id"] == parts[ref]["part_id"]
                and m["unit"] == {"R": "Ω", "C": "F"}[ref[0]]
                and math.isfinite(m["value_si"]) and m["value_si"] > 0, "invalid nominal "+ref)
        values[ref] = m["value_si"]
    return values


def extract(board, library, sdk, inventory=None):
    _, inspect = bindings(library, sdk)
    catalog, digest = read(library, "release/catalog.json", 96)
    require(digest == CATALOG, "unexpected R30 catalog")
    records = unique([(row["summary"]["part_id"], row) for row in catalog["parts"]])
    base = "P4-C6-Uno/P4-C6-Uno."
    sheet, sh = read(board, base+"SchDoc")
    layout, ph = read(board, base+"PcbDoc")
    sch, pcb = sheet["data"], layout["data"]
    require(sh == SHEET and pcb["source_sheet"] == sch["design_id"], "wrong schematic or revision")
    path = board/"parts.csv"
    require(path.resolve() == path and path.stat().st_size < 2**20, "invalid BOM")
    raw = path.read_bytes()
    bom = index(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))), "位号")
    symbols = index((o for o in sch["objects"] if o["type"] == "component"), "name")
    footprints = index((o for o in pcb["objects"] if o["type"] == "footprint"), "id")
    by_ref = index(footprints.values(), "name")
    require(bom.keys() == symbols.keys() == by_ref.keys(), "different BOM references")
    verified, fitted, parts, nominal = set(), set(), {}, {}
    for ref, sym in symbols.items():
        fp, row = by_ref[ref], bom[ref]
        key, part_id = sym["model_key"], sym["component_id"]
        require(sym["library"] == "PCBCraft" and row["立创编号"] == part_id
                and fp["source_instance"] == sym["id"]
                and key == row["模型 SHA256"] == fp["model_key"] == records[part_id]["model_key"],
                "unbound model "+ref)
        if key not in verified:
            model, actual = read(board, "P4-C6-Uno/models/"+key+".json")
            source = model["manifest"]["integrated_source"]
            require(actual == key and source["library_id"] == "PCBCraft"
                    and source["source_sha256"] == PIN["library_sha256"], "invalid snapshot "+ref)
            verified.add(key)
        result = inspect(part_id)
        part = parts[ref] = result["part"]
        nominal[ref] = result.get("nominal")
        dnp = sym.get("dnp", False)
        require(part["part_id"] == part_id and part["mpn"] == row["型号"]
                and sym["value"] == row["值"] == fp["value"] == ("DNP " if dnp else "")+part["value"]
                and fp.get("dnp", False) == dnp and row["装配"] == ("DNP" if dnp else "实装")
                and unique([(p["number"], p["name"]) for p in sym["pins"]]) == part["pin_names"]
                and part["pin_names"].keys() == part["pin_pads"].keys(), "part mismatch "+ref)
        if inventory is not None:
            inventory[ref] = inventory_row(part, result, not dnp, key)
        if not dnp:
            fitted.add(ref)
    links, stats = topology(pcb, symbols, footprints, parts)
    values = selection(links, parts, fitted, nominal)
    return links, values, dict(stats, components=len(symbols), fitted=len(fitted), models=len(verified),
                               schematic_sha256=sh, pcb_sha256=ph, bom_sha256=sha256(raw).hexdigest(),
                               pin=PIN, catalog_sha256=digest, nominal_si=values)


def crossing(r, c, ramp):
    # Exact response of a first-order RC driven by a linear 0..1 ramp.
    tau = r*c
    tail = -math.expm1(-ramp/tau)*tau/ramp
    require(tail > .25, "crossing during supply ramp")
    return ramp+tau*math.log(tail/.25)


def simulate(links, v, execute):
    def deck(refs, sources, analyses):
        lines = ["Development board passive network", *sources]
        for ref in refs.split():
            nodes = [links[ref+"."+pin] for pin in ("1", "2")]
            # Never evaluate free-form source data from the board.
            require(all(n in ENDPOINTS or n in RAILS for n in nodes), "unknown port")
            nodes = [{"GND": "0", "3V3": "rail"}.get(n, n) for n in nodes]
            lines.append(" ".join([ref, *nodes, format(v[ref], ".17g")]))
        return "\n".join([*lines, *analyses, ".end", ""])

    result = {}
    for node, r, c in [("RESET", "R3", "C3"), ("C6_EN", "R16", "C55")]:
        circuit = deck(r+" "+c, ["Vin rail 0 PWL(0 0 100u 3.3)"], [".tran 20u 30m"])
        study = dict(kind="corners", probe="voltage", measure="first_rise", threshold=2.475,
                     parts=[dict(reference=r, tolerance_pct=1, tc_ppm_per_c=100),
                            dict(reference=c, tolerance_pct=10, tc_ppm_per_c=-250)],
                     temperatures_c=[-40, 27, 85], workers=4)
        request = dict(netlist=circuit, target=node, study=study)
        data = execute(node, "study", json.dumps(request))["study_result"]
        rows = data["rows"]
        require(len(rows) == 12 and Counter(row["temperature_c"] for row in rows)
                == {-40: 4, 27: 4, 85: 4}, "missing corners")
        for t in study["temperatures_c"]:
            found = sorted(row["values_si"] for row in rows if row["temperature_c"] == t)
            expected = sorted((v[r]*dr*(1+100e-6*(t-27)), v[c]*dc*(1-250e-6*(t-27)))
                              for dr in (.99, 1.01) for dc in (.9, 1.1))
            require(all(len(obs) == 2 and all(math.isclose(a, b, rel_tol=1e-12)
                                               for a, b in zip(obs, target))
                        for obs, target in zip(found, expected)), "incorrect tolerance combinations")
        errors = [abs(row["value"]-crossing(*row["values_si"], 100e-6)) for row in rows]
        errors.append(abs(data["nominal"]-crossing(v[r], v[c], 100e-6)))
        require(all(err < 50e-9 for err in errors), "RC delay differs from analytic response")
        result[node] = dict(nominal_s=data["nominal"], min_s=min(row["value"] for row in rows),
                            max_s=max(row["value"] for row in rows), max_error_s=max(errors))
    dc = deck("R8 R9 R12 R13 R14 R15 C52",
              ["Vbus bus 0 5", "Rext1 bus CC1 56k", "Rext2 bus CC2 56k",
               "V3 rail 0 3.3", "Vcore HP_CORE 0 DC 1 AC 1"], [".op", ".ac dec 10 100 1meg"])
    op, ac = execute("feedback", "solve", dc)["analyses"]
    expected = {"CC1": 5*v["R8"]/(56e3+v["R8"]), "CC2": 5*v["R9"]/(56e3+v["R9"]),
                "BUCK_FB": 3.3*v["R13"]/(v["R12"]+v["R13"]), "HP_FB": v["R15"]/(v["R14"]+v["R15"])}
    for node, voltage in expected.items():
        x = op["voltages_v"][node][0]
        require(abs(x-voltage) < 1e-8, "divider mismatch "+node)
        result[node] = dict(dc_v=x)
    freqs, samples = ac["frequency_hz"], ac["voltages_v"]["HP_FB"]
    require(len(freqs) == len(samples) == 41 and freqs[0] == 100 and freqs[-1] == 1e6, "incomplete AC")
    require(all(math.isclose(f, 100*10**(i/10), rel_tol=1e-12) for i, f in enumerate(freqs)),
            "wrong AC frequency grid")
    errors = []
    for f, pair in zip(freqs, samples):
        y = 1/v["R14"]+2j*math.pi*f*v["C52"]
        err = abs(complex(*pair)-y/(y+1/v["R15"]))
        require(err < 1e-8, "complex divider mismatch")
        errors.append(err)
    result["HP_FB"].update(ac_points=len(errors), max_complex_error=max(errors),
                           zero_hz=1/(math.tau*v["R14"]*v["C52"]),
                           pole_hz=(1/v["R14"]+1/v["R15"])/(math.tau*v["C52"]))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("bin", "board", "sdk", "library", "out"):
        parser.add_argument("--"+flag, type=Path, required=True)
    parser.add_argument("--matrix", choices=("auto", "sparse", "dense"), default="auto")
    args = parser.parse_args()
    board, library, out = args.board.resolve(), args.library.resolve(), args.out.resolve()
    for root in (board.parent, library, Path(__file__).resolve().parents[1]):
        require(root != out and root not in out.parents, "use a private directory outside the repositories")
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    report = check(board, library, args.sdk.resolve(), args.bin.resolve(), args.matrix, out)
    print(json.dumps(report, ensure_ascii=False, allow_nan=False))


def check(board, library, sdk, binary, matrix, out):
    inventory = {}
    links, values, info = extract(board, library, sdk, inventory)

    verified = {}

    def execute(name, mode, text):
        (out/(name+(".cir" if mode == "solve" else ".json"))).write_text(text, encoding="utf-8")
        data, result_digest = invoke(binary, None, [mode, "--matrix", matrix, "-"],
                                     text.encode(), with_digest=True)
        require(data["input_sha256"] == sha256(text.encode()).hexdigest()
                and data["matrix"]["backend"] in (("dense", "sparse") if matrix == "auto" else (matrix,)),
                "wrong solver input or matrix backend")
        save(out/(name+"-result.json"), data)
        # Verify nominal decks, including the exact embedded study netlists.
        # Corner combinations are compared against the RC expression in simulate().
        deck = text if mode == "solve" else json.loads(text)["netlist"]
        solution = data if mode == "solve" else data["nominal"]
        require(solution["input_sha256"] == sha256(deck.encode()).hexdigest(), "wrong nominal deck")
        if mode != "solve":
            primary, result_digest = invoke(binary, None, ["solve", "--matrix", matrix, "-"],
                                            deck.encode(), with_digest=True)
            require(primary == solution, "study nominal differs from the verified standalone solution")
        report = invoke(binary, None, ["verify", "--matrix", matrix, "-"], deck.encode())
        save(out/(name+"-verification.json"), report)
        summary = verification_summary(report, solution, result_digest)
        require(summary["status"] == "pass", "incomplete Rev A passive checks for "+name)
        if name in ("RESET", "C6_EN", "banks"):
            expected = (51 if name == "banks" else 1)*(len(solution["analyses"][0]["time_s"])-1)
            require(summary["checks"].get("refined_charge") == expected, "missing charge intervals")
        verified[name] = summary
        return data

    results = simulate(links, values, execute)
    coverage = exercise(links, inventory, TESTPOINTS, execute)
    require(coverage["scopes"] == dict(C=68, R=37, L=5, jumper=18, dnp=16, not_simulated=21)
            and len(coverage["banks"]) == 6 and len(coverage["touched_nets"]) == 75
            and len(coverage["other_nets"]) == 54, "changed Rev A passive coverage")
    save(out/"coverage.json", dict(inventory=inventory, **coverage))
    report = dict(coverage={k: coverage[k] for k in ("scopes", "not_simulated", "fitted_reviewed_spice")},
                  touched_nets=len(coverage["touched_nets"]), bank_count=len(coverage["banks"]),
                  filters=coverage["filters"], source=info, matrix=matrix, measurements=results,
                  scope="Nominal passive fixtures only. Assumed sources, loads and tolerances.",
                  production_qualified=False)
    require(set(verified) == {"RESET", "C6_EN", "feedback", "passives", "banks", "filters"},
            "incomplete nominal verification")
    report["verification"] = verified
    save(out/"summary.json", report)
    return report


if __name__ == "__main__":
    main()
