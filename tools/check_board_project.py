"""Replay the locally pinned Rev A prototype checks in an isolated directory."""
import argparse
from collections import Counter
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from check_development_board import check, index
from check_library_passives import read, require, unique
from power_run import PIN, save


def configuration(path):
    """Read digests and a relative input directory. Never source the local document."""
    text = path.read_text(encoding="utf-8")

    def field(label, pattern):
        items = re.findall(re.escape(label)+r"[^\n`]*`("+pattern+r")`", text)
        require(len(items) == 1, "missing or ambiguous local pin "+label)
        return items[0]

    root = field("定版目录为", r"\.\./[a-zA-Z0-9_-]+/RevA-Design")
    return (path.parent/root).resolve(), dict(
        commit=field("定版提交为", "[a-f0-9]{40}"),
        checksums=field("清单 SHA256SUMS", "[a-f0-9]{64}"),
        plan=field("的 plan_sha256", "[a-f0-9]{64}"),
        library=field("自有库 R30 为", "[a-f0-9]{40}"),
        solver=field("归档 EMCraft 可执行文件", "[a-f0-9]{64}"))


def digest(path):
    h = sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024*1024), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_archive(root, dest, expected):
    """Only the pinned files enter the workspace. Reject links and path aliases."""
    manifest = root/"SHA256SUMS"
    require(manifest.is_file() and manifest.resolve() == manifest and manifest.stat().st_size < 1024**2,
            "missing archive manifest")
    raw = manifest.read_bytes()
    require(sha256(raw).hexdigest() == expected, "different archive manifest")
    files = {}
    for line in raw.decode("utf-8").splitlines():
        match = re.fullmatch(r"([a-f0-9]{64})  (.+)", line)
        require(match, "malformed manifest")
        checksum, name = match.groups()
        path = root/name
        require(not Path(name).is_absolute() and str(Path(name)) == name and ".." not in Path(name).parts
                and name not in files and name != manifest.name and path.resolve() == path
                and path.is_file(), "invalid manifest path")
        files[name] = checksum
    require(files, "empty manifest")
    dest.mkdir()
    for name, checksum in files.items():
        target = dest/name
        target.parent.mkdir(parents=True, exist_ok=True)
        with (root/name).open("rb") as src, target.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        require(digest(target) == checksum, "archive checksum failed")
    return files


def verify_archive(copy, pins):
    plan, _ = read(copy, "verification/plan.json")
    params, _ = read(copy, "verification/verify.json")
    original, _ = read(copy, "verification/review.json")
    evidence, _ = read(copy, "verification/antenna.json")
    require(plan["plan_sha256"] == pins["plan"] == params["expected_plan_sha256"] == original["plan_sha256"]
            and params["path"] == "P4-C6-Uno" and params["antenna_dir"] == "verification/emcraft"
            and params["expected_antenna_sha256"] == original["inputs"]["antenna_evidence_sha256"]
            == evidence["evidence_sha256"] == original["antenna"]["evidence_sha256"]
            and evidence["solver_sha256"] == pins["solver"] == original["antenna"]["solver_sha256"],
            "unmatched frozen plan or antenna evidence")
    return params, original


def audit(data, inventory, commit):
    require(data["format"] == "pcbcraft.part-origins/1" and data["commit"] == commit
            and data["library_revision"] == PIN["library_revision"] and data["library_error"] is None,
            "R30 cache unavailable or mismatched")
    lock = {ref: dict(value=row["value"], model_key=row["model_key"]) for ref, row in inventory.items()}
    items = index(data["items"], "reference")
    require(data["part_lock"] == lock and set(items) == set(lock) and
            data["total"] == data["counts"]["baseline"] == len(lock)
            and not any(data["counts"][k] for k in ("changed", "unbound", "unknown")), "part lock mismatch")
    for ref, item in items.items():
        source = item["origin"]
        require(source["part_id"] == inventory[ref]["part_id"] and source["baseline"] is True
                and source["library_sha256"] == PIN["library_sha256"]
                and source["actual_sha256"] == source["expected_model_key"] == item["model_key"]
                == lock[ref]["model_key"] and item["value"] == lock[ref]["value"], "part origin mismatch")
    return dict(counts=data["counts"], land_review=dict(Counter(i["land_review"]["status"] for i in items.values())))


