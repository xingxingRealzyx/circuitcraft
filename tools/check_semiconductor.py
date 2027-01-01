#!/usr/bin/env python3
"""Compare fixed semiconductor fixtures to independent local ngspice runs."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import tempfile

from compare_ngspice import ROOT, compare, execute, reference


# The external engine may execute control statements. Only stage the exact,
# reviewed fixture bytes. Never pass a user-provided deck to ngspice.
FIXTURES = {
    "bjt-early": "90c7be05c63b17841d3640ffb3a43100250aa2a3658311039c0e35388b019f4b",
    "bjt-early-reverse": "338d2c69896199783cda42ea7227b2e9236fbd2cab6526f829e85e931738c74d",
    "bjt-reverse": "fa7ffba2277d42735e5b27e91970c41cc57991fc9b0991cc44bcc317acc485be",
    "bjt-injection": "04fb9a919b313b18896da89f1523071fc91c31e04bc7c75b4e7bb6e6da2c831c",
    "mos-recovery": "dabdd6b4a08ab2e0e5eebfeef8e087a36bdee14b80c1d183c1bb8ee6300e3e78",
    "mos-weak": "6e734e4c852dfef179a7dd12c5cf6f9e4de3ca167173e7026e5838a8072e917d",
}


def oracle(name, deck):
    """Build an equivalent fixture without assuming MOS1 has TT or NFACTOR."""
    if name == "mos-weak":
        # DC transfer only. The gate is driven by a voltage source and
        # all dynamic branches are open circuits. Evaluate signed current
        # through the drain's ideal supply in both circuits.
        # Represent the behavioral current in microampere units before
        # converting it back, so picoampere points stay above the solver's
        # default absolute tolerance for behavioral source updates.
        return """Continuous pinch-off potential, independent behavioral evaluation
VD d 0 .8
VG g 0 .45
.param ut=0.025864925786328753
Gread d 0 sense 0 1u
Bprobe sense 0 V={1meg*2*1.5*500u*ut*ut*(ln(1+exp((v(g)-.6)/(3*ut)))^2-ln(1+exp(((v(g)-.6)/1.5-v(d))/(2*ut)))^2)}
.op
.dc VG 0 1.2 .005
.end
"""
    if name == "mos-recovery":
        # B=S=G and VTO above the maximum reverse |Vds| keep the
        # channel off. Compare against a discrete drain-body junction.
        deck = (
            deck.replace("M1 out 0 0 0 nf", "D1 0 out body")
            .replace(".model nf NMOS(VTO=2 KP=100u", ".model body D(")
            .replace("CBD=", "CJO=")
            .replace("PB=", "VJ=")
            .replace("MJ=", "M=")
        )
    return re.sub(r"(?m)^\.tran [^\n]+", lambda m: m[0] + " 0 2p", deck)


def check(args, name, digest):
    path = ROOT / "examples" / "semiconductors" / (name + ".cir")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError(f"{name}: unrecognized fixture digest")
    weak = name == "mos-weak"
    node, sense, current = (
        ("d", "VD", "VD") if weak else ("out", "VSENSE", "Q1" if name.startswith("bjt-") else "M1")
    )
    kinds = ["op", "dc"] if weak else ["op", "dc", "ac", "tran"]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        native = json.loads(execute([args.bin, "solve", "--matrix", args.matrix, path], work))
        backend = "dense" if args.matrix == "auto" else args.matrix
        if (
            native["format"] != "circuitcraft.result/1"
            or native["input_sha256"] != digest
            or native["matrix"]["backend"] != backend
        ):
            raise ValueError(f"{name}: result metadata mismatch")
        target = work / "fixture.cir"
        target.write_text(oracle(name, raw.decode()), encoding="utf-8")
        reference(args.ngspice, target, node, kinds, work, sense)
        checks = []
        for kind in kinds:
            (analysis,) = (a for a in native["analyses"] if a["kind"] == kind)
            rows = [(current, "currents_a", "-current", 1e-16 if weak else 2e-7)]
            if not weak:
                rows.append((node, "voltages_v", "", 5e-6))
            for probe, column, suffix, limit in rows:
                count, error = compare(analysis, probe, work / f"{kind}{suffix}.txt", column)
                checks.append(
                    dict(
                        kind=kind,
                        signal=probe,
                        unit="V" if not suffix else "A",
                        samples=count,
                        max_abs_error=error,
                        limit=limit,
                        passed=error <= limit,
                    )
                )
        return dict(
            input_sha256=digest, reference_sha256=sha256(target.read_bytes()).hexdigest(), checks=checks
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", choices=("auto", "dense", "sparse"), default="auto")
    parser.add_argument("--bin", type=Path, default=ROOT / "target/release/circuitcraft")
    parser.add_argument("--ngspice", default="ngspice")
    args = parser.parse_args()
    args.bin = args.bin.resolve()
    ng = shutil.which(args.ngspice)
    if not ng:
        parser.error("provide a local ngspice executable")
    args.ngspice = Path(ng).resolve()
    version = re.search(r"ngspice-[0-9.]+", execute([args.ngspice, "-n", "--version"], ROOT))
    if not version:
        parser.error("could not identify ngspice")
    cases = {name: check(args, name, digest) for name, digest in FIXTURES.items()}
    passed = all(c["passed"] for row in cases.values() for c in row["checks"])
    print(
        json.dumps(
            dict(
                format="circuitcraft.semiconductors/1",
                matrix=args.matrix,
                native_sha256=sha256(args.bin.read_bytes()).hexdigest(),
                reference=version.group(),
                reference_max_step_s=2e-12,
                cases=cases,
                passed=passed,
            ),
            indent=2,
            allow_nan=False,
        )
    )
    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
