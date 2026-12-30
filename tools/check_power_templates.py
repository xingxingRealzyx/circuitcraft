"""Check isolated branches and inventory model gaps in reviewed power templates.

Uses a trusted, read-only local release and its SDK. Keep the private JSON
outside the library and source trees. No controller or SPICE model is run.
"""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
import math
from pathlib import Path
import tempfile

import check_library_output as output
import check_library_passives as passive
from check_library_passives import require

MODEL_GAPS = ("missing_models", "missing_external_spice", "spice_not_validated")
GAPS = (*MODEL_GAPS, "selection_required", "jumper_refs")
FREQUENCIES = [10 ** (1 + i / 5) for i in range(31)]


def category(part):
    fields = part["category"].split("/")
    if fields[:2] == ["集成电路", "电源管理"]:
        return fields[2] if len(fields) > 2 and fields[2] else "uncategorized"
    return None


def grounded_caps(template, parts):
    """Group by exact net name. An open choice can block only its own bank."""
    groups = defaultdict(list)
    blocked = set()
    for row in template["parts"]:
        choices = row["select"]["choices"] if "select" in row else [row]
        if not any(parts[c["part_id"]]["symbol_kind"] == "capacitor" for c in choices):
            continue
        pins = row["pins"]
        if set(pins) != {"1", "2"} or list(pins.values()).count("GND") != 1:
            continue
        high = "2" if pins["1"] == "GND" else "1"
        net = pins[high]
        if not isinstance(net, str) or not net.strip():
            continue
        if "select" in row:
            blocked.add(net)
        else:
            groups[net].append((row, high))
    return {net: groups[net] for net in sorted(groups.keys() - blocked)}, sorted(blocked)


def banks(template, groups, symbols):
    results = []
    for net, rows in groups.items():
        caps = []
        for row, high in rows:
            pid = row["part_id"]
            symbol = symbols[pid]
            labels = symbol["pin_names"]
            polarized = {"1": "+", "2": "-"} if high == "1" else {"1": "-", "2": "+"}
            require(labels in ({"1": "1", "2": "2"}, polarized),
                    f"{pid}/{row['ref']}: unknown or reversed capacitor polarity")
            caps.append(dict(ref=row["ref"], part_id=pid, net_pin=high, farads=symbol["nominal_si"]))
        results.append(dict(net=net, port=net in template["ports"], capacitors=caps,
                            capacitance_f=math.fsum(c["farads"] for c in caps)))
    return results


def phasors(trace):
    require(len(trace) == len(FREQUENCIES) and all(
        len(pair) == 2 and all(type(x) in (float, int) and math.isfinite(x) for x in pair)
        for pair in trace), "invalid AC trace")
    return [complex(*pair) for pair in trace]


def simulate(tool, fixtures):
    """Solve the banks of one template together, with no shared non-ground nodes."""
    if not fixtures:
        return None
    deck = []
    for i, bank in enumerate(fixtures):
        deck.append(f"I{i} 0 B{i} AC 1")
        for j, cap in enumerate(bank["capacitors"]):
            nodes = f"B{i} 0" if cap["net_pin"] == "1" else f"0 B{i}"
            deck.append(f"C{i}_{j} {nodes} {cap['farads']:.17g}")
    result, receipt = passive.solve(tool, "Isolated grounded capacitors", deck, "ac dec 5 10 10meg")
    frequencies = result["frequency_hz"]
    require(len(frequencies) == len(FREQUENCIES) and all(
        math.isclose(f, expected, rel_tol=1e-12) for f, expected in zip(frequencies, FREQUENCIES)),
        "wrong AC frequency grid")
    currents = result["currents_a"]
    for i, bank in enumerate(fixtures):
        total = bank["capacitance_f"]
        volts = phasors(result["voltages_v"][f"B{i}"])
        source = phasors(currents[f"I{i}"])
        require(all(abs(amp - 1) <= passive.MAX_ERROR for amp in source), "wrong AC stimulus")
        branches = [phasors(currents[f"C{i}_{j}"]) for j in range(len(bank["capacitors"]))]
        error = split = kcl = 0.
        for k, f in enumerate(frequencies):
            expected = 1 / (2j * math.pi * f * total)
            error = max(error, abs(volts[k] - expected) / abs(expected))
            residual = source[k]
            for cap, branch in zip(bank["capacitors"], branches):
                amp = branch[k] if cap["net_pin"] == "1" else -branch[k]
                share = cap["farads"] / total
                split = max(split, abs(amp - share) / share)
                residual -= amp
            kcl = max(kcl, abs(residual))
        require(error <= passive.MAX_ERROR, "capacitor bank impedance mismatch")
        require(split <= passive.MAX_ERROR and kcl <= passive.MAX_ERROR, "branch current or KCL mismatch")
        bank.update(max_relative_error=error, max_branch_relative_error=split, max_kcl_error_a=kcl,
                    impedance_ohm=result["voltages_v"][f"B{i}"])
    return receipt