def verification_passed(report):
    """A warning can pass the frozen prototype policy. A blocker cannot."""
    require(report.get("format") == "pcbcraft.project-verification/1", "unexpected project report")
    stages, blockers = report.get("stages"), report.get("blockers")
    require(isinstance(stages, dict) and stages and all(v in ("PASS", "HOLD", "ADVISORY")
            for v in stages.values()) and isinstance(blockers, list)
            and all(isinstance(k, str) for k in blockers) and len(set(blockers)) == len(blockers)
            and set(blockers) == {k for k, v in stages.items() if v == "HOLD"},
            "inconsistent verification stages and blockers")
    passed = not blockers
    require(report.get("passed") is passed and report.get("status") == ("PASS" if passed else "HOLD"),
            "contradictory project status")
    return passed


def label(value):
    return isinstance(value, str) and bool(value.strip())


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def measurements(case):
    """Metrics are identified by key, independent of report ordering."""
    require(isinstance(case.get("metrics"), list), "missing board metrics")
    output = {}
    for metric in case["metrics"]:
        name = metric.get("key")
        require(label(name) and name not in output, "invalid or duplicate board metric")
        require(label(metric.get("unit")) and label(metric.get("status"))
                and all(finite(metric.get(k)) for k in ("value", "limit", "target")),
                "invalid board measurement")
        output[name] = metric
    return output


def metrics(report):
    return unique([((case["mode"], case["name"], key), measurement)
                   for case in report["baseline"]["simulation"]["cases"]
                   for key, measurement in measurements(case).items()])


def si_envelope(envelope):
    """Keep the source/load association when checking corner measurements."""
    corners = {}
    for corner in envelope["corners"]:
        key = (corner.get("source_ohm"), corner.get("load_pf"))
        require(all(map(finite, key)) and key not in corners and type(corner.get("passed")) is bool
                and label(corner.get("reference_status")), "invalid or duplicate SI corner")
        corners[key] = dict(corner, metrics=measurements(corner))
    return dict(envelope, corners=[corners[k] for k in sorted(corners)])


def case_records(report):
    """Compare case decisions by identity, even if counts and scalar readings agree."""
    rows = report["baseline"]["simulation"]["cases"]
    require(isinstance(rows, list), "missing simulation cases")
    output = {}
    for case in rows:
        key = (case.get("mode"), case.get("name"))
        require(all(map(label, key)) and key not in output, "invalid or duplicate board case")
        require(all(label(case.get(k)) for k in ("status", "decision", "model", "backend"))
                and type(case.get("advisory", False)) is bool, "invalid board case result")
        fields = ("status", "decision", "model", "backend", "action", "coverage_complete", "unmodeled",
                  "current_hotspot", "peak_current_density_a_mm2", "pitch_mm", "paths", "branch_load_pf",
                  "peak_xyz_mm")
        record = {k: case[k] for k in fields if k in case}
        record["advisory"] = case.get("advisory", False)
        if "unmodeled" in record:
            record["unmodeled"] = sorted(record["unmodeled"])
        if key[0] == "si":
            require(isinstance(case.get("reference_analysis"), dict)
                    and label(case["reference_analysis"].get("status"))
                    and isinstance(case.get("verdict"), dict) and label(case["verdict"].get("level")),
                    "missing SI reference or verdict")
            for field in ("verdict", "reference_analysis", "driver"):
                # Explanatory wording is independent of the solver inputs and decisions.
                if field in case:
                    record[field] = {k: v for k, v in case[field].items() if k not in ("assumptions", "reasons")}
            if "envelope" in case:
                record["envelope"] = si_envelope(case["envelope"])
        output[key] = record
    return output


def case_differences(old, new):
    changes, added = [], []
    for key in sorted(old.keys() | new.keys()):
        before, after = old.get(key), new.get(key)
        if before is None or after is None:
            changes.append(dict(key=key, before=before, after=after))
            continue
        fields = []
        for field in sorted(before.keys() | after.keys()):
            # The frozen Rev A report predates the EMC peak coordinates.
            # Record their addition separately. Moving or losing a known peak is a change.
            if field == "peak_xyz_mm" and key[0] == "emc" and field not in before:
                xyz = after[field]
                require(isinstance(xyz, list) and len(xyz) == 3 and all(map(finite, xyz)),
                        "invalid EMC peak location")
                added.append(dict(key=key, field=field, value=xyz))
            elif field not in before or field not in after or before[field] != after[field]:
                fields.append(field)
        if fields:
            changes.append(dict(key=key, fields=fields,
                                before={k: before[k] for k in fields if k in before},
                                after={k: after[k] for k in fields if k in after}))
    return changes, added


