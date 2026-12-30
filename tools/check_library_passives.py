"""Offline release audit. Exercise SDK-derived RLC models in CircuitCraft and
check the observable passive subset of reviewed application templates.

The source library is read only. Run against a trusted SDK and checkout.
Reports contain private IDs and model coverage; keep them outside source trees.
"""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile

UNITS = {"resistor": ("R", "Ω"), "inductor": ("L", "H"), "capacitor": ("C", "F")}
PREFIX = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3,
          "": 1., "K": 1e3, "k": 1e3, "M": 1e6}
MAX_ERROR = 1e-8


def require(ok, error):
    if not ok:
        raise ValueError(error)


def run(cmd, stdin=None, *, reject=False):
    p = subprocess.run(cmd, text=True, input=stdin, capture_output=True, timeout=90, check=False)
    if reject:
        require(p.returncode != 0 and "node merge" in p.stderr,
                "SDK should require explicit node merge for a jumper")
        return
    if p.returncode:
        raise RuntimeError(f"{cmd[0]} failed: {p.stderr[:1200]}")
    return p.stdout.strip()


def unique(pairs):
    data = dict(pairs)
    require(len(data) == len(pairs), "duplicate JSON key")
    return data


def read(root, name, limit=16):
    path = root / name
    require(path.resolve() == path and path.is_file(), f"invalid release path for {name}")
    with path.open("rb") as f:
        raw = f.read(limit * 1024 * 1024 + 1)
    require(len(raw) <= limit * 1024 * 1024, f"oversized {name}")
    return json.loads(raw, object_pairs_hook=unique), sha256(raw).hexdigest()


def spice_inventory(sdk, root, pin, entries):
    """Check the reviewed metadata separately from each content-addressed file."""
    reviewed = [e for e in entries if e["kind"] == "spice" and e["review"]["status"] == "reviewed"]
    items = {}
    # Older snapshots with no reviewed SPICE models have no distribution list
    # and can still be checked by their original SDK.
    if not reviewed:
        return dict(policy_sha256=None, ready=0, missing_external=0, items=items)
    policy, policy_hash = read(root, "models/spice-files.json")
    internal, external = policy.get("internal"), policy.get("external")
    ids = {e["part_id"] for e in reviewed}
    require(set(policy) == {"format", "internal", "external"}
            and policy["format"] == "craft.spice-files/1" and len(ids) == len(reviewed)
            and isinstance(internal, dict) and isinstance(external, dict)
            and set(internal).isdisjoint(external) and (set(internal) | set(external)) == ids
            and set(internal.values()).isdisjoint(external.values()), "invalid SPICE distribution policy")
    levels = {"estimated": "L1", "vendor": "L2", "measured": "L3"}
    for entry in reviewed:
        pid = entry["part_id"]
        require(re.fullmatch("[a-zA-Z0-9_-]+", pid), "invalid SPICE part ID")
        model, digest = read(root, f"models/{pid}/spice.json")
        data, basis = model["data"], model["basis"]
        key = data["file_sha256"]
        require(digest == entry["sha256"] and model["part_id"] == pid and basis in levels
                and data["kind"] == "spice" and re.fullmatch("[0-9a-f]{64}", key),
                f"{pid}: SPICE descriptor mismatch")
        package = "internal" if pid in internal else "external"
        require(policy[package].get(pid) == key
                and (package != "internal" or basis == "estimated"),
                f"{pid}: inconsistent SPICE distribution policy")
        path = root / "spice" / (key + ".cir")
        require(not path.parent.is_symlink() and not path.is_symlink() and path.resolve() == path,
                f"{pid}: linked SPICE file")
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            require(package == "external", f"{pid}: missing {package} SPICE file")
            # An absent, explicitly external file is the only non-fatal case.
            receipt = json.loads(run([sdk, "model", root, pid, "spice"]), object_pairs_hook=unique)
            size, status = None, "missing_external"
        else:
            require(path.is_file() and 0 < size <= 2 * 1024 * 1024,
                    f"{pid}: invalid {package} SPICE file")
            with path.open("rb") as f:
                raw = f.read(size + 1)
            require(len(raw) == size and sha256(raw).hexdigest() == key,
                    f"{pid}: corrupt {package} SPICE file")
            receipt = json.loads(run([sdk, "spice", root, pid]), object_pairs_hook=unique)
            require(receipt["verified_bytes"] == size and receipt["level"] == levels[basis],
                    f"{pid}: incorrect SPICE file receipt")
            status = "ready"
        require(receipt["pin"] == pin and receipt["entry"] == entry and receipt["model"] == model,
                f"{pid}: SDK SPICE identity mismatch")
        items[pid] = dict(status=status, distribution=package, level=levels[basis], basis=basis,
                          descriptor_sha256=digest, file_sha256=key, verified_bytes=size)
    ready = sum(item["status"] == "ready" for item in items.values())
    return dict(policy_sha256=policy_hash, ready=ready, missing_external=len(items) - ready, items=items)


