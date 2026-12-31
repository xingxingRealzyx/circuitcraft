"""Run or remeasure full TI power circuits alongside the isolated template audit.

Local, trusted inputs only. No model text or expanded deck is written to the
report. Candidate coverage does not change the approved model inventory.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
import json
from pathlib import Path
import re
import shutil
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


def study(key):
    return key in CASES and CASES[key].feedforward


def run_index(root, binaries, *, reuse):
    """Read only the declared coverage and provenance, never old measurements."""
    names = [name for name in ("report.json", "report-initial.json")
             if (root / name).exists() or (root / name).is_symlink()]
    if not names and not reuse:
        # Standalone --replay also accepts the original receipt-only layout.
        return None
    require(len(names) == 1, "expected one original run report")
    report, _ = library.read(root, names[0])
    require(isinstance(report, dict) and report.get("format") == "circuitcraft.power-vendors/1"
            and isinstance(report.get("cases"), dict) and isinstance(report.get("binaries"), dict),
            "invalid run report")
    engines = report["binaries"]
    require(engines.get("bin") == binaries["bin"]
            and (not reuse or engines.get("ngspice") == binaries["ngspice"]),
            "run report solver mismatch")
    summary = report["summary"]
    outcomes = Counter(c["status"] for c in report["cases"].values())
    passed = {k for k, c in report["cases"].items() if c["status"] == "PASS" and not study(k)}
    require(outcomes == summary["outcomes"] and len(passed) == summary["full_circuit_verified"]
            and isinstance(summary["verified_applications"], dict)
            and set(summary["verified_applications"].values()) == passed,
            "inconsistent run coverage")
    entries = {k: v for k, v in report["cases"].items() if k != "tps62162"}
    require(entries and set(entries) <= CASES.keys(), "unknown or empty run coverage")
    present = {k for k in CASES if (root / k).exists() or (root / k).is_symlink()}
    require(present <= entries.keys(), "undeclared case in evidence directory")
    return entries, engines.get("ngspice")


def plan(args, binaries):
    """An absent case may be solved. Never substitute a solve for a broken record."""
    keys = args.case or tuple(CASES)
    evidence = {}
    for root in ([args.replay] if args.replay else args.reuse):
        index = run_index(root, binaries, reuse=not args.replay)
        if index is None:
            continue
        entries, engine = index
        if args.replay and not args.case:
            # Keep canonical case order even for the first three-case batch.
            keys = [k for k in CASES if k in entries]
        selected = [k for k in keys if k in entries]
        require(selected and (not args.replay or len(selected) == len(keys)),
                "requested cases missing from run report")
        for key in selected:
            require(key not in evidence, f"{key}: ambiguous evidence sources")
            evidence[key] = (root, entries[key], engine)
    return keys, evidence


def dump(path, data):
    with path.open("x", encoding="utf-8") as stream:
        path.chmod(0o600)
        json.dump(data, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")


def write_coverage(path, coverage, cases, verified, *, replay):
    """Keep the published inventory, passive results and trial coverage separate."""
    def cell(value):
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value

    selected = {CASES[key].mpn: key for key in cases if key in CASES and not study(key)}
    preparation = any(CASES[k].batch == "ti-p1c" for k in cases if k in CASES)
    rows = []
    for item in coverage["items"]:
        uid = item["id"]
        key = "tps62162" if uid == ref.APP_ID and "tps62162" in cases else selected.get(item["main_mpn"])
        result = cases.get(key, {})
        status = result.get("status", "NOT_SELECTED")
        if status == "PASS":
            require(verified.get(uid) == key, "case not verified for this template")
        source = result.get("source", "")
        if status in ("PASS", "FAIL") and not source:
            source = "remeasured" if replay else "simulated"
        rows.append([uid, item["revision"], item["main_part_id"], item["main_mpn"], item["category"],
                     "PASS" if item["banks"] or item["divider"] else "SKIPPED", len(item["banks"]),
                     int(item["divider"] is not None), " ".join(item["selection_required"]),
                     " ".join(item["jumper_refs"]), item["main_model_status"], key, status, source])
        if preparation:
            identity = result.get("identity", {})
            rows[-1].extend([" ".join(identity.get("compatibility_edits", [])),
                             identity.get("effective_vendor_sha256", identity.get("vendor_sha256", ""))])
            rows[-1].append(cases.get("feedforward", {}).get("status", "")
                            if item["main_mpn"] == CASES["filtered"].mpn else "")
    with path.open("x", newline="", encoding="utf-8-sig") as stream:
        path.chmod(0o600)
        writer = csv.writer(stream)
        writer.writerow(["application", "revision", "part_id", "mpn", "category", "isolated_passives",
                         "capacitor_banks", "dividers", "selection_required", "jumpers", "released_main_model",
                         "case", "full_circuit", "source"]
                        + (["compatibility_edits", "effective_vendor_sha256", "feedforward_study"] if preparation else []))
        writer.writerows([cell(x) for x in row] for row in rows)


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
    require(type(count) is int and 0 < count <= 32768, "invalid matrix size")
    native.verify_check(checked, raw, case.count, count)
    return raw, checked


def compare_runs(case, results, grids):
    pairs = (("native", "reference"), ("fine", "reference"), ("fine", "native"))
    if "reference_fine" in case.references:
        pairs += (("native", "reference_fine"), ("fine", "reference_fine"), ("reference_fine", "reference"))
    comparisons = {a + "_vs_" + b: metrics.compare(case, results[a], results[b],
                                                   grids[b].difference(grids[a].values))
                   for a, b in pairs}
    passed = all(c["status"] == "PASS" for c in comparisons.values())
    return dict(status="PASS" if passed else "FAIL", comparisons=comparisons, **results)


def read_evidence(folder, key, identity):
    path = folder / key
    receipt, _ = library.read(path, "identity.json", 1)
    require(isinstance(receipt, dict) and set(receipt) == {"identity", "artifacts", "ngspice_sha256"}
            and receipt["identity"] == identity, "evidence setup or binary changed")
    hashes, engine = receipt["artifacts"], receipt["ngspice_sha256"]
    expected = {"native.json", "fine.json", *(name + ".raw" for name in CASES[key].references)}
    require(isinstance(hashes, dict) and set(hashes) == expected
            and all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v)
                    for v in [engine, *hashes.values()]), "invalid evidence receipt")
    return path, hashes, engine


def verify_artifact(path, hashes):
    require(path.is_file() and path.resolve() == path
            and ref.digest(path) == hashes[path.name], "waveform digest mismatch")


def copy_evidence(folder, dest, identity, hashes, engine):
    """Publish only independently copied, rechecked waveforms, never the source directory."""
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / dest.name
        stage.mkdir(mode=0o700)
        for name in hashes:
            target = stage / name
            shutil.copyfile(folder / name, target, follow_symlinks=False)
            verify_artifact(target, hashes)
            target.chmod(0o600)
        dump(stage / "identity.json", dict(identity=identity, artifacts=hashes, ngspice_sha256=engine))
        stage.rename(dest)


def solve_case(args, key, app, pin, app_hash, binaries, evidence=None):
    case = CASES[key]
    identity, ports, vendor = bind(args.library, args.sdk, pin, app, case, args.vendor_dir)
    deck, request = fixtures(case, ports, vendor)
    decks = {"reference": deck}
    identity.update(pin=pin, applications_sha256=app_hash, reference_deck_sha256=prior.sha(deck),
                    circuitcraft_sha256=binaries["bin"], reference="ngspice-47")
    if case.topology == "boost":
        identity.update(reference_max_order=1)
    if case.reference_method != "gear":
        identity.update(reference_method=case.reference_method)
    if case.chip == "TPS63000":
        identity.update(reference_clamp_input_domain=1e-12)
    if "reference_fine" in case.references:
        decks["reference_fine"], same = fixtures(case, ports, vendor, reference="reference_fine")
        require(same == request, "reference refinement changed native stimulus")
        identity.update(reference_solver="klu", reference_max_step_ns=case.references,
                        reference_fine_deck_sha256=prior.sha(decks["reference_fine"]))
    runs = {"native": preflight(case, request, args.bin),
            "fine": preflight(case, dict(request, max_internal_step_s=case.step_ns / 2e9), args.bin)}
    if args.check_only:
        return dict(identity=identity, status="PREFLIGHT_ONLY", preflight=runs["native"][1])
    source = evidence[0] if evidence else args.replay
    if source:
        folder, hashes, engine = read_evidence(source, key, identity)
        if evidence:
            _, record, reported_engine = evidence
            require(isinstance(record, dict) and record.get("identity") == identity
                    and record.get("artifacts") == hashes
                    and record.get("ngspice_sha256", reported_engine) == engine
                    and reported_engine == engine, "report and evidence receipt disagree")
    else:
        folder = args.out / key
        folder.mkdir(mode=0o700)
        hashes = {}
        engine = binaries["ngspice"]

    def solve(name):
        raw, checked = runs[name]
        path = folder / (name + ".json")
        if source:
            result, digest = library.read(folder, path.name, 64)
            require(digest == hashes[path.name], "waveform digest mismatch")
        else:
            result = native.invoke(args.bin, "trace", raw, args.timeout)
            dump(path, result)
        return measure(case, result, checked), result["voltages_v"]["out"]

    grids = {k: metrics.OutputGrid(case) for k in (*runs, *decks)}

    def reference(name):
        path = folder / (name + ".raw")
        if source:
            verify_artifact(path, hashes)
        else:
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                work = Path(tmp).resolve()
                (work / "vendor.lib").write_bytes(vendor)
                ref.run_solver(args.ngspice, work, decks[name]).rename(path)
                path.chmod(0o600)
        with path.open("rb") as stream:
            rows = metrics.reference_rows(stream, case)
            return metrics.analyze(case, grids[name].capture(rows), reference_step_ns=case.references[name])

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = {name: pool.submit(solve, name) for name in runs}
        external = {name: pool.submit(reference, name) for name in decks}
        results = {name: job.result() for name, job in external.items()}
        for name, task in futures.items():
            results[name], grids[name].values = task.result()
    comparison = compare_runs(case, results, grids)
    if not source:
        files = ("native.json", "fine.json", *(name + ".raw" for name in decks))
        hashes = {file: ref.digest(folder / file) for file in files}
        dump(folder / "identity.json", dict(identity=identity, artifacts=hashes,
                                           ngspice_sha256=engine))
    elif not args.replay:
        copy_evidence(folder, args.out / key, identity, hashes, engine)
        comparison["source"] = "reused_waveforms"
    return dict(identity=identity, artifacts=hashes, ngspice_sha256=engine, **comparison)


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
        if report["status"] != "PASS" or study(key):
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
    summary = dict(power_templates=len(templates), full_circuit_verified=len(verified),
                   full_circuit_pending=len(templates) - len(verified),
                   verified_applications=verified, outcomes=dict(Counter(r["status"] for r in cases.values())))
    studies = {k: v["status"] for k, v in cases.items() if study(k)}
    if studies:
        summary["engineering_studies"] = studies
    return summary


def audit(args):
    binaries = {"bin": ref.digest(args.bin), "sdk": ref.digest(args.sdk)}
    if args.ngspice:
        binaries["ngspice"] = ref.digest(args.ngspice)
    keys, evidence = plan(args, binaries)
    coverage = batch.audit(args.library, args.sdk, args.bin)
    index, app_hash = library.read(args.library, "release/applications.json")
    require(app_hash == coverage["applications_sha256"], "application catalog changed")
    dump(args.out / "branches.json", coverage)
    apps = {a["id"]: a for a in index["items"]}
    cases = {}
    for key in keys:
        try:
            row, = [r for r in coverage["items"] if r["main_mpn"] == CASES[key].mpn]
            cases[key] = solve_case(args, key, apps[row["id"]], coverage["pin"], app_hash,
                                    binaries, evidence.get(key))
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
            and prior.digest_json(library.run([args.sdk, "check", args.library]))["pin"] == coverage["pin"],
            "library changed during verification")
    for name, digest in binaries.items():
        require(ref.digest(getattr(args, name)) == digest, f"{name} binary changed during verification")
    for key, result in cases.items():
        if key in CASES and "identity" in result:
            identity = result["identity"]
            current, _, _ = bind(args.library, args.sdk, coverage["pin"], apps[identity["application"]],
                                 CASES[key], args.vendor_dir)
            require(all(identity[k] == value for k, value in current.items()), "binding changed during verification")
    summary = summarize(coverage, cases)
    write_coverage(args.out / "templates.csv", coverage, cases, summary["verified_applications"],
                   replay=bool(args.replay))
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
    parser.add_argument("--reuse", type=Path, action="append", default=[],
                        help="with --ngspice, remeasure a previous run and solve missing cases (repeatable)")
    parser.add_argument("--case", action="append", choices=tuple(CASES))
    parser.add_argument("--jobs", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--timeout", type=int, default=7200, help="per native simulation, seconds")
    parser.add_argument("--tps62162-evidence", type=Path)
    parser.add_argument("--tps62162-model", type=Path)
    args = parser.parse_args()
    if args.reuse and not args.ngspice:
        parser.error("--reuse requires --ngspice")
    if bool(args.tps62162_evidence) != bool(args.tps62162_model) or (args.check_only and args.tps62162_model):
        parser.error("supply both TPS62162 evidence and model for full verification only")
    if args.timeout <= 0 or (args.case and len(set(args.case)) != len(args.case)):
        parser.error("positive timeout and distinct cases required")
    try:
        require(not args.out.is_symlink(), "output directory must not be a symlink")
        roots = [args.replay] if args.replay else args.reuse
        require(all(p.is_dir() and not p.is_symlink() for p in roots), "invalid evidence directory")
        args.reuse = [p.resolve(strict=True) for p in args.reuse]
        for key, value in vars(args).items():
            if isinstance(value, Path):
                setattr(args, key, value.resolve(strict=key != "out"))
        require(not args.out.exists() and not args.out.is_relative_to(args.library)
                and not any(args.out.is_relative_to(p.resolve()) for p in roots)
                and not args.out.is_relative_to(Path(__file__).resolve().parents[1])
                and not any((p / ".git").exists() for p in args.out.parents),
                "use a new private results directory outside repositories")
        args.out.mkdir(mode=0o700)
        result = audit(args)
        dump(args.out / "report.json", result)
    except (ValueError, KeyError, OSError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        parser.error(str(error) if type(error) is ValueError else type(error).__name__)
    counts = {k: v for k, v in result["summary"].items() if k != "verified_applications"}
    print(json.dumps(dict(status=result["status"], **counts)))
    if result["status"] == "FAIL":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