def snapshot(r):
    verification_passed(r)
    base, antenna = r["baseline"], r["antenna"]
    cases = base["simulation"]["cases"]
    pour = base["copper_pour"]
    refs = [c["reference_analysis"]["status"] for c in cases if c["mode"] == "si"]
    corners = [row for c in cases if c["mode"] == "si" for row in c.get("envelope", {}).get("corners", [])]
    return dict(status=r["status"], stages=r["stages"], blockers=r["blockers"], erc=r["erc"]["valid"],
                drc=base["valid"], diagnostics=dict(Counter(w["severity"] for w in base["diagnostics"])),
                connected=base["fully_connected"], unconnected=base["unconnected_count"],
                airwires=len(r["airwires"]), mismatched_pins=len(r["mismatched_pins"]),
                missing_nets=len(r["missing_or_disconnected_nets"]),
                copper_reference_passed=pour["reference_passed"], unreferenced_nm=base["metrics"]["unreferenced_nm"],
                decoupling=dict(Counter(d["status"] for d in base["decoupling"])),
                reference_analysis=dict(Counter(refs)),
                si_corners=len(corners), si_corner_metrics=sum(len(row["metrics"]) for row in corners),
                cases={mode: dict(Counter(c["decision"] for c in cases if c["mode"] == mode))
                       for mode in sorted({c["mode"] for c in cases})},
                thermal=[m for key, m in metrics(r).items() if key[0] == "thermal"],
                unmodeled_heat_sources=[len(t["references"]) for t in r["unmodeled_heat_sources"]],
                antenna=antenna["status"], antenna_reason=antenna.get("reason") or antenna.get("warning"),
                missing_coverage=r["obligations"]["missing_coverage"], screening_only=base["simulation"]["screening_only"],
                release_scope=r["release_scope"], physical_validation=r["physical_validation"])


def compare(original, current):
    require(current["plan_sha256"] == original["plan_sha256"], "plan drift")
    for key in ("board_sha256", "sheet_sha256", "effective_policy", "plan", "library", "requirement_evidence_sha256"):
        require(current["inputs"][key] == original["inputs"][key], "changed verification input "+key)
    prior, now = case_records(original), case_records(current)
    require(prior, "empty case baseline")
    case_changes, added = case_differences(prior, now)
    old, new = metrics(original), metrics(current)
    changes = []
    for key in sorted(old.keys() | new.keys()):
        if old.get(key) != new.get(key):
            changes.append(dict(key=key, before=old.get(key), after=new.get(key)))
    left, right = snapshot(original), snapshot(current)
    return dict(before=left, after=right, metrics_before=len(old), metrics_after=len(new), metric_changes=changes,
                cases_before=len(prior), cases_after=len(now), case_changes=case_changes, additional_evidence=added,
                changed_summary=sorted(k for k in left if left[k] != right[k]),
                changed_input_fields=sorted(k for k in original["inputs"].keys() | current["inputs"].keys()
                                            if original["inputs"].get(k) != current["inputs"].get(k)))


def invoke(args, cwd, env, name, *cmd):
    target = args.out/(name+".json")
    with (args.out/(name+".log")).open("xb") as log:
        result = subprocess.run([args.pcb, *cmd, "--result", target], cwd=cwd, env=env,
                                stdout=log, stderr=subprocess.STDOUT, check=False)
    require(result.returncode in (0, 1) and target.is_file(), name+" unavailable, see private log")
    data, _ = read(args.out, target.name)
    if cmd[:2] == ("parts", "audit"):
        require(result.returncode == 0, "parts audit unavailable")
    else:
        success = verification_passed(data) if cmd[1] == "verify" else data["ready_for_layout"]
        require(success is (result.returncode == 0), "contradictory CLI result")
    return data