def published(part):
    """Read the published symbol value independently of SDK conversion."""
    kind, unit = UNITS[part["symbol_kind"]]
    text = part["value"]
    match = re.fullmatch(r"([+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?)"
                         r"([pnuµμmkKM]?)" + unit, text)
    require(match is not None, f"{part['part_id']}: unsupported {unit} value {text!r}")
    number, prefix = match.groups()
    value = float(number) * PREFIX[prefix]
    if kind == "R" and re.fullmatch(r"[0.]+", number) and value == 0:
        return "jumper", value
    require(math.isfinite(value) and value > 0, f"invalid published value {text!r}")
    return kind, value


def sdk_part(sdk, root, pin, part):
    pid = part["part_id"]
    kind, value = published(part)
    cmd = [sdk, "netlist", root, pid, "R1" if kind == "jumper" else kind + "1", "p", "n"]
    if kind == "jumper":
        result = json.loads(run([sdk, "nominal", root, pid]))
        n = result["nominal"]
        require(result["pin"] == pin and n["part_id"] == pid and n["value_si"] == 0
                and n["element"] == "jumper" and n["symbol_pins"] == ["1", "2"],
                f"{pid}: unexpected jumper identity")
        run(cmd, reject=True)
        return pid, (kind, value, None)
    fields = run(cmd).split()
    require(len(fields) == 4 and fields[:3] == [kind + "1", "p", "n"]
            and math.isclose(float(fields[3]), value, rel_tol=2e-15),
            f"{pid}: SDK netlist differs from published symbol")
    return pid, (kind, value, fields[3])


def solve(tool, name, elements, analysis):
    deck = "\n".join([name, *elements, "." + analysis, ".end", ""])
    report = json.loads(run([tool, "solve", "--matrix", "sparse", "-"], deck))
    result, = report["analyses"]
    require(report["input_sha256"] == sha256(deck.encode()).hexdigest()
            and report["matrix"]["backend"] == "sparse" and result["kind"] == analysis.split()[0],
            "wrong CircuitCraft result identity")
    return result, {"deck_sha256": report["input_sha256"], "solver_version": report["version"],
                    "matrix": report["matrix"]}


def ac_check(tool, values):
    elements = []
    probes = {}
    for pid, (kind, value, literal) in values.items():
        if kind == "jumper":
            continue
        n = len(probes)
        node = f"N{n}"
        probes[node] = pid, kind, value
        # Independent 1 A small-signal current into each isolated two-terminal DUT.
        elements.extend([f"I{n} 0 {node} AC 1", f"{kind}{n} {node} 0 {literal}"])
    require(probes, "release has no positive RLC models")
    result, summary = solve(tool, "Published passive impedance", elements, "ac dec 5 10 10meg")
    frequencies = result["frequency_hz"]
    require(len(frequencies) == 31, "incomplete frequency sweep")
    errors = {}
    for node, (pid, kind, value) in probes.items():
        samples = result["voltages_v"][node]
        require(len(samples) == len(frequencies), f"{pid}: incomplete impedance trace")
        worst = 0.
        for i, f in enumerate(frequencies):
            require(math.isclose(f, 10 ** (1 + i/5), rel_tol=1e-12), "wrong AC frequency")
            s = 2j * math.pi * f
            expected = {"R": value, "C": 1 / (s * value), "L": s * value}[kind]
            error = abs(complex(*samples[i]) - expected) / abs(expected)
            require(error <= MAX_ERROR, f"{pid}: impedance mismatch at {f:g} Hz ({error})")
            worst = max(worst, error)
        errors[pid] = worst
    return dict(summary, parts=len(probes), frequencies_hz=frequencies,
                checks=len(probes) * len(frequencies), max_relative_error=max(errors.values()),
                error_by_part=errors)


