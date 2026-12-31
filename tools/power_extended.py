"""Hash-bound R30 applications for the fifth TI batch."""

from bisect import bisect_left
from hashlib import sha256
import math

from check_library_passives import require

MANIFEST = "a7bedce082812d9f9b6ccf4321e272bc971cd15393a6cf4f8345bddeb5ce4f52"
PORTS = {
    "C2862740": "1 2 3 4 5",
    "C963430": "1 2 3 4 5",
    "C16430": "9 5 2 8 3 6 7 1 4",
    "C114839": "12 11 10 9 8 6 5 4 13 7 14 3 15 16 1 20",
    "C15483": "8 10 1 12 13 2 15 14 3 4 6",
    "C2845237": "3 1 4 8 9 7 2 5 10 6",
}
CASES = {
    "ldo33": {
        "pid": "C2862740",
        "mpn": "TPS7A2033PDBVR",
        "pins": "VIN GND EN - VOUT",
        "nodes": {"VIN": "in", "GND": "0", "EN": "en", "VOUT": "out"},
        "passives": ["C1 in 0 4.7u", "C2 out 0 4.7u"],
        "ports": "in 0 en nc4 out",
        "entry": "TPS7A20_ADJ_TRANS",
        "basis": "vendor",
        "filename": "TPS7A20_ADJ_TRANS.lib",
        "model_sha256": "154acfdd2199ac44259908b90b07d15bc7e535a45c8c51d1413894c900718b69",
        "voltages": ["in", "out", "en"],
        "currents": ["V1"],
        "lines": [
            ".param V_out=3.3",
            "Ven en 0 PWL(0 0 120u 0 140u 3.3)",
            "V1 in 0 PWL(0 0 100u 4.3)",
            "Rload out 0 66",
            "Ix 0 out PWL(0 0 1750u 0 1752u 0.025 2125u 0.025 2127u 0)",
        ],
        "step_ns": 50,
        "stop_us": 2500,
        "rail": 3.3,
        "load": 0.05,
        "vin": 4.3,
        "notes": "DBV. Set global V_out to 3.3 V.",
    },
    "ldo18": {
        "pid": "C963430",
        "mpn": "TPS7A2018PDBVR",
        "pins": "VIN GND EN - VOUT",
        "nodes": {"VIN": "in", "GND": "0", "EN": "en", "VOUT": "out"},
        "passives": ["C1 in 0 4.7u", "C2 out 0 4.7u"],
        "ports": "in 0 en nc4 out",
        "entry": "TPS7A20_ADJ_TRANS",
        "basis": "vendor",
        "filename": "TPS7A20_ADJ_TRANS.lib",
        "model_sha256": "154acfdd2199ac44259908b90b07d15bc7e535a45c8c51d1413894c900718b69",
        "voltages": ["in", "out", "en"],
        "currents": ["V1"],
        "lines": [
            ".param V_out=1.8",
            "Ven en 0 PWL(0 0 120u 0 140u 3.3)",
            "V1 in 0 PWL(0 0 100u 4.3)",
            "Rload out 0 36",
            "Ix 0 out PWL(0 0 1750u 0 1752u 0.025 2125u 0.025 2127u 0)",
        ],
        "step_ns": 50,
        "stop_us": 2500,
        "rail": 1.8,
        "load": 0.05,
        "vin": 4.3,
        "notes": "DBV. Set global V_out to 1.8 V.",
    },
    "quiet25": {
        "pid": "C16430",
        "mpn": "TPS7A4901DGNR",
        "pins": "VOUT FB - GND VIN NR - VIN GND",
        "nodes": {
            "VOUT": "out",
            "FB": "fb",
            "GND": "0",
            "VIN": "in",
            "NR": "nr",
            "DIVH1": "divh1",
            "DIVH2": "divh2",
        },
        "passives": [
            "C1 in 0 10u",
            "C2 out 0 10u",
            "R1 out divh1 100k",
            "R2 divh1 divh2 10k",
            "R3 divh2 fb 1.1k",
            "R4 fb 0 100k",
            "C3 nr 0 0.01u",
            "C4 out fb 0.01u",
        ],
        "ports": "0 in fb in nc3 nr nc7 out 0",
        "entry": "TPS7A4901_TRANS",
        "basis": "vendor",
        "filename": "TPS7A4901_TRANS.lib",
        "model_sha256": "ec9d3d9086a45e3fe0753c74542d3b2aad2a0cf48926579f292f87348699007e",
        "voltages": ["in", "out", "fb", "nr"],
        "currents": ["V1"],
        "lines": [
            "V1 in 0 PWL(0 0 100u 3.3)",
            "Rload out 0 50",
            "Ix 0 out PWL(0 0 28m 0 28.002m .025 34m .025 34.002m 0)",
        ],
        "step_ns": 500,
        "stop_us": 40000,
        "rail": 2.5,
        "load": 0.05,
        "vin": 3.3,
        "notes": "DGN. PwPd maps to EP. Leave NC and DNC open.",
    },
    "select33": {
        "pid": "C114839",
        "mpn": "TPS7A4700RGWR",
        "pins": "VOUT - VOUT - - - GND GND - - GND GND VIN NR VIN VIN - - - VOUT GND",
        "nodes": {"VOUT": "out", "GND": "0", "VIN": "in", "NR": "nr"},
        "passives": ["C1 in 0 22u", "C2 out 0 22u", "C3 out 0 22u", "C4 out 0 4.7u", "C5 nr 0 1u"],
        "ports": "0 0 nc10 nc9 0 nc6 nc5 nc4 in 0 nr out in in out out",
        "entry": "TPS7A4700_TRANS",
        "basis": "vendor",
        "filename": "TPS7A4700_TRANS.lib",
        "model_sha256": "88df1b58ee2b2a480d502772465c260364ea97d052e97d08e5b40645cf748523",
        "voltages": ["in", "out", "nr"],
        "currents": ["V1"],
        "lines": [
            "V1 in 0 PWL(0 0 100u 5)",
            "Rload out 0 33",
            "Ix 0 out PWL(0 0 56000u 0 56002u 0.05 68000u 0.05 68002u 0)",
        ],
        "step_ns": 1000,
        "stop_us": 80000,
        "rail": 3.3,
        "load": 0.1,
        "vin": 5,
        "notes": "RGW. SENSE tied to OUT. Tie EP to GND separately.",
    },
    "dual_switch": {
        "pid": "C15483",
        "mpn": "TPS63020DSJR",
        "pins": "VIN GND FB VOUT VOUT SW2 SW2 SW1 SW1 VIN VIN VIN VIN PG GND",
        "nodes": {
            "VIN": "in",
            "GND": "0",
            "FB": "fb",
            "VOUT": "out",
            "SW2": "sw2",
            "SW1": "sw1",
            "PG": "pg",
            "DIVH": "divh",
            "DIVL": "divl",
            "PU": "pu",
        },
        "passives": [
            "C1 in 0 10u",
            "C2 in 0 10u",
            "C3 in 0 0.1u",
            "C4 out 0 22u",
            "C5 out 0 22u",
            "C6 out 0 22u",
            "L1 sw1 sw2 2.2u",
            "R1 out divh 887k",
            "R2 divh fb 10k",
            "R3 fb divl 150k",
            "R4 divl 0 10k",
            "R5 out pu 900k",
            "R6 pu pg 100k",
        ],
        "ports": "sw1 in in in in 0 0 pg fb out sw2",
        "entry": "TPS63020_TRANS",
        "basis": "vendor",
        "filename": "TPS63020_TRANS.lib",
        "model_sha256": "fa1df36c93b5f77dd7225141d61341b50742b94f492f943defd48b4ffa695bb6",
        "voltages": ["in", "out", "fb", "pg", "sw1", "sw2"],
        "currents": ["V1", "L1"],
        "lines": [
            "V1 in 0 PWL(0 0 100u 3.7)",
            "Rload out 0 33",
            "Ix 0 out PWL(0 0 700u 0 702u 0.05 850u 0.05 852u 0)",
        ],
        "step_ns": 20,
        "stop_us": 1000,
        "rail": 3.3,
        "load": 0.1,
        "vin": 3.7,
        "notes": "DSJ. Each VOUT, L1, L2 and VIN pair is shorted in R30. The model uses one "
        "terminal per pair.",
        "options": "method=trap reltol=0.001 klu itl4=200",
        "reference_ns": [12, 8],
    },
    "compact": {
        "pid": "C2845237",
        "mpn": "TPS63802DLAR",
        "pins": "VIN GND GND FB PG VOUT SW2 GND SW1 VIN",
        "nodes": {"VIN": "in", "GND": "0", "FB": "fb", "PG": "pg", "VOUT": "out", "SW2": "sw2", "SW1": "sw1"},
        "passives": [
            "C1 in 0 10u",
            "C2 out 0 22u",
            "L1 sw1 sw2 0.47u",
            "R1 out fb 511k",
            "R2 fb 0 91k",
            "R3 in pg 100k",
        ],
        "ports": "0 in fb 0 sw1 sw2 0 pg in out",
        "entry": "TPS63802_TRANS",
        "basis": "vendor",
        "filename": "TPS63802_TRANS.lib",
        "model_sha256": "7167f36c58e5e0281d2fdbee8a9cdca42c603d8a595788792351655a9351499e",
        "voltages": ["in", "out", "fb", "pg", "sw1", "sw2"],
        "currents": ["V1", "L1"],
        "lines": [
            "V1 in 0 PWL(0 0 100u 3.7)",
            "Rload out 0 33",
            "Ix 0 out PWL(0 0 700u 0 702u 0.05 850u 0.05 852u 0)",
        ],
        "step_ns": 20,
        "stop_us": 1000,
        "rail": 3.3,
        "load": 0.1,
        "vin": 3.7,
        "notes": "DLA. MODE tied to ground.",
        "options": "method=trap reltol=0.001 klu itl4=200",
        "reference_ns": [12, 8],
    },
}