def gap_counts(items):
    return {key: sum(bool(r[key]) for r in items) for key in GAPS}


def counts(items):
    groups = [b for r in items for b in r["banks"]]
    return dict(templates=len(items),
                isolated_templates_verified=sum(bool(r["banks"] or r["divider"]) for r in items),
                isolated_banks_verified=len(groups),
                port_banks=sum(b["port"] for b in groups),
                capacitor_placements=sum(len(b["capacitors"]) for b in groups),
                impedance_checks=len(groups) * len(FREQUENCIES),
                max_relative_error=max((b["max_relative_error"] for b in groups), default=None),
                max_branch_relative_error=max((b["max_branch_relative_error"] for b in groups), default=None),
                max_kcl_error_a=max((b["max_kcl_error_a"] for b in groups), default=None),
                isolated_dividers_verified=sum(r["divider"] is not None for r in items),
                main_model_status_counts=dict(Counter(r["main_model_status"] for r in items)),
                status_counts=dict(Counter(r["status"] for r in items)),
                gap_counts=gap_counts(items))


def summarize(items):
    categories = defaultdict(list)
    mains = defaultdict(list)
    gaps = {}
    for row in items:
        categories[row["category"]].append(row)
        mains[row["main_part_id"]].append(row)
        for key in MODEL_GAPS:
            for part in row[key]:
                gap = gaps.setdefault(part["part_id"], dict(
                    mpn=part["mpn"], status=key, occurrences=0, template_ids=[]))
                gap["occurrences"] += 1
                if not gap["template_ids"] or gap["template_ids"][-1] != row["id"]:
                    gap["template_ids"].append(row["id"])
    summary = counts(items)
    summary["power_templates"] = summary.pop("templates")
    by_main = {pid: dict(mpn=rows[0]["main_mpn"], category=rows[0]["category"],
                         main_model_status=rows[0]["main_model_status"], templates=len(rows),
                         template_ids=[row["id"] for row in rows], gap_counts=gap_counts(rows))
               for pid, rows in mains.items()}
    return dict(summary, by_category={name: counts(rows) for name, rows in categories.items()},
                by_main_part=by_main, gaps_by_part=gaps)


def check_release(root, sdk, base, digests):
    pin = base["pin"]
    entries = []
    if pin["models_sha256"]:
        models, digest = passive.read(root, "models/manifest.json")
        require(digest == pin["models_sha256"], "model index changed during audit")
        entries = models["entries"]
    require(passive.spice_inventory(sdk, root, pin, entries) == base["spice_files"]
            and json.loads(passive.run([sdk, "check", root]), object_pairs_hook=passive.unique)["pin"] == pin
            and digests == (passive.read(root, "release/catalog.json", 96)[1],
                            passive.read(root, "release/manifest.json")[1],
                            passive.read(root, "release/applications.json")[1]),
            "library changed during power audit")