def replay(args, copy, env, params, original, hashes):
    current = invoke(args, copy, env, "archived-input", "project", "verify",
                     "--params", "@verification/verify.json")
    delta = compare(original, current)
    save(args.out/"comparison.json", delta)
    report = dict(archived_input=delta["after"], refreshed=None)
    if hashes["emcraft"] != original["antenna"]["solver_sha256"]:
        require(current["antenna"]["status"] == "STALE_EVIDENCE" and not current["passed"],
                "archived solve was not marked stale")
        if args.resimulate_antenna:
            directory = args.out/"new-antenna"
            request = {k: params[k] for k in ("antenna_acceptance", "antenna_designs")}
            request["antenna_dir"] = str(directory)
            save(args.out/"antenna-request.json", request)
            antenna = invoke(args, copy, env, "antenna", "project", "antenna",
                             "--params", "@"+str(args.out/"antenna-request.json"))
            require(antenna["solver_sha256"] == hashes["emcraft"] and antenna["input"] == original["antenna"]["input"],
                    "antenna solver or model mismatch")
            report["new_evidence"] = antenna["status"]
            if antenna["ready_for_layout"] is True:
                updated = dict(params, antenna_dir=str(directory), expected_antenna_sha256=antenna["evidence_sha256"])
                save(args.out/"verify.json", updated)
                current = invoke(args, copy, env, "refreshed", "project", "verify",
                                 "--params", "@"+str(args.out/"verify.json"))
                require(current["inputs"]["antenna_evidence_sha256"] == antenna["evidence_sha256"],
                        "unmatched refreshed evidence")
                delta = compare(original, current)
                save(args.out/"refreshed-comparison.json", delta)
                report["refreshed"] = delta["after"]
    report.update(status=current["status"], changed_metrics=len(delta["metric_changes"]),
                  changed_cases=len(delta["case_changes"]), additional_evidence=len(delta["additional_evidence"]))
    return report


def regression_passed(review):
    return review["status"] == "PASS" and review["changed_cases"] == review["changed_metrics"] == 0


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "library", "sdk", "bin", "pcb", "emcraft", "out"):
        cli.add_argument("--"+name, type=Path, required=True)
    cli.add_argument("--resimulate-antenna", action="store_true",
                     help="If stale, perform a new dual-grid EMCraft solve on Metal")
    args = cli.parse_args()
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, value.resolve())
    board, pins = configuration(args.config)
    home = args.config.parent/".cache/regression/uno-rev-a/home"
    for path in (args.out, *args.out.parents):
        require(path not in (board.parent, args.config.parent, args.library, Path(__file__).resolve().parents[1])
                and not (path/".git").exists(), "use a private output outside repositories")
    args.out.mkdir(mode=0o700, parents=True)
    require(subprocess.check_output(["git", "-C", board, "rev-parse", "HEAD"], text=True).strip() == pins["commit"],
            "wrong board commit")
    objects = Path(subprocess.check_output(["git", "-C", args.library, "rev-parse",
                                             "--absolute-git-dir"], text=True).strip())/"objects"
    hashes = {k: digest(getattr(args, k)) for k in ("bin", "pcb", "emcraft", "sdk")}
    with tempfile.TemporaryDirectory(dir=args.out) as temp:
        work = Path(temp)
        copy = work/"copy"
        files = copy_archive(board, copy, pins["checksums"])
        params, original = verify_archive(copy, pins)
        save(args.out/"inputs.json", dict(archive=pins, files=files, binaries=hashes))
        summaries = {}
        for mode in ("auto", "sparse"):
            dest = args.out/mode
            dest.mkdir()
            summaries[mode] = check(copy, args.library, args.sdk, args.bin, mode, dest)
        inventory = read(args.out, "auto/coverage.json")[0]["inventory"]
        require(home.is_dir() and not any(p.is_symlink() for p in home.rglob("*")), "R30 regression cache required")
        shutil.copytree(home, work/"home")
        env = dict(os.environ, HOME=str(work/"home"), GIT_ALTERNATE_OBJECT_DIRECTORIES=str(objects),
                   GIT_ALLOW_PROTOCOL="file", EMCRAFT_BIN=str(args.emcraft), CIRCUITCRAFT_BIN=str(args.bin))
        audits = {}
        for ext in ("SchDoc", "PcbDoc"):
            data = invoke(args, copy, env, "audit-"+ext, "parts", "audit", "--open", "P4-C6-Uno/P4-C6-Uno."+ext)
            audits[ext] = audit(data, inventory, pins["library"])
        save(args.out/"audits.json", audits)
        review = replay(args, copy, env, params, original, hashes)
        require(all(digest(copy/name) == h for name, h in files.items()), "board inputs changed during replay")
        require(all(digest(getattr(args, k)) == h for k, h in hashes.items()), "binary changed during replay")
    report = dict(checked_files=len(files), circuitcraft=list(summaries), project=review,
                  regression_passed=regression_passed(review),
                  production_qualified=False)
    save(args.out/"summary.json", report)
    print(json.dumps(dict(project=review["status"], changed_metrics=review["changed_metrics"],
                          changed_cases=review["changed_cases"], regression_passed=report["regression_passed"],
                          circuitcraft=list(summaries), production_qualified=False)))
    if not report["regression_passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
