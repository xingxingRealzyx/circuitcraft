"""Run or remeasure full TI power circuits alongside the isolated template audit.

Local, trusted inputs only. No model text or expanded deck is written to the
report. Candidate coverage does not change the approved model inventory.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess
import tempfile

import check_library_passives as library
import check_power_templates as batch
import check_tps62162_native as native
import check_tps62162_startup as ref
import compare_tps62162 as prior
from check_library_passives import require
from power_cases import CASES, MissingModel, bind, fixtures
import power_metrics as metrics


def dump(path, data):
    with path.open("x", encoding="utf-8") as stream:
        path.chmod(0o600)
        json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")


def measure(case, result, preflight):
    require(result["format"] == "circuitcraft.trace/1" and result["check"] == preflight,
            "native trace does not match solver preflight")
    vs, amps = case.probes
    v, i = result["voltages_v"], result["currents_a"]
    require(set(v) == set(vs) and set(i) == set(amps), "wrong trace probes")
    signals = [result["time_s"], *(v[name] for name in vs), i[amps[0]]]
    require(all(len(column) == case.count for column in signals), "incomplete native trace")
    stats = native.diagnostics(preflight, result["diagnostics"], case.step_ns * 1e-9)
    summary = metrics.analyze(case, zip(*signals), uniform=True)
    keys = ("trials", "accepted", "newton_retries", "error_rejections", "event_splits",
            "first_order_steps", "smallest_step_s", "largest_step_s", "max_scaled_error", "symbolic_reuses")
    return dict(summary, preflight=preflight, diagnostics={k: stats[k] for k in keys})


def preflight(case, request, binary):
    raw = json.dumps(request, separators=(",", ":"), allow_nan=False).encode()
    checked = native.invoke(binary, "check-trace", raw, 45)
    count = checked["matrix"]["unknowns"]
    require(type(count) is int and 0 < count <= 8192, "invalid matrix size")
    native.verify_check(checked, raw, case.count, count)
    return raw, checked


def compare_runs(case, results, grids):
    pairs = (("native", "reference"), ("fine", "reference"), ("fine", "native"))
    comparisons = {a + "_vs_" + b: metrics.compare(case, results[a], results[b],
                                                   grids[b].difference(grids[a].values))
                   for a, b in pairs}
    passed = all(c["status"] == "PASS" for c in comparisons.values())
    return dict(status="PASS" if passed else "FAIL", comparisons=comparisons, **results)


def read_evidence(folder, key, identity):
    path = folder / key
    receipt, _ = library.read(path, "identity.json", 1)
    require(receipt["identity"] == identity, "evidence setup or binary changed")
    hashes, engine = receipt["artifacts"], receipt["ngspice_sha256"]
    require(set(hashes) == {"native.json", "fine.json", "reference.raw"}
            and all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v)
                    for v in [engine, *hashes.values()]), "invalid evidence receipt")
    return path, hashes, engine


def verify_artifact(path, hashes):
    require(path.is_file() and not path.is_symlink()
            and ref.digest(path) == hashes[path.name], "waveform digest mismatch")


def solve_case(args, key, app, pin, app_hash, binaries):
    case = CASES[key]
    identity, ports, vendor = bind(args.library, args.sdk, pin, app, case, args.vendor_dir)
    deck, request = fixtures(case, ports, vendor)
    identity.update(pin=pin, applications_sha256=app_hash, reference_deck_sha256=prior.sha(deck),
                    circuitcraft_sha256=binaries["bin"], reference="ngspice-47")
    runs = {"native": preflight(case, request, args.bin),
            "fine": preflight(case, dict(request, max_internal_step_s=case.step_ns / 2e9), args.bin)}
    if args.check_only:
        return dict(identity=identity, status="PREFLIGHT_ONLY", preflight=runs["native"][1])
    if args.replay:
        folder, hashes, engine = read_evidence(args.replay, key, identity)
    else:
        folder = args.out / key
        folder.mkdir(mode=0o700)
        hashes = {}
        engine = binaries["ngspice"]

    def solve(name):
        raw, checked = runs[name]
        path = folder / (name + ".json")
        if args.replay:
            verify_artifact(path, hashes)
            result, _ = library.read(folder, path.name, 64)
        else:
            result = native.invoke(args.bin, "trace", raw, args.timeout)
            dump(path, result)
        return measure(case, result, checked), result["voltages_v"]["out"]

    grids = {k: metrics.OutputGrid(case) for k in ("native", "fine", "reference")}

    def reference():
        path = folder / "reference.raw"
        if args.replay:
            verify_artifact(path, hashes)
        else:
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                work = Path(tmp).resolve()
                (work / "vendor.lib").write_bytes(vendor)
                ref.run_solver(args.ngspice, work, deck).rename(path)
                path.chmod(0o600)
        with path.open("rb") as stream:
            rows = metrics.reference_rows(stream, case)
            return metrics.analyze(case, grids["reference"].capture(rows))

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = {name: pool.submit(solve, name) for name in runs}
        external = pool.submit(reference)
        results = {"reference": external.result()}
        for name, task in futures.items():
            results[name], grids[name].values = task.result()
    if not args.replay:
        hashes = {file: ref.digest(folder / file) for file in ("native.json", "fine.json", "reference.raw")}
        dump(folder / "identity.json", dict(identity=identity, artifacts=hashes,
                                             ngspice_sha256=binaries["ngspice"]))
    return dict(identity=identity, artifacts=hashes, ngspice_sha256=engine,
                **compare_runs(case, results, grids))


def archived(args):
    """Reintegrate prior PCBCraft nominal, refined and engineering waveforms."""
    folder = args.tps62162_evidence
    bundle = argparse.Namespace(library=args.library, sdk=args.sdk, ti_model=args.tps62162_model,
                                solved=folder / "nominal/solved.json", fine=folder / "fine/solved.json",
                                engineering=folder / "engineering/solved.json", external=folder / "ngspice.json",
                                native=None, preflight=None, trace=None, fine_request=None)
    report = prior.audit(bundle)
    require(report["external_and_step_checks_complete"], "incomplete prior comparison")
    return dict(status=report["status"], identity=report["identity"], comparisons=report["comparisons"],
                inputs_sha256=report["inputs_sha256"], source="archived_schematic_waveforms")


def summarize(coverage, cases):
    templates = {row["id"]: row for row in coverage["items"]}
    verified = {}
    for key, report in cases.items():
        if report["status"] != "PASS":
            continue
        record = report["identity"]
        uid = record["application"]
        require(uid in templates and record["revision"] == templates[uid]["revision"]
                and uid not in verified, "mismatched or duplicate power application")
        if report.get("source") == "archived_schematic_waveforms":
            require(record["library_sha256"] == coverage["pin"]["library_sha256"]
                    and record["library_revision"] == coverage["pin"]["library_revision"]
                    and uid == ref.APP_ID, "wrong archived application")
        else:
            require(record["main_part_id"] == templates[uid]["main_part_id"]
                    and record["pin"] == coverage["pin"]
                    and record["applications_sha256"] == coverage["applications_sha256"],
                    "wrong candidate application")
        verified[uid] = key
    return dict(power_templates=len(templates), full_circuit_verified=len(verified),
                full_circuit_pending=len(templates) - len(verified),
                verified_applications=verified, outcomes=dict(Counter(r["status"] for r in cases.values())))


def audit(args):
    binaries = {"bin": ref.digest(args.bin), "sdk": ref.digest(args.sdk)}
    if args.ngspice:
        binaries["ngspice"] = ref.digest(args.ngspice)
    coverage = batch.audit(args.library, args.sdk, args.bin)
    index, app_hash = library.read(args.library, "release/applications.json")
    require(app_hash == coverage["applications_sha256"], "application catalog changed")
    dump(args.out / "branches.json", coverage)
    apps = {a["id"]: a for a in index["items"]}
    cases = {}
    for key in args.case or CASES:
        try:
            row, = [r for r in coverage["items"] if r["main_mpn"] == CASES[key].mpn]
            cases[key] = solve_case(args, key, apps[row["id"]], coverage["pin"], app_hash, binaries)
        except MissingModel:
            cases[key] = dict(status="MISSING_MODEL", filename=CASES[key].chip + "_TRANS.lib")
        except subprocess.TimeoutExpired:
            cases[key] = dict(status="TIMEOUT")
        except RuntimeError:
            cases[key] = dict(status="ERROR", diagnostic="SDK or solver rejected the case")
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
            # Never put parser excerpts, commands or user paths in the batch result.
            message = str(error) if type(error) is ValueError else type(error).__name__
            cases[key] = dict(status="ERROR", diagnostic=message[:180])
    if args.tps62162_evidence:
        cases["tps62162"] = archived(args)
    require(library.read(args.library, "release/applications.json")[1] == app_hash
            and prior.digest_json(library.run([args.sdk, "check", args.library]))["pin"] == coverage["pin"]
            and all(ref.digest(getattr(args, name)) == digest for name, digest in binaries.items()),
            "inputs changed during verification")
    for key, result in cases.items():
        if key in CASES and "identity" in result:
            identity = result["identity"]
            current, _, _ = bind(args.library, args.sdk, coverage["pin"], apps[identity["application"]],
                                 CASES[key], args.vendor_dir)
            require(all(identity[k] == value for k, value in current.items()), "binding changed during verification")
    summary = summarize(coverage, cases)
    expected = "PREFLIGHT_ONLY" if args.check_only else "PASS"
    status = expected if all(c["status"] == expected for c in cases.values()) else "FAIL"
    return dict(format="circuitcraft.power-vendors/1", status=status, pin=coverage["pin"],
                applications_sha256=app_hash, binaries=binaries, limits=metrics.LIMITS, summary=summary,
                isolated_templates_verified=coverage["isolated_templates_verified"],
                source="remeasured" if args.replay else "local", cases=cases)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("library", "sdk", "bin", "vendor-dir", "out"):
        parser.add_argument("--" + flag, required=True, type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--ngspice", type=Path)
    mode.add_argument("--check-only", action="store_true")
    mode.add_argument("--replay", type=Path, help="trusted previous run folder")
    parser.add_argument("--case", action="append", choices=tuple(CASES))
    parser.add_argument("--jobs", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--timeout", type=int, default=7200, help="per native simulation, seconds")
    parser.add_argument("--tps62162-evidence", type=Path)
    parser.add_argument("--tps62162-model", type=Path)
    args = parser.parse_args()
    if bool(args.tps62162_evidence) != bool(args.tps62162_model) or (args.check_only and args.tps62162_model):
        parser.error("supply both TPS62162 evidence and model for full verification only")
    if args.timeout <= 0 or (args.case and len(set(args.case)) != len(args.case)):
        parser.error("positive timeout and distinct cases required")
    try:
        require(not args.out.is_symlink(), "output directory must not be a symlink")
        for key, value in vars(args).items():
            if isinstance(value, Path):
                setattr(args, key, value.resolve(strict=key != "out"))
        require(not args.out.exists() and not args.out.is_relative_to(args.library)
                and not args.out.is_relative_to(Path(__file__).resolve().parents[1])
                and not any((p / ".git").exists() for p in args.out.parents),
                "use a new private results directory outside repositories")
        args.out.mkdir(mode=0o700)
        result = audit(args)
        dump(args.out / "report.json", result)
    except (ValueError, KeyError, OSError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        parser.error(str(error))
    counts = {k: v for k, v in result["summary"].items() if k != "verified_applications"}
    print(json.dumps(dict(status=result["status"], **counts)))
    if result["status"] == "FAIL":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