def audit(root, sdk, tool):
    root = Path(root).resolve()
    catalog, digest = passive.read(root, "release/catalog.json", 96)
    manifest, manifest_hash = passive.read(root, "release/manifest.json")
    index, app_hash = passive.read(root, "release/applications.json")
    base = passive.audit(root, sdk, tool)
    pin = base["pin"]
    require(app_hash == base["applications_sha256"] and digest == manifest["catalog_sha256"]
            and pin["library_sha256"] == catalog["library_sha256"] == manifest["sha256"]
            and pin["library_revision"] == catalog["revision"] == manifest["revision"],
            "release changed before power audit")
    parts = {row["summary"]["part_id"]: row["summary"] for row in catalog["parts"]}
    coverage = {r["id"]: r for r in base["applications"]["items"]}
    ratios = base["isolated_dividers"]
    dividers = {r["id"]: r for r in ratios["checks"]}
    items, excluded, jobs = [], [], []
    needed = set()
    for app in index["items"]:
        uid, pid = app["id"], app["part_id"]
        main = parts[pid]
        family = category(main)
        if family is None:
            excluded.append(dict(id=uid, revision=app["revision"], main_part_id=pid,
                                 category=main["category"], reason="non_power_category"))
            continue
        record = coverage[uid]
        require(record["main_part_id"] == pid and (uid in dividers) == ("isolated_divider" in record),
                f"{uid}: inconsistent passive audit")
        status = next((key for key in MODEL_GAPS if any(r["part_id"] == pid for r in record[key])),
                      "nominal")
        template = app["template"]
        groups, blocked = grounded_caps(template, parts)
        needed.update(row["part_id"] for group in groups.values() for row, _ in group)
        item = dict(record, revision=app["revision"], main_mpn=main["mpn"], category=family,
                    main_model_status=status, divider=dividers.get(uid), banks_pending_selection=blocked)
        items.append(item)
        jobs.append((item, template, groups))
    with ThreadPoolExecutor(max_workers=4) as workers:
        symbols = dict(workers.map(lambda pid: output.inspect(sdk, root, pin, parts[pid]), sorted(needed)))
    for item, template, groups in jobs:
        item["banks"] = banks(template, groups, symbols)
        item["ac"] = simulate(tool, item["banks"])
        if not item["banks"] and not item["divider"]:
            item["skipped"] = "no_fixed_grounded_capacitors_or_divider"
    check_release(root, sdk, base, (digest, manifest_hash, app_hash))
    return dict(format="circuitcraft.power-templates/1", pin=pin, catalog_sha256=digest,
                applications_sha256=app_hash, spice_files=base["spice_files"],
                scope="Isolated nominal grounded capacitor banks and unloaded dividers only.",
                ac_stimulus=dict(current_a=1, frequencies_hz=FREQUENCIES, relative_tolerance=passive.MAX_ERROR),
                divider_solve={k: v for k, v in ratios.items() if k not in ("checks", "count")},
                total_templates=len(index["items"]), non_power_templates=len(excluded),
                full_circuit_verified=0, items=items, excluded=excluded, **summarize(items))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("--library", "--sdk", "--bin", "--out"):
        parser.add_argument(flag, required=True, type=Path)
    args = parser.parse_args()
    root, dest = args.library.resolve(), args.out.resolve()
    require(not args.out.is_symlink() and not dest.is_relative_to(root)
            and not dest.is_relative_to(Path(__file__).resolve().parents[1]),
            "keep private reports outside both repositories and avoid symbolic links")
    report = audit(root, args.sdk.resolve(), args.bin.resolve())
    with tempfile.TemporaryDirectory(dir=dest.parent) as work:
        tmp = Path(work) / "report.json"
        tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(dest)
    print(json.dumps({key: report[key] for key in (
        "total_templates", "power_templates", "non_power_templates", "isolated_templates_verified",
        "isolated_banks_verified", "isolated_dividers_verified", "full_circuit_verified",
        "port_banks", "capacitor_placements", "impedance_checks", "max_relative_error",
        "main_model_status_counts", "gap_counts")}))
    require(report["isolated_templates_verified"], "no qualifying power branches")


if __name__ == "__main__":
    main()