def feedforward(inspect):
    """Resolve the one optional part independently of the reviewed BOM."""
    row = inspect("C1671")
    part, value = row["part"], row["nominal"]
    require(
        part["part_id"] == value["part_id"] == "C1671"
        and part["mpn"] == "CL10C470JB8NNNC"
        and part["revision"] == "r1"
        and part["pin_pads"] == {"1": ["1"], "2": ["2"]}
        and value["basis"] == "nominal"
        and value["element"] == "C"
        and value["unit"] == "F"
        and value["symbol_pins"] == ["1", "2"]
        and math.isclose(value["value_si"], 47e-12, rel_tol=1e-12),
        "wrong C7",
    )
    return dict(part_id=part["part_id"], mpn=part["mpn"], revision=part["revision"], line="C7 out fb 47p")


def add_feedforward(request, deck):
    """Insert C7 after the original passive network in both decks."""
    marker = "\n.tran 20n 1000u"
    replacement = "\nC7 out fb 47p" + marker
    require(
        request["netlist"].count(marker) == deck.count(marker.encode()) == 1, "expected TPS63020 transient"
    )
    return (
        dict(request, netlist=request["netlist"].replace(marker, replacement)),
        deck.replace(marker.encode(), replacement.encode()),
    )


def prepare(key, data):
    """Keep the same electrical law in both engines, preserving the source digest."""
    require(sha256(data).hexdigest() == CASES[key]["model_sha256"], "wrong fifth-batch source")
    if key in ("ldo18", "ldo33"):
        # Reversing both pairs maps t to 1-t in the smooth switch law.
        # ngspice psa otherwise interprets Roff < Ron as an open path.
        original = b"Roff=1e-6 Ron=1E6 Voff=0 Von=1m"
        canonical = b"Ron=1e-6 Roff=1e6 Von=0 Voff=1m"
    elif key == "compact":
        # The sampled hold state otherwise floats at DC. Reproduce each
        # declared Q capacitor IC as a bias clamp, scoped to its own latch.
        source = b"C_C1         Q 0  1n IC={IC}"
        require(data.count(source) == 2, "unexpected hold latch")
        return data.replace(source, source + b"\n.ic V(Q)={IC}")
    elif key == "dual_switch":
        original, canonical = b"PARAMS: PARAMS:", b"PARAMS:"
    else:
        return data
    require(data.count(original) == 1, "unexpected model adapter")
    return data.replace(original, canonical)


