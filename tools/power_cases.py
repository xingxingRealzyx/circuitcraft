"""Fixed offline fixtures. No SPICE token or filesystem path comes from the BOM."""
from dataclasses import dataclass
from hashlib import sha256
import math
from pathlib import Path
import re

import check_library_passives as library
from check_library_passives import require
from compare_tps62162 import digest_json


@dataclass(frozen=True)
class Case:
    chip: str
    mpn: str
    model_sha256: str
    pin_names: str
    nets: str
    ports: str
    order: str
    passives: tuple
    vin: float
    vout: float
    load_ma: int
    release_us: int
    restore_us: int
    disable_us: int
    stop_us: int
    window_us: int
    batch: str = "ti-p1"
    vbias: float = 0.

    @property
    def buck(self):
        return "SW" in self.nets.split()

    @property
    def control(self):
        return next((name for name in ("PG", "ON", "EN") if name in self.nets.split()), None)

    @property
    def probes(self):
        if self.buck:
            return ["in", "out", "fb", "sw", "pg"], ["L1"]
        voltages = ["in", "out"]
        if self.disable_us:
            voltages.append("en")
        if self.vbias:
            voltages.append("bias")
        return voltages, ["V1"]

    @property
    def step_ns(self):
        return 10 if self.buck else 100

    @property
    def references(self):
        if self.batch == "ti-p1b":
            return {"reference": 10, "reference_fine": 5}
        return {"reference": self.step_ns}

    @property
    def count(self):
        return self.stop_us * 1000 // self.step_ns + 1


# Pin order and test conditions are independent of the candidate metadata.
def tlv755(chip, digest, voltage, batch):
    return Case(chip, chip + "DBVR", digest,
                "IN GND EN NC OUT", "VIN GND EN - VOUT", "EN GND VIN VOUT NC", "32154",
                ("C1 in 0 4.7u", "C2 out 0 4.7u"), 4.3, voltage, 50, 900, 1200, 1500, 2500, 100, batch)


CASES = {
    "buck": Case("TPS62160", "TPS62160DSGR",
                 "1b8d8b1883d445100823e3bbf9373b1f72035bc294cb9f612e7baff1117b4391",
                 "PGND VIN EN AGND FB VOS SW PG EP", "GND VIN VIN GND FB VOUT SW PG GND",
                 "VIN EN AGND PGND ETPAD PG FB VOS SW", "234198567",
                 ("C1 in 0 10u", "C2 out 0 22u", "L1 sw out 2.2u", "R1 out fb 100k",
                  "R2 fb 0 100k", "R3 out pg 100k"),
                 5., 1.6, 300, 360, 460, 0, 600, 40),
    "ldo": tlv755("TLV75533P", "965b1877f574dab28e6e0a3ee9098a75325cf104ddf7cd103fc6307c2a918d34",
                  3.3, "ti-p1"),
    "switch": Case("TPS22919", "TPS22919DCKR",
                   "4e691eb0d1388c1d106735fef0d490bad269fd48f4abaf90e2814d6218587c72",
                   "IN GND ON NC QOD VOUT", "VIN GND ON - VOUT VOUT", "GND ON QOD VIN VOUT", "23516",
                   ("C1 in 0 10u", "C2 out 0 1u"), 3.3, 3.3, 100, 4300, 4800, 5500, 6000, 100),
    "ldo18": tlv755("TLV75518P", "0bd1bceca2aca3ca91658e8c05b99553bfbef1ee6d40ee635308251518dc04d7",
                    1.8, "ti-p1b"),
    "ldo28": tlv755("TLV75528P", "dea9e0381af6b80cb78f5e69b92d087ba3263741bba1eac60e627f441054b99c",
                    2.8, "ti-p1b"),
    "always": Case("TPS70933", "TPS70933DBVR",
                   "5cc2e24e655297011c7dd3964b0f68522342012f631c89e8388c1174ba607d3e",
                   "IN GND EN NC OUT", "VIN GND - - VOUT", "IN GND EN OUT NC", "12354",
                   ("C1 in 0 1u", "C2 out 0 4.7u"), 5., 3.3, 50, 1500, 2000, 0, 2500, 100, "ti-p1b"),
    "slew": Case("TPS22918", "TPS22918DBVR",
                 "de4d6521d9e6ae4c6352d52fe26bffc16a9b5ad91c3cfac6e75e9ef5b1545fba",
                 "VIN GND ON CT QOD VOUT", "VIN GND ON - VOUT VOUT", "VIN ON CT VOUT QOD GND", "134652",
                 ("C1 in 0 10u", "C2 out 0 1u"), 3.3, 3.3, 100, 1000, 1400, 1800, 2300, 100, "ti-p1b"),
    "bias": Case("TPS22965", "TPS22965DSGR",
                 "2395d199f9fb2831c25e10ad269fceb84cac803a96af8d79b39fd383c8e42ec4",
                 "VIN VIN ON VBIAS GND CT VOUT VOUT EP", "VIN VIN ON VBIAS GND - VOUT VOUT GND",
                 "CT ON VIN_1 VIN_2 VOUT_1 VOUT_2 VBIAS GND", "63128745",
                 ("C1 in 0 10u", "C2 out 0 1u", "C3 bias 0 0.1u"),
                 3.3, 3.3, 200, 1000, 1400, 1800, 2300, 100, "ti-p1b", vbias=5.),
}
NODES = {"VIN": "in", "VOUT": "out", "FB": "fb", "PG": "pg", "SW": "sw",
         "GND": "0", "ON": "en", "EN": "en", "VBIAS": "bias"}
