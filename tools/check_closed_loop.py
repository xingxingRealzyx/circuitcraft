"""Native switching bench with an explicit generic controller, no TI model.

The default uses the public example. --library and --sdk also verify its
passive network, probe mapping and stimulus against a reviewed local BOM.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess
import tempfile

import check_tps62162_startup as ref

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/power/closed-loop.cir"


def verify_network(deck, original):
    """Account for the extra zero-volt inductor current sense branch."""
    fixed = deck.decode("ascii").splitlines()
    actual = original.decode("ascii").splitlines()
    required = ["V1 in 0 PWL(0 0 100u 5)", "Rload out 0 11",
                "Irelease 0 out PWL(0 0 500u 0 502u 150m 620u 150m 622u 0)"]
    for name, (a, b, _, literal) in ref.PASSIVES.items():
        required.append(f"{name} {a} {b} {literal}")
    for line in required:
        ref.check(actual.count(line) == 1, "wrong reference network")
        if line == "L1 sw out 2.2u":
            ref.check(fixed.count("Vsense tap out 0") == 1, "missing current sense")
            line = "L1 sw tap 2.2u"
        ref.check(fixed.count(line) == 1, "bench passive or stimulus mismatch")


def analyze(run, deck):
    ref.check(run["input_sha256"] == hashlib.sha256(deck).hexdigest(), "wrong bench digest")
    result, = run["analyses"]
    time = result["time_s"]
    v = result["voltages_v"]
    current = result["currents_a"]["L1"]
    signals = [time, v["in"], v["out"], v["sw"], v["pg"], current]
    ref.check(result["kind"] == "tran" and all(len(a) == len(time) for a in signals),
              "incomplete transient")
    data = ref.analyze(zip(*signals), max_step=20.001e-9, pg_modeled=False)
    data.update(format="circuitcraft.control-bench/1", input_sha256=run["input_sha256"],
                matrix=run["matrix"], version=run["version"], controller="generic_pi_pwm",
                vendor_model=False, pg_modeled=False)
    return data


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bin", type=Path, required=True)
    ap.add_argument("--library", type=Path)
    ap.add_argument("--sdk", type=Path)
    args = ap.parse_args()
    if bool(args.library) != bool(args.sdk):
        ap.error("--library and --sdk must be supplied together")
    deck = EXAMPLE.read_bytes()
    binding = None
    if args.library:
        root = args.library.resolve(strict=True)
        sdk = args.sdk.resolve(strict=True)
        manifest, template = ref.application(root)
        with tempfile.TemporaryDirectory() as tmp:
            original = ref.make_deck(root, sdk, Path(tmp).resolve())
        verify_network(deck, original)
        binding = dict(scope="nominal_passives_and_excitation_only",
                       library_sha256=manifest["sha256"], application=template["id"],
                       revision=template["revision"])
    proc = subprocess.run([args.bin.resolve(strict=True), "solve", "-"],
                          input=deck, capture_output=True, timeout=900)
    ref.check(proc.returncode == 0, proc.stderr[:1024])
    result = analyze(json.loads(proc.stdout), deck)
    result["library_binding"] = binding
    if binding:
        ref.check(ref.application(root) == (manifest, template), "application changed")
    print(json.dumps(result, allow_nan=False, indent=2))
    if result["status"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
