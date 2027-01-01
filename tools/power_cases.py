"""Fixed offline fixtures. No SPICE token or filesystem path comes from the BOM."""
from dataclasses import dataclass, replace
from hashlib import sha256
from functools import cached_property
import math
from pathlib import Path
import re

import check_library_passives as library
from check_library_passives import require
from check_power_tree import M27_PIN, PIN
from compare_tps62162 import digest_json
from power_run import reviewed_spice


@dataclass(frozen=True)
class Case:
    chip: str
    mpn: str
    model_sha256: str
    pin_names: str
    nets: str
    ports: str
    order: tuple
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
    topology: str = "linear"
    feedforward: bool = False

    def __post_init__(self):
        # PSpice port numbers are tokens, including two-digit pad numbers.
        pins = tuple(self.order.split() if isinstance(self.order, str) and " " in self.order else self.order)
        require(len(pins) == len(self.ports.split()) and len(set(pins)) == len(pins)
                and all(p in numbered(self.pin_names) for p in pins), "invalid model pin order")
        object.__setattr__(self, "order", pins)

    @property
    def buck(self):
        return self.topology == "buck"

    @property
    def control(self):
        return next((name for name in ("PG", "ON", "EN") if name in self.nets.split()), None)

    @property
    def probes(self):
        if self.buck:
            return ["in", "out", "fb", "sw", "pg"], ["L1"]
        if self.topology == "boost":
            return ["in", "out", "fb", "sw", "en"], ["L1"]
        if self.topology == "buck_boost":
            nodes = ["in", "out", "sw1", "sw2"]
            if "FB" in self.nets.split():
                nodes.append("fb")
            return nodes, ["L1"]
        if self.topology == "efuse":
            return ["in", "out", "en", "vio", "flt", "ilm"], ["V1"]
        voltages = ["in", "out"]
        if self.disable_us:
            voltages.append("en")
        if self.vbias:
            voltages.append("bias")
        return voltages, ["V1"]

    @property
    def step_ns(self):
        if self.topology in ("boost", "buck_boost"):
            return 20
        if self.topology == "efuse":
            return 50
        return 10 if self.buck else 100

    @property
    def references(self):
        if self.topology in ("boost", "buck_boost") and self.chip != "TPS63000":
            return {"reference": 20, "reference_fine": 10}
        if self.batch in ("ti-p1b", "ti-p1c"):
            return {"reference": 10, "reference_fine": 5}
        return {"reference": self.step_ns}

    @property
    def reference_method(self):
        return "trap" if self.chip == "TPS63000" else "gear"

    @cached_property
    def times_ns(self):
        """Independent expected aperture including every off-grid source corner."""
        stop = self.stop_us * 1000
        regular = range(0, stop + 1, self.step_ns)
        if self.chip == "TPS61220":
            delay, period, offsets = 10000, 2000, (10, 1550)
        elif self.chip in ("TPS63030", "TPS63031"):
            delay, period, offsets = 0, 417, (0, 1, 23, 24)
        else:
            return regular
        extra = {t + dt for t in range(delay, stop, period) for dt in offsets if t + dt <= stop}
        return tuple(sorted(extra.union(regular)))

    @property
    def count(self):
        return len(self.times_ns)


def numbered(names):
    return {str(i): None if name == "-" else name for i, name in enumerate(names.split(), 1)}


# Pin order and test conditions are independent of the candidate metadata.
def tlv755(chip, digest, voltage, batch):
    return Case(chip, chip + "DBVR", digest,
                "IN GND EN NC OUT", "VIN GND EN - VOUT", "EN GND VIN VOUT NC", "32154",
                ("C1 in 0 4.7u", "C2 out 0 4.7u"), 4.3, voltage, 50, 900, 1200, 1500, 2500, 100, batch)


BB_CAPS = ("C1 in 0 10u", "C2 out 0 10u", "C3 out 0 10u", "C4 in 0 0.1u")
BB_DIVIDER = ("R1 out divh 887k", "R2 divh fb 10k", "R3 fb divl 150k", "R4 divl 0 10k")
BB_NAMES = "VOUT L2 PGND L1 VIN EN PS/SYNC VINA GND FB EP"
BB_PORTS = "EN FB L1 L2 PS_SYNC VIN VOUT GND VINA PGND PAD"
BB_ORDER = "6 10 4 2 7 5 1 9 8 3 11"