CANDIDATES = Path("sources/electrical")


class MissingModel(FileNotFoundError):
    """Authorized local bytes have not been supplied for this fixture."""


def numbered(names):
    return {str(i): None if name == "-" else name for i, name in enumerate(names.split(), 1)}


def vendor_bytes(directory, case, size):
    """Accept an original file or the library tool's content-addressed staging directory."""
    filename = case.chip + "_TRANS.lib"
    staged = directory / "spice" / (case.model_sha256 + ".cir")
    raw = None
    for path in (directory / filename, staged):
        if not path.exists() and not path.is_symlink():
            continue
        require(path.resolve() == path and path.is_file() and path.stat().st_size == size <= 2**21,
                "invalid local TI file")
        raw = path.read_bytes()
        require(sha256(raw).hexdigest() == case.model_sha256, "wrong TI model bytes")
    if raw is None:
        raise MissingModel(filename)
    logical = re.sub(rb"\r?\n\+", b" ", raw)
    match, = re.findall(rb"(?im)^\.subckt[ \t]+" + case.chip.encode() + rb"_TRANS[ \t]+(.+)$", logical)
    require(match.decode("ascii").split() == case.ports.split(), "unexpected TI header")
    return raw


def verify_template(case, template, descriptor, inspect):
    """Check both the symbol binding and the exact operating point/topology."""
    ratings = {"vin": (case.vin, "V"), "iout": (case.load_ma / 1000, "A")}
    if case.control != "ON":
        ratings["vout"] = case.vout, "V"
    expected = {"VIN", "VOUT", "GND"}
    if case.control:
        expected.add(case.control)
    if case.vbias:
        expected.add("VBIAS")
    require(template["format"] == "pcbcraft.application/1" and template["state"] == "reviewed"
            and type(template["revision"]) is int and template["revision"] == 1
            and len(template["ports"]) == len(expected) and set(template["ports"]) == expected
            and set(template["inputs"]) == set(ratings),
            "unexpected application or revision")
    for key, (value, unit) in ratings.items():
        spec = template["inputs"][key]
        require(all(type(spec[k]) in (int, float) and math.isfinite(spec[k]) for k in ("min", "default", "max"))
                and spec["min"] <= spec["default"] == value <= spec["max"] and spec["unit"] == unit,
                "unexpected operating point")
    parts = {p["ref"]: p for p in template["parts"]}
    require(set(parts) == {"U1", *(p.split()[0] for p in case.passives)}
            and len(parts) == len(template["parts"]), "fixture BOM mismatch")
    info = {}
    for name, p in parts.items():
        pid = p["part_id"]
        require("select" not in p and re.fullmatch(r"C\d{1,12}", pid, re.ASCII), "invalid BOM entry")
        row = inspect(pid)
        part = row["part"]
        require(part["part_id"] == pid and part["mpn"] == p["mpn"]
                and set(part["pin_names"]) == set(p["pins"])
                and part["pin_pads"] == {k: [k] for k in p["pins"]}, "part or pad mismatch")
        info[name] = row
    u1 = info["U1"]["part"]
    require(u1["mpn"] == case.mpn and u1["pin_names"] == numbered(case.pin_names)
            and parts["U1"]["pins"] == numbered(case.nets), "unexpected chip, pinout or wiring")
    require(descriptor["format"] == "craft.model/1" and descriptor["basis"] == "vendor"
            and descriptor["part_revision"] == u1["revision"]
            and all(descriptor[k] == u1[k] for k in ("part_id", "mpn", "symbol_sha256", "land_sha256")),
            "descriptor identity mismatch")
    data = descriptor["data"]
    require(data["kind"] == "spice" and data["entry_point"] == case.chip + "_TRANS"
            and data["file_sha256"] == case.model_sha256
            and data["ports"] == [dict(name=n, symbol_pin=p) for n, p in zip(case.ports.split(), case.order)],
            "TI port binding mismatch")
    for line in case.passives:
        name, a, b, token = line.split()
        v = float(token[:-1]) * {"u": 1e-6, "k": 1e3}[token[-1]]
        spec = info[name]["nominal"]
        pins = parts[name]["pins"]
        require(spec["basis"] == "nominal" and spec["part_id"] == parts[name]["part_id"]
                and spec["element"] == name[0] and spec["symbol_pins"] == ["1", "2"]
                and set(pins) == {"1", "2"} and [NODES[pins[k]] for k in ("1", "2")] == [a, b]
                and math.isclose(spec["value_si"], v, rel_tol=1e-12), "passive or wiring mismatch")
    # A null pin is individually open. In particular the internal EN pull-up
    # of the always-on regulator must never be shorted to a different NC pin.
    pins = parts["U1"]["pins"]
    isolated = [k for k in case.order if pins[k] is None]
    opens = {k: ("nc" if len(isolated) == 1 else "nc" + k) for k in isolated}
    return " ".join(opens[k] if k in opens else NODES[pins[k]] for k in case.order)


