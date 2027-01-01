"""R30 power applications with separate vendor and engineering cases."""
from bisect import bisect_left, bisect_right
from hashlib import sha256
import math
from pathlib import Path
import re

from check_library_passives import read, require
from check_power_tree import M27_PIN, PIN
from power_run import reviewed_spice
import power_extended
import power_buck
import power_protection

ROOT = Path("sources/electrical/ti-p1d")
MANIFEST = "c612e8a2ba47120fb81d0abd27ee0ff87ade7a60218cd925d8be11ca3fa3fc09"
BLOCKED = "660b8b16f0e32e13922916dd1eda83112730bb6c7740dcdfbd8ce19339318461"
BB = dict(
    pid="C109322", mpn="TPS63070RNMR",
    pins="ENABLE PG VAUX GND FB GND VOUT _ SW2 GND SW1 VIN _ ENABLE GND",
    nodes=dict(VIN="in", VOUT="out", GND="0", ENABLE="en", PG="pg", VAUX="aux",
               FB="fb", SW1="sw1", SW2="sw2", DIVH="divh", RHI="rhi"),
    passives=("C1 in 0 10u", "C2 in 0 10u", "C3 in 0 10u", "C4 out 0 10u",
              "C5 out 0 22u", "C6 out 0 22u", "C7 out 0 22u", "C8 aux 0 0.1u",
              "R5 in en 10k", "L1 sw1 sw2 1u", "R1 out divh 270k", "R2 divh rhi 100k",
              "R3 rhi fb 100k", "R4 fb 0 150k", "R6 out pg 100k"),
    ports="en fb 0 0 sw1 sw2 pg 0 en aux in in out out 0", entry="TPS63070_TRANS",
    basis="vendor", filename="TPS63070_TRANS.lib",
    model_sha256="251545a36d3a9d9295eb00a061f622ef492035feacaaef2a61bf33f606caddb8",
    voltages=["in", "out", "fb", "sw1", "sw2", "pg"], currents=["V1", "L1"],
    lines=["V1 in 0 PWL(0 0 100u 3.7 1200u 3.7 1400u 2.7 1800u 2.7 2000u 3.7)", "Rload out 0 33"],
    step_ns=100, stop_us=2400, reference_ns=[12, 8], options="method=trap reltol=0.001 klu itl4=200",
    notes="3.7 V is the template default. The 2.7 V input excursion is an extra stress. No IQ or thermal model.")
BUCK = dict(power_buck.CASES["buck_proxy"], basis="vendor", entry="TPS54302_TRANS",
            filename="TPS54302_TRANS.lib", model_sha256="52a568f08f1eed44961238a1ff10b68c2ce1faa1cdf2c24659b17b1f820f0026",
            lines=power_buck.CASES["buck_proxy"]["lines"][-3:] + [".ic V(nc5)=0"],
            options="method=trap reltol=0.001",
            notes="TI startup mode. Move EN initial condition to the connected open pin. Preserve internal COMP IC.")
CASES = {"buck": BUCK, "transition": BB, **power_protection.CASES, "mux_vendor": power_protection.MUX_VENDOR,
         **power_buck.CASES, **power_extended.CASES}
PORTS = {**power_extended.PORTS, "C311983": "6 5 1 2 3 4", "C109322": "14 5 6 4 11 9 2 10 1 3 12 12 7 7 15",
         "C24593": "2 5 5 4 1 1 1 3 2", "C485916": "3 12 10 7 2 5 4 6 11 9 1 8"}