CASES = {
    "buck": Case("TPS62160", "TPS62160DSGR",
                 "1b8d8b1883d445100823e3bbf9373b1f72035bc294cb9f612e7baff1117b4391",
                 "PGND VIN EN AGND FB VOS SW PG EP", "GND VIN VIN GND FB VOUT SW PG GND",
                 "VIN EN AGND PGND ETPAD PG FB VOS SW", "234198567",
                 ("C1 in 0 10u", "C2 out 0 22u", "L1 sw out 2.2u", "R1 out fb 100k",
                  "R2 fb 0 100k", "R3 out pg 100k"),
                 5., 1.6, 300, 360, 460, 0, 600, 40, topology="buck"),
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
    "efuse": Case("TPS259531", "TPS259531DSGR",
                  "8e1a2c0fe53f77df61b8d22823ad80527fb2c205ecc42cccec3908df62d8fb07",
                  "dVdt EN/UVLO IN IN OUT FLT# ILM GND GND", "- EN VIN VIN VOUT FLT_N ILM GND GND",
                  "dVdT EN_UVLO FLT GND_0 GND_1 ILIM OUT VIN_0 VIN_1", "126897534",
                  ("C1 in 0 0.1u", "C2 out 0 1u", "R1 ilm 0 1.1k", "R2 vio flt 10k"),
                  5., 5., 500, 1100, 1400, 2200, 2400, 100, "ti-p1c", topology="efuse"),
    "boost": Case("TPS61220", "TPS61220DCKR",
                  "8ce80343fa366514e9936248d81fa78f961d24787465a8a48357f1c45f2698a3",
                  "VIN FB GND VOUT L EN", "VIN FB GND VOUT SW EN", "L VIN EN GND VOUT FB", "516342",
                  ("C1 in 0 10u", "C2 out 0 10u", "L1 in sw 10u", "R1 out fb 900k", "R2 fb 0 100k"),
                  2.4, 5., 20, 388, 455, 0, 540, 40, "ti-p1c", topology="boost"),
    "adjustable": Case("TPS63030", "TPS63030DSKR",
                       "937df185be5d0af169606b01b9758c3c30291167cf794070379cfde3ce0c292f",
                       BB_NAMES, "VOUT SW2 GND SW1 VIN VIN VIN VIN GND FB GND", BB_PORTS, BB_ORDER,
                       BB_CAPS + ("L1 sw1 sw2 1.5u",) + BB_DIVIDER,
                       3.7, 3.3, 100, 600, 750, 0, 1000, 50, "ti-p1c", topology="buck_boost"),
    "fixed": Case("TPS63031", "TPS63031DSKR",
                  "549047c4c8a11f3f20d1dff78e21166d62e27fc29d864bd883376f444e3aba9f",
                  BB_NAMES, "VOUT SW2 GND SW1 VIN VIN VIN VIN GND VOUT GND", BB_PORTS, BB_ORDER,
                  BB_CAPS + ("L1 sw1 sw2 1.5u",),
                  3.7, 3.3, 100, 600, 750, 0, 1000, 50, "ti-p1c", topology="buck_boost"),
    "filtered": Case("TPS63000", "TPS63000DRCR",
                     "ca563e500eafe1153ae02b0acb4876943652eac6618ed58c28b6294a1a56de94",
                     BB_NAMES, "VOUT SW2 GND SW1 VIN VINA VINA VINA GND FB GND",
                     "VOUT L2 PGND L1 VIN EN PS_SYNC VINA GND FB", "1 2 3 4 5 6 7 8 9 10",
                     BB_CAPS[:3] + ("C4 vina 0 0.1u", "R5 in vina 100", "L1 sw1 sw2 2.2u") + BB_DIVIDER,
                     3.7, 3.3, 100, 600, 750, 0, 1000, 50, "ti-p1c", topology="buck_boost"),
}
# Separate engineering experiment. The reviewed BOM is checked without
# modifications, then the extra part is inspected against the same SDK pin.
CASES["feedforward"] = replace(CASES["filtered"], feedforward=True)
NODES = {"VIN": "in", "VOUT": "out", "FB": "fb", "PG": "pg", "SW": "sw",
         "VIO": "vio", "FLT_N": "flt", "ILM": "ilm", "SW1": "sw1", "SW2": "sw2",
         "DIVH": "divh", "DIVL": "divl", "VINA": "vina",
         "GND": "0", "ON": "en", "EN": "en", "VBIAS": "bias"}