def bind(root, sdk, pin, app, case, vendor_dir):
    candidates = CANDIDATES / case.batch
    manifest, index_hash = library.read(root, candidates / "manifest.json", 1)
    require(manifest["format"] == "craft.spice-candidates/1" and manifest["pin"] == pin
            and manifest["revision"] == 1, "stale TI candidate index")
    pid = app["part_id"]
    require(re.fullmatch(r"C\d{1,12}", pid, re.ASCII), "invalid primary part")
    entry, = [e for e in manifest["entries"] if e["part_id"] == pid]
    descriptor, model_hash = library.read(root, candidates / pid / "spice.json", 1)
    filename = case.chip + "_TRANS.lib"
    require(entry["kind"] == "spice" and entry["review"]["status"] == "candidate"
            and entry["sha256"] == model_hash and entry["filename"] == filename
            and descriptor["part_id"] == pid, "unrecognized candidate")
    template = app["template"]
    require(app["id"] == template["id"] and app["revision"] == template["revision"],
            "template identity mismatch")

    def inspect(part):
        row = digest_json(library.run([sdk, "inspect", root, part]))
        require(row["pin"] == pin, "inconsistent SDK release")
        return row

    ports = verify_template(case, template, descriptor, inspect)
    vendor = vendor_bytes(vendor_dir, case, entry["size_bytes"])
    identity = dict(application=app["id"], revision=app["revision"], main_part_id=pid,
                    mpn=case.mpn, candidate_index_sha256=index_hash, descriptor_sha256=model_hash,
                    vendor_sha256=case.model_sha256, binding="candidate")
    return identity, ports, vendor


def fixtures(case, ports, vendor, *, reference="reference"):
    """One checked physical circuit, two simulation front ends."""
    t1, t2, off = case.release_us, case.restore_us, case.disable_us
    lines = [f"{case.chip} application transient", ".include vendor.lib",
             f"XU1 {ports} {case.chip}_TRANS", f"V1 in 0 PWL(0 0 100u {case.vin:g})"]
    if off:
        lines.append(f"Ven en 0 PWL(0 0 150u 0 152u 3.3 {off}u 3.3 {off+2}u 0)")
    if case.vbias:
        lines.append(f"Vbias bias 0 PWL(0 0 100u {case.vbias:g})")
    resistance = case.vout * 1000 / case.load_ma
    lines.extend([*case.passives, f"Rload out 0 {resistance:.16g}",
                  f"Irelease 0 out PWL(0 0 {t1}u 0 {t1+2}u {case.load_ma//2}m {t2}u {case.load_ma//2}m {t2+2}u 0)"])
    vs, amps = case.probes
    step = f"{case.step_ns}n"
    tran = f".tran {step} {case.stop_us}u"
    save = " ".join([*(f"v({x})" for x in vs), f"i({amps[0]})"])
    options = ".options method=gear reltol=0.001"
    if len(case.references) > 1:
        options += " klu"
    external = "\n".join([*lines, options, ".save " + save,
                          tran + f" 0 {case.references[reference]}n", ".end", ""]).encode("ascii")
    # TPS22919 uses CP1252 punctuation in a comment. Verify the untouched bytes
    # before decoding, and do not translate the vendor expressions.
    lines[1] = vendor.decode("cp1252").replace("\r\n", "\n")
    return external, dict(netlist="\n".join([*lines, tran, ".end", ""]), integration="gear",
                          voltages=vs, currents=amps)