def wiring(case, app, inspect):
    template = app["template"]
    require(app["part_id"] == case["pid"] and template["id"] == app["id"]
            and template["revision"] == app["revision"] == 1 and template["state"] == "reviewed"
            and template["format"] == "pcbcraft.application/1", "wrong template")
    bom = {p["ref"]: p for p in template["parts"]}
    expected = {line.split()[0]: line.split()[1:] for line in case["passives"]}
    require(len(template["parts"]) == len(bom) == 1+len(expected) == 1+len(case["passives"])
            and set(bom) == {"U1", *expected}, "wrong BOM")
    pins = {str(i): None if name == "-" else name for i, name in enumerate(case["pins"].split(), 1) if name != "_"}
    nodes = case["nodes"]
    for ref, p in bom.items():
        row = inspect(p["part_id"])
        part = row["part"]
        pads = {k: [k] for k in p["pins"]}
        if p["part_id"] == "C2870148":
            for k in ("1", "4", "7", "10"):
                pads[k].append(k+"@2")
        require(row["pin"] in (PIN, M27_PIN) and part["mpn"] == p["mpn"] and part["part_id"] == p["part_id"]
                and set(part["pin_names"]) == set(p["pins"])
                and part["pin_pads"] == pads, "wrong part or pad map")
        if ref == "U1":
            require(part["part_id"] == case["pid"] and part["mpn"] == case["mpn"] and p["pins"] == pins,
                    "wrong main chip or wiring")
            continue
        a, b, token = expected[ref]
        nominal = row["nominal"]
        value = float(token[:-1])*{"p": 1e-12, "n": 1e-9, "u": 1e-6, "k": 1e3}[token[-1]]
        require(nominal["basis"] == "nominal" and nominal["part_id"] == p["part_id"]
                and nominal["element"] == ref[0] and nominal["symbol_pins"] == ["1", "2"]
                and [nodes[p["pins"][k]] for k in ("1", "2")] == [a, b]
                and set(p["pins"]) == {"1", "2"} and math.isclose(nominal["value_si"], value, rel_tol=1e-12),
                "passive mismatch " + ref)
    order = PORTS[case["pid"]].split() if case["basis"] == "vendor" or case["pid"] == "C311983" else list(pins)
    require(" ".join("nc"+k if pins[k] is None else nodes[pins[k]] for k in order) == case["ports"],
            "wrong chip port order")
    return inspect(case["pid"])["part"]


def bind(key, root, folder, apps, inspect):
    case = CASES[key]
    pid = case["pid"]
    app, = [a for a in apps if a["part_id"] == pid]
    chip = wiring(case, app, inspect)
    identity = dict(application=app["id"], part_id=pid, mpn=chip["mpn"], revision=app["revision"],
                    basis=case["basis"], notes=case["notes"])
    if case["basis"] == "engineering":
        if key in ("latch", "power_cycle"):
            block, h = read(root, ROOT / "blocked.json", 1)
            require(h == BLOCKED and block["pin"] == PIN and block["part_id"] == pid
                    and block["reason"] == "encrypted-pspice", "wrong encryption record")
            identity["blocked_vendor"] = dict(reason=block["reason"], sha256=block["file_sha256"])
        return identity, b""
    extended = key in power_extended.CASES
    released = reviewed_spice(root, pid, inspect(pid))
    if released:
        desc, digest = released
        size = None
        identity.update(binding="reviewed", descriptor_sha256=digest)
    else:
        batch = ROOT.with_name("ti-p1e") if extended else ROOT
        index, h = read(root, batch / "manifest.json", 1)
        require(index["pin"] == PIN and h == (power_extended.MANIFEST if extended else MANIFEST),
                "wrong candidate manifest")
        item, = [i for i in index["entries"] if i["part_id"] == pid]
        desc, digest = read(root, batch / pid / "spice.json", 1)
        require(item["sha256"] == digest and item["review"]["status"] == "candidate"
                and item["filename"] == case["filename"], "wrong binding")
        size = item["size_bytes"]
        identity.update(candidate_sha256=digest)
    data = desc["data"]
    require(desc["basis"] == "vendor"
            and desc["part_revision"] == chip["revision"]
            and all(desc[k] == chip[k] for k in ("part_id", "mpn", "symbol_sha256", "land_sha256"))
            and data["file_sha256"] == case["model_sha256"] and data["entry_point"] == case["entry"]
            and [p["symbol_pin"] for p in data["ports"]] == PORTS[pid].split(), "wrong binding")
    raw = None
    for f in (folder / case["filename"], folder / "spice" / (data["file_sha256"]+".cir")):
        if f.exists() or f.is_symlink():
            require(f.resolve() == f and f.is_file() and 0 < f.stat().st_size < 2**21
                    and (size is None or f.stat().st_size == size),
                    "invalid vendor file")
            raw = f.read_bytes()
            require(sha256(raw).hexdigest() == data["file_sha256"], "wrong vendor bytes")
    if raw is None:
        raise FileNotFoundError(case["filename"])
    header, = re.findall(rb"(?im)^\.subckt[ \t]+"+case["entry"].encode()+rb"[ \t]+(.+)$",
                         re.sub(rb"\r?\n\+", b" ", raw))
    require(header.decode("ascii").split("PARAMS:")[0].split() == [p["name"] for p in data["ports"]],
            "wrong vendor header")
    model = power_extended.prepare(key, raw) if extended else power_protection.prepare(key, raw)
    if key == "buck":
        model, count = re.subn(rb"(?im)^\.ic[ \t]+V\(EN \)=0", b"* EN IC at top level", raw)
        require(count == 1, "expected one EN IC")
    identity.update(vendor_sha256=data["file_sha256"],
                    effective_sha256=sha256(model).hexdigest())
    return identity, model


