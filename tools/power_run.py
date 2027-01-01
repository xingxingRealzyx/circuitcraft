"""Private offline power experiments. Only fixed, hash-verified models enter a deck."""
import json
import math
from hashlib import sha256
from pathlib import Path
from functools import lru_cache

from check_library_passives import read, require, run, unique
from check_power_tree import APPS_SHA, M27_PIN, PIN
import check_tps62162_native as native
import check_tps62162_startup as ref


def arguments(parser):
    for option in ("bin", "sdk", "library", "vendor-dir", "out"):
        parser.add_argument("--"+option, required=True, type=Path)
    args = parser.parse_args()
    for k, v in vars(args).items():
        if isinstance(v, Path):
            setattr(args, k, v.resolve())
    for repo in (args.library, Path(__file__).resolve().parents[1]):
        require(repo != args.out and repo not in args.out.parents, "use a private output outside the repositories")
    args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    return args


def bindings(root, sdk):
    pin = json.loads(run([sdk, "check", root]), object_pairs_hook=unique)["pin"]
    require(pin in (PIN, M27_PIN), "expected the R30/M26 or R30/M27 SDK release")

    @lru_cache(None)
    def inspect(part):
        row = json.loads(run([sdk, "inspect", root, part]), object_pairs_hook=unique)
        require(row["pin"] == pin, "inconsistent SDK release")
        return row

    index, digest = read(root, "release/applications.json")
    require(digest == APPS_SHA and index["format"] == "pcbcraft.applications/1"
            and index["library_sha256"] == pin["library_sha256"], "application index mismatch")
    return index["items"], inspect, pin


def reviewed_spice(root, pid, inspected):
    """Use reviewed M27 metadata even in a snapshot without candidate sources."""
    if inspected["pin"] != M27_PIN:
        return None
    entries = [e for e in inspected["entries"] if e["kind"] == "spice"]
    if not entries:
        return None
    entry, = entries
    descriptor, digest = read(root, Path("models") / pid / "spice.json", 1)
    require(entry["part_id"] == descriptor["part_id"] == pid and entry["sha256"] == digest
            and entry["review"]["status"] == "reviewed" and descriptor["basis"] == "vendor"
            and descriptor["data"]["kind"] == "spice", "invalid reviewed SPICE binding")
    return descriptor, digest


def save(path, data):
    with path.open("x", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False, allow_nan=False)
        f.write("\n")


def validate(check, payload, result, stop_us, step_ns):
    try:
        return _validate(check, payload, result, stop_us, step_ns)
    except (KeyError, TypeError, IndexError, OverflowError) as exc:
        raise ValueError("malformed power trace") from exc


def _validate(check, payload, result, stop_us, step_ns):
    request = json.loads(payload)
    require(result["format"] == "circuitcraft.trace/1" and check == result["check"]
            and check["format"] == "circuitcraft.trace-check/1"
            and check["input_sha256"] == sha256(payload).hexdigest()
            and check["netlist_sha256"] == sha256(request["netlist"].encode()).hexdigest()
            and check["integration"] == "gear" and check["matrix"]["backend"] == "sparse"
            and check.get("max_internal_step_s") == request.get("max_internal_step_s")
            and check["voltages"] == request["voltages"] and check["currents"] == request["currents"]
            and set(result["voltages_v"]) == set(request["voltages"])
            and set(result["currents_a"]) == set(request["currents"]), "trace identity mismatch")
    control = check.get("gear_control")
    if control is not None or "gear_control" in request:
        expected = dict(relative_tolerance=.001, event_tolerance_s=1e-12, affine_events=False, windows=[])
        expected.update(request.get("gear_control", {}))
        require(control == expected and "gear_control" in request, "Gear control mismatch")
        counts = result["diagnostics"].get("window_steps", [])
        require(len(counts) == len(control["windows"]) and all(type(n) is int and n > 0 for n in counts)
                and sum(counts) <= result["diagnostics"]["accepted"], "incomplete window diagnostics")
    # Subtracting adjacent time stamps on long records costs a few ulps
    # of the elapsed time. Never widen the solver's integration tolerance.
    slack = 8 * math.ulp(stop_us*1e-6)
    native.diagnostics(check, result["diagnostics"], step_ns*1e-9 + slack)
    t = result["time_s"]
    columns = dict(time=t, **result["voltages_v"], **result["currents_a"])
    require(len(t) == check["samples"] and t[0] == 0 and abs(t[-1]-stop_us*1e-6) < 1e-15
            and all(0 < y-x <= step_ns*1e-9 + slack for x, y in zip(t, t[1:]))
            and all(len(c) == len(t) and all(map(math.isfinite, c)) for c in columns.values()),
            "incomplete transient grid")
    return columns


def solve(binary, request, path, stop_us, step_ns, temp=27):
    payload = json.dumps(request, separators=(",", ":")).encode()
    check = native.invoke(binary, "check-trace", payload, 60)
    require(check["temperature_c"] == temp, "incorrect temperature")
    result = native.invoke(binary, "trace", payload, 2400)
    columns = validate(check, payload, result, stop_us, step_ns)
    data = json.dumps(result, separators=(",", ":"), allow_nan=False).encode()
    with path.open("xb") as f:
        f.write(data)
    return columns, dict(check=check, diagnostics=result["diagnostics"], trace_sha256=sha256(data).hexdigest())


def binaries(args):
    return {key: ref.digest(value) for key, value in vars(args).items() if key in ("bin", "sdk", "ngspice")}