def applications(index, pin, parts, spice, values):
    """Validate every release binding, including the alternatives in select.choices."""
    require(index["format"] == "pcbcraft.applications/1"
            and index["library_sha256"] == pin["library_sha256"], "stale application catalog")
    records, dividers = [], []
    seen, missing = set(), Counter()
    for app in index["items"]:
        uid, t = app["id"], app["template"]
        require(uid and uid not in seen and t["state"] == "reviewed"
                and t["format"] == "pcbcraft.application/1" and app["revision"] > 0
                and all(t[key] == app[key] for key in ("id", "revision", "title")),
                f"{uid}: invalid or duplicate template")
        seen.add(uid)
        require(any(p.get("part_id") == app["part_id"] for p in t["parts"]),
                f"{uid}: missing primary device")
        refs, absent, untested, options, bridges = set(), [], [], [], []
        missing_external, alternates = [], []
        for p in t["parts"]:
            ref = p["ref"]
            require(ref and ref.upper() not in refs, f"{uid}: duplicate reference {ref}")
            refs.add(ref.upper())
            choices = p["select"]["choices"] if "select" in p else [p]
            require(choices, f"{uid}: {ref} missing choices")
            if "select" in p:
                options.append(ref)
            for choice in choices:
                pid = choice["part_id"]
                require(pid in parts and parts[pid]["mpn"] == choice["mpn"],
                        f"{uid}/{ref}: part or MPN mismatch for {pid}")
                key = {"ref": ref, "part_id": pid, "mpn": choice["mpn"]}
                if pid in values:
                    require(set(p["pins"]) == {"1", "2"}, f"{uid}/{ref}: invalid RLC pins")
                    if values[pid][0] == "jumper":
                        bridges.append(ref)
                    if pid in spice:
                        alternates.append(dict(key, status=spice[pid]["status"]))
                elif pid in spice:
                    if spice[pid]["status"] == "missing_external":
                        missing_external.append(key)
                    else:
                        untested.append(key)
                else:
                    absent.append(key)
                    missing[pid] += 1
        if absent:
            status = "missing_models"
        elif missing_external:
            status = "missing_external_spice"
        elif untested:
            status = "spice_not_validated"
        elif options:
            status = "selection_required"
        else:
            status = "passive_only_not_solved"
        report = dict(id=uid, main_part_id=app["part_id"], status=status, missing_models=absent,
                      spice_not_validated=untested, missing_external_spice=missing_external,
                      nominal_spice_alternatives=alternates, selection_required=options, jumper_refs=bridges)
        if not options:
            arms = divider(t, values)
            if arms:
                dividers.append((uid, arms))
                report["isolated_divider"] = [[ref for ref, _ in arm] for arm in arms]
        records.append(report)
    coverage = dict(total=len(records), full_circuit_verified=0,
                    status_counts=dict(Counter(r["status"] for r in records)),
                    missing_parts=[dict(part_id=pid, mpn=parts[pid]["mpn"], occurrences=count)
                                   for pid, count in missing.most_common()], items=records)
    return coverage, dividers


def divider(t, values):
    """Accept exactly one series chain via FB, excluding other output loads."""
    graph = defaultdict(list)
    for p in t["parts"]:
        pid = p.get("part_id")
        if pid not in values or values[pid][0] not in ("R", "jumper"):
            continue
        a, b = p["pins"]["1"], p["pins"]["2"]
        if not a or not b:
            return None
        graph[a].append((p["ref"], pid, b))
        graph[b].append((p["ref"], pid, a))
    if len(graph["FB"]) != 2:
        return None
    arms, seen = {}, {"FB"}
    for edge in graph["FB"]:
        resistors = []
        while True:
            ref, pid, net = edge
            # Merge zero-ohm series links only in this isolated path.
            if values[pid][0] == "R":
                resistors.append((ref, pid))
            if net in ("VOUT", "GND"):
                if net in arms or not resistors:
                    return None
                arms[net] = resistors
                break
            if net in seen or len(graph[net]) != 2:
                return None
            seen.add(net)
            first, second = graph[net]
            edge = first if second[0] == ref else second
    return arms["VOUT"], arms["GND"]


def check_dividers(tool, dividers, values):
    if not dividers:
        return {"count": 0, "checks": []}
    elements = []
    probes = []
    for n, (uid, arms) in enumerate(dividers):
        high, sense = f"high{n}", f"fb{n}"
        elements.append(f"V{n} {high} 0 1")
        totals = []
        for arm, end in zip(arms, (high, "0")):
            start = sense
            totals.append(sum(values[pid][1] for _, pid in arm))
            for j, (_, pid) in enumerate(arm):
                nxt = end if j == len(arm) - 1 else f"x{len(elements)}"
                elements.append(f"R{len(elements)} {start} {nxt} {values[pid][2]}")
                start = nxt
        probes.append((uid, sense, totals[1] / sum(totals)))
    result, summary = solve(tool, "Unloaded passive ratios", elements, "op")
    checks = []
    for uid, name, expected in probes:
        actual, = result["voltages_v"][name]
        require(math.isclose(actual, expected, rel_tol=MAX_ERROR), f"{uid}: divider mismatch")
        checks.append(dict(id=uid, expected=expected, actual=actual))
    return dict(summary, count=len(checks), checks=checks)