CANDIDATES = Path("sources/electrical")


class MissingModel(FileNotFoundError):
    """Authorized local bytes have not been supplied for this fixture."""


def vendor_bytes(directory, case, size):
    """Accept an original file or the library tool's content-addressed staging directory."""
    filename = case.chip + "_TRANS.lib"
    staged = directory / "spice" / (case.model_sha256 + ".cir")
    raw = None
    for path in (directory / filename, staged):
        if not path.exists() and not path.is_symlink():
            continue
        require(path.resolve() == path and path.is_file() and 0 < path.stat().st_size <= 2**21
                and (size is None or path.stat().st_size == size),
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
    if case.control != "ON" and case.topology != "efuse":
        ratings["vout"] = case.vout, "V"
    expected = {"VIN", "VOUT", "GND"}
    if case.control:
        expected.add(case.control)
    if case.vbias:
        expected.add("VBIAS")
    if case.topology == "efuse":
        expected.update(("VIO", "FLT_N"))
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
        v = float(token[:-1]) * {"u": 1e-6, "k": 1e3}[token[-1]] if token[-1].isalpha() else float(token)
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


def feedforward_part(inspect):
    row = inspect("C1671")
    part, nominal = row["part"], row["nominal"]
    require(part["part_id"] == nominal["part_id"] == "C1671" and part["mpn"] == "CL10C470JB8NNNC"
            and part["revision"] == "r1" and part["pin_pads"] == {"1": ["1"], "2": ["2"]}
            and nominal["element"] == "C" and nominal["basis"] == "nominal"
            and nominal["symbol_pins"] == ["1", "2"] and nominal["unit"] == "F"
            and math.isclose(nominal["value_si"], 47e-12, rel_tol=1e-12), "incorrect feedforward capacitor")
    return dict(ref="C5", part_id=part["part_id"], mpn=part["mpn"], revision=part["revision"],
                value_f=nominal["value_si"], pins={"1": "VOUT", "2": "FB"})


def bind(root, sdk, pin, app, case, vendor_dir):
    pid = app["part_id"]
    require(re.fullmatch(r"C\d{1,12}", pid, re.ASCII), "invalid primary part")
    template = app["template"]
    require(app["id"] == template["id"] and app["revision"] == template["revision"],
            "template identity mismatch")

    def inspect(part):
        row = digest_json(library.run([sdk, "inspect", root, part]))
        require(row["pin"] == pin, "inconsistent SDK release")
        return row

    released = reviewed_spice(root, pid, inspect(pid)) if pin == M27_PIN else None
    if released:
        descriptor, model_hash = released
        size = None  # Approved file SHA-256 is authoritative, still cap the local read.
        provenance = dict(binding="reviewed")
    else:
        candidates = CANDIDATES / case.batch
        manifest, index_hash = library.read(root, candidates / "manifest.json", 1)
        source_pin = PIN if pin == M27_PIN else pin
        require(manifest["format"] == "craft.spice-candidates/1" and manifest["pin"] == source_pin
                and manifest["revision"] == 1, "stale TI candidate index")
        entry, = [e for e in manifest["entries"] if e["part_id"] == pid]
        descriptor, model_hash = library.read(root, candidates / pid / "spice.json", 1)
        require(entry["kind"] == "spice" and entry["review"]["status"] == "candidate"
                and entry["sha256"] == model_hash and entry["filename"] == case.chip + "_TRANS.lib"
                and descriptor["part_id"] == pid, "unrecognized candidate")
        size = entry["size_bytes"]
        provenance = dict(binding="candidate", candidate_index_sha256=index_hash)
    ports = verify_template(case, template, descriptor, inspect)
    vendor = vendor_bytes(vendor_dir, case, size)
    identity = dict(application=app["id"], revision=app["revision"], main_part_id=pid,
                    mpn=case.mpn, descriptor_sha256=model_hash,
                    vendor_sha256=case.model_sha256, **provenance)
    if case.feedforward:
        identity.update(study="feedforward", added_part=feedforward_part(inspect))
    effective, edits = normalize_vendor(case, vendor)
    if edits:
        identity.update(compatibility_edits=edits, effective_vendor_sha256=sha256(effective).hexdigest())
    return identity, ports, effective


def normalize_vendor(case, original):
    """Only deterministic syntax repairs on byte-exact inputs. Both engines see the same bytes."""
    if case.chip not in ("TPS61220", "TPS63000"):
        return original, []
    require(sha256(original).hexdigest() == case.model_sha256, "unknown vendor revision")
    if case.chip == "TPS61220":
        # The fourth pair in one TABLE has no closing delimiter in SLVMAK1A.
        data = original[:5630] + b")" + original[5630:]
        expected = "14c859fa09593b9917c26f730d504f3d93ca39ce56a419b0fef40cef7020c90f"
        edits = ["close_table_pair_at_byte_5630"]
    else:
        # Repeated marker confuses the external parser. IKF=0 asks for the
        # default disabled effect but raises a warning in ngspice.
        data = original.replace(b"PARAMS: PARAMS:", b"PARAMS:").replace(b"Ikf=0 ", b"")
        expected = "e0f8a2e868c7797ac59b13e5c1b2e0c4ecd1a91a8eb1dcf5022ac38c2829f939"
        edits = ["collapse_repeated_params_markers", "omit_disabled_ikf"]
    require(sha256(data).hexdigest() == expected, "unrecognized compatibility result")
    return data, edits


def fixtures(case, ports, vendor, *, reference="reference"):
    """One checked physical circuit, two simulation front ends."""
    t1, t2, off = case.release_us, case.restore_us, case.disable_us
    lines = [f"{case.chip} application transient", ".include vendor.lib",
             f"XU1 {ports} {case.chip}_TRANS", f"V1 in 0 PWL(0 0 100u {case.vin:g})"]
    if off:
        lines.append(f"Ven en 0 PWL(0 0 150u 0 152u 3.3 {off}u 3.3 {off+2}u 0)")
    if case.vbias:
        lines.append(f"Vbias bias 0 PWL(0 0 100u {case.vbias:g})")
    if case.topology == "boost":
        lines.append(f"Ven en 0 PWL(0 0 150u 0 152u {case.vin:g})")
    if case.topology == "efuse":
        lines.append("Vio vio 0 PWL(0 0 100u 3.3)")
    resistance = case.vout * 1000 / case.load_ma
    lines.extend([*case.passives, f"Rload out 0 {resistance:.16g}",
                  f"Irelease 0 out PWL(0 0 {t1}u 0 {t1+2}u {case.load_ma//2}m {t2}u {case.load_ma//2}m {t2+2}u 0)"])
    if case.feedforward:
        lines.append("C5 out fb 47p")
    if case.topology == "efuse":
        # Extra conductance in parallel with 10 ohms, not a constant-current
        # sink that would continue pulling the rail below ground.
        lines.extend(["Vstress stress 0 PWL(0 0 1700u 0 1750u 0.5 1950u 0.5 2000u 0)",
                      "Gstress out 0 VALUE={V(stress)*V(out)}"])
    vs, amps = case.probes
    step = f"{case.step_ns}n"
    tran = f".tran {step} {case.stop_us}u"
    save = " ".join([*(f"v({x})" for x in vs), f"i({amps[0]})"])
    options = f".options method={case.reference_method} reltol=0.001"
    if len(case.references) > 1:
        options += " klu"
    if case.topology == "boost":
        options += " maxord=1"
    controls = []
    if case.chip == "TPS63000":
        # ngspice 47 translates the output clamp into a rounded PWL.
        # Match the original sharp knee at VOUT=0 with its minimum domain.
        # This fixed command is never read from a library, file or project.
        controls = [".control", "altermod xu1.x_u5_d1:xfer_g1 input_domain=1e-12", ".endc"]
    external = "\n".join([*lines, options, ".save " + save,
                          tran + f" 0 {case.references[reference]}n", *controls, ".end", ""]).encode("ascii")
    # TPS22919 uses CP1252 punctuation in a comment. Verify the untouched bytes
    # before decoding, and do not translate the vendor expressions.
    lines[1] = vendor.decode("cp1252").replace("\r\n", "\n")
    return external, dict(netlist="\n".join([*lines, tran, ".end", ""]), integration="gear",
                          voltages=vs, currents=amps)