def decks(key, model, limit_ns):
    c = CASES[key]
    body = [f"XU1 {c['ports']} {c['entry']}", *c["lines"], *c["passives"]]
    tran = f".tran {c['step_ns']}n {c['stop_us']}u"
    title = "TI test" if key == "transition" else "Power test"
    save = " ".join([*(f"v({n})" for n in c["voltages"]), *(f"i({n})" for n in c["currents"])])
    opts = ".options "+c.get("options", "method=gear reltol=0.001 klu")
    external = "\n".join([title, *([".include vendor.lib"] if model else []), *body, opts, ".save "+save,
                          tran+f" 0 {limit_ns:g}n", ".end", ""]).encode("ascii")
    net = [title, *([model.decode("cp1252").replace("\r\n", "\n")] if model else []), *body, tran, ".end", ""]
    request = dict(netlist="\n".join(net), voltages=c["voltages"], currents=c["currents"], integration="gear")
    if key == "buck_proxy":
        request["max_internal_step_s"] = 50e-9
    return request, external


def transition(columns):
    require(set(columns) == {"time", *BB["voltages"], *BB["currents"]}, "wrong transition probes")
    t = columns["time"]
    require(len(t) > 1 and t[0] == 0 and abs(t[-1]-.0024) < 1e-15
            and all(0 < b-a <= 100e-9 + 1e-17 for a, b in zip(t, t[1:]))
            and all(len(col) == len(t) and all(map(math.isfinite, col)) for col in columns.values()),
            "incomplete transition run")
    out = columns["out"]
    windows = {}
    for name, lo, hi in [("buck", 1050, 1200), ("boost", 1650, 1800), ("restored", 2250, 2400)]:
        i, j = bisect_left(t, lo*1e-6), bisect_right(t, hi*1e-6)
        v = out[i:j]
        mean = sum((out[k]+out[k-1])*(t[k]-t[k-1]) for k in range(i+1, j))/(2*(t[j-1]-t[i]))
        windows[name] = dict(mean_v=mean, ripple_v=max(v)-min(v), pg_min_v=min(columns["pg"][i:j]),
                             min_v=min(v), max_v=max(v), min_input_v=min(columns["in"][i:j]),
                             max_input_v=max(columns["in"][i:j]))
        for n in ("sw1", "sw2"):
            w = columns[n][i:j]
            windows[name][n+"_cycles"] = sum(a < 1.5 <= b for a, b in zip(w, w[1:]))
    stable = out[bisect_left(t, .00105):]
    t90 = next((x for x, y in zip(t, out) if y >= 2.97), None)
    checks = dict(started=abs(out[0]) < .1 and t90 is not None and 10e-6 < t90 < .00105,
                  regulated=all(abs(u["mean_v"]-3.3) <= .099 for u in windows.values()),
                  stimulus=all(max(abs(windows[n][k]-v) for k in ("min_input_v", "max_input_v")) < .001
                               for n, v in [("buck", 3.7), ("boost", 2.7), ("restored", 3.7)]),
                  excursion=min(stable) >= 3.135 and max(out) <= 3.465,
                  ripple=all(u["ripple_v"] < .066 for u in windows.values()),
                  pg=all(u["pg_min_v"] > 2.3 for u in windows.values()),
                  switching=windows["buck"]["sw1_cycles"] > 5 and windows["boost"]["sw2_cycles"] > 5
                  and windows["restored"]["sw1_cycles"] > 5)
    return dict(windows=windows, peak_v=max(out), transfer_min_v=min(stable),
                t90_s=t90, criteria=checks,
                status="PASS" if all(checks.values()) else "FAIL")


def measure(key, columns):
    if key in power_extended.CASES:
        return power_extended.measure(key, columns)
    if key == "transition":
        return transition(columns)
    if key in ("buck", "buck_proxy"):
        return power_buck.measure("buck_proxy", columns)
    return power_protection.measure(key, columns)