def audit(root, sdk, tool):
    check = json.loads(run([sdk, "check", root]))
    pin = check["pin"]
    manifest, _ = read(root, "release/manifest.json")
    catalog, digest = read(root, "release/catalog.json", 96)
    require(manifest["format"] == "pcbcraft.library-release/2" and manifest["file"] == "catalog.json"
            and manifest["catalog_sha256"] == digest and catalog["format"] == "pcbcraft.catalog/1"
            and pin["library_sha256"] == manifest["sha256"] == catalog["library_sha256"]
            and pin["library_revision"] == catalog["revision"] == manifest["revision"],
            "catalog changed after SDK check")
    parts = {row["summary"]["part_id"]: row["summary"] for row in catalog["parts"]}
    require(len(parts) == len(catalog["parts"]) == check["parts"], "catalog size mismatch")
    entries = []
    if pin["models_sha256"]:
        models, digest = read(root, "models/manifest.json")
        require(pin["models_sha256"] == digest and pin["models_revision"] == models["revision"]
                and pin["library_revision"] == models["library_revision"]
                and pin["library_sha256"] == models["library_sha256"], "model index mismatch")
        entries = models["entries"]
    inventory = spice_inventory(sdk, root, pin, entries)
    spice = inventory["items"]
    index, app_hash = read(root, "release/applications.json")
    passives = [p for p in parts.values() if p["symbol_kind"] in UNITS and p["pin_count"] == 2]
    with ThreadPoolExecutor(max_workers=4) as workers:
        values = dict(workers.map(lambda p: sdk_part(sdk, root, pin, p), passives))
    require(len(values) == check["nominal"], "SDK nominal coverage mismatch")
    ac = ac_check(tool, values)
    coverage, dividers = applications(index, pin, parts, spice, values)
    ratios = check_dividers(tool, dividers, values)
    require(spice_inventory(sdk, root, pin, entries) == inventory
            and check == json.loads(run([sdk, "check", root]))
            and app_hash == read(root, "release/applications.json")[1], "library changed during audit")
    return dict(format="circuitcraft.library-coverage/1", pin=pin, applications_sha256=app_hash,
                parts=len(parts), reviewed_spice_parts=len(spice), spice_files=inventory,
                nominal_counts=dict(Counter(v[0] for v in values.values())),
                jumper_merge_required=[pid for pid, v in values.items() if v[0] == "jumper"],
                impedance=ac, isolated_dividers=ratios, applications=coverage)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--sdk", type=Path, required=True)
    parser.add_argument("--bin", type=Path, required=True)
    parser.add_argument("--out", type=Path, help="Private JSON report, outside the release and source trees")
    args = parser.parse_args()
    root = args.library.resolve()
    if args.out:
        destination = args.out.resolve()
        for private in (root, Path(__file__).resolve().parents[1]):
            require(not destination.is_relative_to(private), "store private results outside source trees")
        require(not args.out.is_symlink(), "report cannot be a symbolic link")
    report = audit(root, args.sdk.resolve(), args.bin.resolve())
    payload = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
    if not args.out:
        print(payload)
        return
    # Keep output private and avoid following a pre-existing hard link.
    with tempfile.TemporaryDirectory(dir=destination.parent) as work:
        temp = Path(work) / "report.json"
        temp.write_text(payload + "\n", encoding="utf-8")
        temp.chmod(0o600)
        temp.replace(destination)
    print(json.dumps({"parts": report["parts"], "nominal_counts": report["nominal_counts"],
                      "reviewed_spice_parts": report["reviewed_spice_parts"],
                      "spice_ready": report["spice_files"]["ready"],
                      "spice_missing_external": report["spice_files"]["missing_external"],
                      "ac_checks": report["impedance"]["checks"],
                      "max_relative_error": report["impedance"]["max_relative_error"],
                      "isolated_dividers": report["isolated_dividers"]["count"],
                      "applications": report["applications"]["total"],
                      "status_counts": report["applications"]["status_counts"]}))


if __name__ == "__main__":
    main()
