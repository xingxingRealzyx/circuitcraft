"""Generate switched TPS63000 tolerance trials and differential return-ratio probes."""
from itertools import product
import math

from check_library_passives import require

from power_cases import CASES, fixtures

# Frequencies on integer bins of both 500 us records. Avoid even harmonics of
# other probes wherever possible. Peak worst-case drive is below 20 mV.
TONES = (2, 5, 9, 17, 29, 43, 59, 79, 107, 139, 167, 197)
FREQUENCIES = tuple(2000 * k for k in TONES)


def corners():
    return product((3.5, 4.2), (50, 100), (0, 60), (-1, 1))


def stimulus(ports, model, pf, vin=3.7, load=100, temp=27, corner=0, step=20, drive=0):
    """Vary the divider in opposite directions, C/L in two grouped extremes.
    These are engineering stresses, not guarantees of installed tolerances.
    """
    _, req = fixtures(CASES["filtered"], ports, model)
    # Only replace the fixture following the checked XU1 line.
    prefix, _ = req["netlist"].rsplit("\nV1 in 0 PWL(", 1)
    lines = [prefix, f".temp {temp}", f"V1 in 0 PWL(0 0 100u {vin:g})"]
    sense = "sense" if drive else "out"
    for part in CASES["filtered"].passives:
        ref, a, b, value = part.split()
        if ref == "R1":
            a = sense
        if corner and ref in ("C2", "C3", "L1", "R1", "R2", "R3", "R4"):
            tol = {"C": -.10, "L": -.20, "R": .01}[ref[0]]
            if ref in ("R3", "R4"):
                tol *= -1
            value = f"{float(value[:-1])*(1+tol*corner):.12g}{value[-1]}"
        lines.append(f"{ref} {a} {b} {value}")
    if pf:
        lines.append(f"C5 {sense} fb {pf*(1-.05*corner):.12g}p")
    lines.append(f"Rload out 0 {3300/load:.16g}")
    req["currents"].append("V1")
    if drive:
        req["voltages"].append("sense")
        for index, hz in enumerate(FREQUENCIES):
            node = "out" if index == len(FREQUENCIES)-1 else f"inj{index}"
            lines.append(f"Vinj{index} {sense} {node} SIN(0 {drive*.001:g} {hz} 500u)")
            sense = node
    else:
        lines.append(f"Irelease 0 out PWL(0 0 600u 0 602u {load/2:g}m 750u {load/2:g}m 752u 0)")
    lines.extend([f".tran {max(25 if drive else 12.5, step):g}n {2000 if drive else 1000}u", ".end", ""])
    req["netlist"] = "\n".join(lines)
    if drive or step < 12.5:
        req["max_internal_step_s"] = step*1e-9
    return req


def external(req, model, step):
    # Preserve the same TI sharp corner as the existing TPS63000 comparison.
    text = req["netlist"]
    original = model.decode("cp1252").replace("\r\n", "\n")
    head, sep, _ = text.replace(original, ".include vendor.lib", 1).rpartition("\n.tran ")
    if not sep or ".include vendor.lib" not in head:
        raise ValueError("missing transient or model")
    save = " ".join([*(f"v({n})" for n in req["voltages"]), *(f"i({n})" for n in req["currents"])])
    return "\n".join([head, ".options method=trap reltol=0.001", ".save "+save,
                      f".tran 20n 1000u 0 {step}n", ".control",
                      "altermod xu1.x_u5_d1:xfer_g1 input_domain=1e-12", ".endc", ".end", ""]).encode("ascii")


# A higher/lower VOUT group is not an exhaustive component tolerance box.
CAPACITORS = {1.5: "C237515", 16: "C48836", 20: "C91702", 22: "C1653",
              33: "C1663", 47: "C1671", 100: "C14858"}
NOMINAL = (3.7, 100, 27, 0)
LOOP_STRESSES = ((3.5, 100, 60, 1), (4.2, 50, 0, -1))


def inspect_caps(inspect):
    parts = {}
    for pf, pid in CAPACITORS.items():
        row = inspect(pid)
        part, n = row["part"], row["nominal"]
        require(part["part_id"] == n["part_id"] == pid and n["basis"] == "nominal"
                and n["element"] == "C" and n["symbol_pins"] == ["1", "2"]
                and part["pin_pads"] == {"1": ["1"], "2": ["2"]}
                and math.isclose(n["value_si"], pf*1e-12, rel_tol=1e-12), "wrong Cff candidate")
        parts[pf] = dict(part_id=pid, revision=part["revision"], mpn=part["mpn"], pf=pf)
    return parts