def measure(key, columns):
    c = CASES[key]
    t, v = columns["time"], columns["out"]
    rail, stop = c["rail"], c["stop_us"] * 1e-6
    require(
        set(columns) == {"time", *c["voltages"], *c["currents"]}
        and len(t) > 1
        and t[0] == 0
        and abs(t[-1] - stop) <= 8 * math.ulp(stop)
        and all(0 < b - a <= c["step_ns"] * 1e-9 + 8 * math.ulp(stop) for a, b in zip(t, t[1:]))
        and all(len(col) == len(t) and all(map(math.isfinite, col)) for col in columns.values()),
        "invalid startup grid",
    )
    windows = {}
    for name, end in (("nominal", 0.7), ("lighter", 0.85), ("restored", 1.0)):
        lo = bisect_left(t, stop * (end - 0.05))
        hi = min(len(t) - 1, bisect_left(t, stop * end) - 1)
        require(hi > lo, "missing plateau")
        mean = sum((v[j] + v[j - 1]) * (t[j] - t[j - 1]) for j in range(lo + 1, hi + 1)) / (
            2 * (t[hi] - t[lo])
        )
        supply = columns["V1"]
        current = -sum((supply[j] + supply[j - 1]) * (t[j] - t[j - 1]) for j in range(lo + 1, hi + 1)) / (
            2 * (t[hi] - t[lo])
        )
        windows[name] = dict(mean_v=mean, ripple_v=max(v[lo : hi + 1]) - min(v[lo : hi + 1]), input_a=current)
        if "sw1" in columns:
            windows[name]["rising_edges"] = max(
                sum(columns[k][j - 1] < 1.5 <= columns[k][j] for j in range(lo + 1, hi + 1))
                for k in ("sw1", "sw2")
            )
            windows[name]["min_pg_v"] = min(columns["pg"][lo : hi + 1])
    t90 = next((x for x, val in zip(t, v) if val >= 0.9 * rail), None)
    criteria = dict(
        startup=abs(v[0]) < 0.05 * rail and t90 is not None and 0 < t90 < 0.65 * stop,
        stimulus=all(abs(vin - c["vin"] * min(x / 100e-6, 1.0)) < 0.01 for x, vin in zip(t, columns["in"])),
        regulation=all(abs(w["mean_v"] - rail) <= 0.03 * rail for w in windows.values()),
        excursion=max(v) <= 1.05 * rail and min(v[bisect_left(t, stop * 0.65) :]) >= 0.95 * rail,
        ripple=all(w["ripple_v"] <= 0.01 * rail for w in windows.values()),
    )
    if "en" in columns:
        criteria["enable"] = (
            t90 is not None
            and t90 > 120e-6
            and all(abs(x) < 0.05 * rail for x in v[: bisect_left(t, 120e-6)])
            and all(
                abs(en - 3.3 * min(1.0, max(0.0, (x - 120e-6) / 20e-6))) < 0.01
                for x, en in zip(t, columns["en"])
            )
        )
    currents = [windows[k]["input_a"] for k in ("nominal", "lighter", "restored")]
    expected = c["load"] * (rail / c["vin"] if "sw1" in columns else 1.0)
    criteria["load_response"] = (
        all(0.65 * expected <= current <= 1.4 * expected for current in currents[::2])
        and 0.25 * expected <= currents[1] <= 0.75 * expected
        and currents[1] < 0.8 * min(currents[0], currents[2])
    )
    if "sw1" in columns:
        criteria["switching"] = all(
            w["rising_edges"] >= (1 if key == "compact" else 11) for w in windows.values()
        )
        criteria["power_good"] = all(w["min_pg_v"] >= 0.8 * rail for w in windows.values())
    return dict(
        status="PASS" if all(criteria.values()) else "FAIL",
        criteria=criteria,
        peak_v=max(v),
        t90_s=t90,
        windows=windows,
    )
