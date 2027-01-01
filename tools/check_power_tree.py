"""Exercise one coupled, averaged power tree against a trusted R30/M26 or R30/M27 checkout.

This is a system regression, not vendor model or application qualification.
Keep outputs private and outside repositories. See docs/power-tree.md.
"""
import argparse
import csv
from hashlib import sha256
import json
import math
from pathlib import Path
import subprocess

from check_library_passives import read, require, run, unique
import check_tps62162_native as native

PIN = dict(library_revision=30, models_revision=26,
           library_sha256="94a2235d5870b203ac35e846d5b5116ba2ca10b0fd6576e7f6c61bfa88ebd88a",
           models_sha256="3bb5a50075f628c5910a6679e8b13f5596cfc4c8bb8322d35032b3a874425372")
# P1 candidate manifests retain their historical source pin. The parts and
# application hashes are identical across these two approved model indexes.
M27_PIN = dict(PIN, models_revision=27,
               models_sha256="38063d64ea69421a7ee4faff067d86f4014963984242bfbbe80bb43a948e13aa")
APPS_SHA = "9bacd668bbaeca1ecb4ffafc45aa45d1e9ebe157cdea284bd9b3af201a303202"
RL_SHA = "60bb862aae807ed44a22c44ed694ac27bf48e6dad4a89f354577bffad7153f92"
DCR = .062  # typical ohms in the pinned M26 series RL record
# Map local template pins to shared supply nets. The SS/BOOT and logic pins
# are not power storage nodes in the average model.
STAGES = {
    "mux": ("C485916", {"VIN": "bat", "IN2": "usb", "VOUT": "mux"}),
    "fuse": ("C2155674", {"VIN": "mux", "VOUT": "bus"}),
    "33": ("C40256", {"VIN": "bus", "VOUT": "v33"}),
    "18": ("C2071859", {"VIN": "v33", "VOUT": "v18"}),
    "12": ("C116592", {"VIN": "bus", "VOUT": "v12"}),
}
# Input UVLO, current command limit (engineering hypotheses).
CONTROL = {"33": (3.5, .80), "18": (2.1, .25), "12": (4.0, .90)}
STOP_US = 5000
DRIVE = {
    "usb": [(0, 0), (250, 5), (750, 5), (770, 0), (1150, 0), (1200, 5),
            (3800, 5), (3820, 0), (4400, 0), (4650, 5)],
    "bat": [(0, 0), (250, 4.85), (3800, 4.85), (3820, 0), (4400, 0), (4650, 4.85)],
    # PWL conductances in S, all faults have finite slew and resistance.
    "child": [(0, 0), (1280, 0), (1285, .06), (1380, .06), (1385, 0)],
    "step": [(0, 0), (1450, 0), (1455, .12), (1700, .12), (1705, 0)],
    "local": [(0, 0), (1900, 0), (1910, 20), (2100, 20), (2110, 0)],
    "over": [(0, 0), (2500, 0), (2520, .6), (2700, .6), (2720, 0)],
    "short": [(0, 0), (3100, 0), (3110, 20), (3300, 20), (3310, 0)],
}


def bind(sdk, root):
    def query(command, *args):
        return json.loads(run([sdk, command, root, *args]), object_pairs_hook=unique)

    pin = query("check")["pin"]
    require(pin in (PIN, M27_PIN), "requires the exact R30/M26 or R30/M27 release")
    index, digest = read(root, "release/applications.json")
    require(digest == APPS_SHA and index["format"] == "pcbcraft.applications/1"
            and index["library_sha256"] == pin["library_sha256"], "application index mismatch")
    rl = query("spice", "C2683174")
    model = rl["model"]
    require(rl["pin"] == pin and rl["level"] == "L1" and rl["entry"]["review"]["status"] == "reviewed"
            and rl["entry"]["sha256"] == "87efda96785bf4908405f8388f6969dfd1460982f35a29a6f0c169e54385da1e"
            and model["basis"] == "estimated" and model["part_id"] == "C2683174"
            and model["data"]["file_sha256"] == RL_SHA
            and model["data"]["entry_point"] == "RL_C2683174", "M26 inductor mismatch")
    parts, stages, caps = {}, {}, {}
    for key, (part_id, nets) in STAGES.items():
        app, = [a for a in index["items"] if a["id"] == "typical-" + part_id.lower()]
        template = app["template"]
        require(app["part_id"] == part_id and app["revision"] == template["revision"] == 1
                and template["state"] == "reviewed" and template["id"] == app["id"]
                and template["format"] == "pcbcraft.application/1", "template mismatch")
        values = {}
        for p in template["parts"]:
            pid, ref, pins = p["part_id"], p["ref"], p["pins"]
            if pid not in parts:
                parts[pid] = query("inspect", pid)
            part = parts[pid]["part"]
            require(parts[pid]["pin"] == pin and part["mpn"] == p["mpn"] and part["part_id"] == pid
                    and part["pin_pads"] == {k: [k] for k in pins}, "part/pad mismatch " + pid)
            if ref == "U1":
                require(pid == part_id, "IC mismatch")
                continue
            n = parts[pid]["nominal"]
            value = n["value_si"]
            require(n["part_id"] == pid and n["symbol_pins"] == ["1", "2"]
                    and n["element"] == ("jumper" if pid == "C21189" else ref[0])
                    and n["basis"] == "nominal" and math.isfinite(value)
                    and (value > 0 or pid == "C21189" and value == 0), "invalid passive " + pid)
            values[ref] = value
            if ref.startswith("C") and pins["1"] in nets and pins["2"] == "GND":
                net = nets[pins["1"]]
                caps[net] = caps.get(net, 0.) + value
            if ref == "L1":
                require(pid == "C2683174" and pins == {"1": "SW", "2": "VOUT"},
                        "unexpected output filter")
        stages[key] = dict(id=app["id"], mpn=parts[part_id]["part"]["mpn"],
                           parameters={k: v["default"] for k, v in template["inputs"].items()},
                           passives_si=values)
    return dict(pin=pin, stages=stages, capacitance_f=caps, dcr_ohm=DCR, inductor_file_sha256=RL_SHA)


def parameters(binding, parallel=True):
    stages = binding["stages"]
    r = stages["12"]["passives_si"]
    top = sum(r[k] for k in ("R1", "R2", "R3"))
    bottom = r["R4"]
    # Parallel a second template R1 for fault headroom upstream of the fuse.
    mux_r = stages["mux"]["passives_si"]["R1"] / (2 if parallel else 1)
    fuse_r = stages["fuse"]["passives_si"]["R1"]
    require(stages["18"]["passives_si"]["R1"] == 0, "VSET jumper missing")
    rails = {}
    for key, (uvlo, limit) in CONTROL.items():
        node = STAGES[key][1]
        rated = stages[key]["parameters"]
        rails[key] = dict(output=node["VOUT"], source=node["VIN"], target_v=rated["vout"],
                          load_ohm=rated["vout"] / rated["iout"], uvlo_v=uvlo,
                          command_limit_a=limit, inductance_h=stages[key]["passives_si"]["L1"])
    return dict(rails=rails, parallel_ilim=parallel, mux_ilim_ohm=mux_r,
                mux_limit_a=65.2 / (mux_r / 1000) ** .861,
                fuse_limit_a=2000 / fuse_r + .04, fb_top_ohm=top, fb_bottom_ohm=bottom)


def deck(binding, params, step_us):
    lines = ["Coupled power tree - averaged system hypotheses only"]
    for key, schedule in DRIVE.items():
        pairs = " ".join(f"{time}u {value}" for time, value in schedule)
        lines.append(f"V{key} {key} 0 PWL({pairs})")
    for net, value in binding["capacitance_f"].items():
        lines.append(f"C{net} {net} 0 {value:.12g}")
    mux = params["mux_limit_a"]
    lines += [
        "Echoice choice 0 VALUE={LIMIT((V(usb,bat)+.29)/.02,0,1)}",
        "Rdelay choice sel 1k", "Cdelay sel 0 2n", "Rbus bus 0 1Meg",
        f"Gusb usb mux VALUE={{V(sel)*LIMIT(V(usb,mux)/.06,0,{mux})+MIN(V(usb,mux),0)*1u}}",
        f"Gbat bat mux VALUE={{(1-V(sel))*LIMIT(V(bat,mux)/.06,0,{mux})+MIN(V(bat,mux),0)*1u}}",
        f"Gfuse mux bus VALUE={{LIMIT(V(mux,bus)/.028,0,{params['fuse_limit_a']})}}",
        f"Rtop v12 fb {params['fb_top_ohm']}", f"Rbottom fb 0 {params['fb_bottom_ohm']}",
        "Gchild v18 0 VALUE={V(child)*V(v18)}",
        "Gstep v33 0 VALUE={V(step)*V(v33)}", "Glocal v12 0 VALUE={V(local)*V(v12)}",
        "Gover bus 0 VALUE={V(over)*V(bus)}", "Gshort bus 0 VALUE={V(short)*V(bus)}",
    ]
    for k, r in params["rails"].items():
        src, out = r["source"], r["output"]
        error = ".768-V(fb)" if k == "12" else f"{r['target_v']}-V({out})"
        # Sense actual inductor current. The ideal transformer reflects the
        # average current to the parent rail, including explicit input loss.
        cmd = f"LIMIT(20*({error}),0,{r['command_limit_a']})"
        duty = f"LIMIT((V({out})+3*({cmd}-V(i{k})))/MAX(.5,V({src})),0,.98)"
        lines += [
            f"Ed{k} d{k} 0 VALUE={{{duty}*LIMIT((V({src})-{r['uvlo_v']})/.1,0,1)}}",
            f"Esw{k} sw{k} 0 VALUE={{V({src})*V(d{k})}}",
            f"Gin{k} {src} 0 VALUE={{V(d{k})*(V(i{k})+.08*ABS(V(i{k})))}}",
            f"L{k} sw{k} a{k} {r['inductance_h']}",
            f"Vsense{k} a{k} b{k} 0", f"H{k} i{k} 0 Vsense{k} 1",
            f"Eblock{k} b{k} c{k} VALUE={{MIN(V(i{k}),0)*10000}}",
            f"Rdc{k} c{k} {out} {binding['dcr_ohm']}",
            f"Rload{k} {out} 0 {r['load_ohm']}",
        ]
    return "\n".join(lines + [f".tran {step_us}u {STOP_US}u", ".end", ""])


def solve(binary, netlist, step_us):
    voltages = [*DRIVE, "sel", "mux", "bus", "v33", "v18", "v12", "d33", "d18", "d12"]
    currents = ["Gusb", "Gbat", "Gfuse", "L33", "L18", "L12", "Gin33", "Gin18", "Gin12"]
    request = dict(netlist=netlist, voltages=voltages, currents=currents, integration="gear",
                   max_internal_step_s=step_us * 1e-6)
    raw = json.dumps(request, separators=(",", ":")).encode()
    check = native.invoke(binary, "check-trace", raw, 30)
    count = int(STOP_US / step_us) + 1
    native.verify_check(check, raw, count, 68)
    result = native.invoke(binary, "trace", raw, 180)
    require(result["format"] == "circuitcraft.trace/1" and result["check"] == check
            and set(result["voltages_v"]) == set(voltages)
            and set(result["currents_a"]) == set(currents), "wrong trace or probes")
    stats = native.diagnostics(check, result["diagnostics"], step_us * 1e-6)
    data = {"time_s": result["time_s"], **result["voltages_v"], **result["currents_a"]}
    require(all(len(row) == count and all(map(math.isfinite, row)) for row in data.values())
            and all(abs(t - k * step_us * 1e-6) < 1e-14 for k, t in enumerate(data["time_s"])),
            "invalid power tree trace")
    return data, dict(check=check, diagnostics=stats)


def energy(data, binding, params):
    """Integrate at the MUX inputs, excluding ideal drive and control rails."""
    dt = data["time_s"][1]
    sums = dict(input_j=0., loads_j=0., faults_j=0., mux_j=0., fuse_j=0., conversion_j=0.)
    peak_fuse_w = peak_residual = 0.
    rails = params["rails"]
    fb = params["fb_top_ohm"] + params["fb_bottom_ohm"]
    for j in range(len(data["time_s"])):
        x = {key: v[j] for key, v in data.items()}
        stored = sum(.5 * cap * x[k]**2 for k, cap in binding["capacitance_f"].items()
                     if k not in ("usb", "bat"))
        source = x["usb"] * x["Gusb"] + x["bat"] * x["Gbat"]
        mux = source - x["mux"] * (x["Gusb"] + x["Gbat"])
        fuse = (x["mux"] - x["bus"]) * x["Gfuse"]
        peak_fuse_w = max(peak_fuse_w, fuse)
        loads = x["bus"]**2 / 1e6 + x["v12"]**2 / fb
        loads += x["child"] * x["v18"]**2 + x["step"] * x["v33"]**2
        faults = x["local"] * x["v12"]**2 + (x["short"] + x["over"]) * x["bus"]**2
        conversion = 0.
        for k, r in rails.items():
            current, duty = x["L" + k], x["d" + k]
            require(-1e-6 <= duty <= .980001 and
                    abs(x["Gin" + k] - duty*(current + .08*abs(current))) < 1e-5,
                    "converter power reflection mismatch " + k)
            stored += .5 * r["inductance_h"] * current**2
            loads += x[r["output"]]**2 / r["load_ohm"]
            conversion += .08 * abs(current) * duty * x[r["source"]]
            conversion += current**2 * binding["dcr_ohm"] + 10000 * min(current, 0)**2
        watts = (source, loads, faults, mux, fuse, conversion)
        if j == 0:
            initial = stored
        else:
            for key, old, new in zip(sums, prior, watts):
                sums[key] += dt * .5 * (old + new)
        prior = watts
        delta = stored - initial
        residual = sums["input_j"] - sum(list(sums.values())[1:]) - delta
        peak_residual = max(peak_residual, abs(residual))
    require(sums["input_j"] > 0, "no energy drawn")
    return dict(**sums, stored_change_j=delta, residual_j=residual, peak_fuse_w=peak_fuse_w,
                max_cumulative_error_fraction=peak_residual / sums["input_j"])


def measure(data, binding, params):
    """Enforce sustained windows as well as points on the fast transitions."""
    per_us = round(1e-6 / data["time_s"][1])

    def window(node, start, stop):
        return data[node][start*per_us:stop*per_us+1]

    def mean(node, start, stop):
        values = window(node, start, stop)
        return sum(values) / len(values)

    def band(node, start, stop, lo, hi):
        values = window(node, start, stop)
        require(lo <= min(values) and max(values) <= hi,
                f"{node} outside [{lo:g}, {hi:g}] in {start}-{stop} us")

    for node, schedule in DRIVE.items():
        for (a, va), (b, vb) in zip(schedule, schedule[1:] + [(STOP_US, schedule[-1][1])]):
            values = window(node, a, b)
            require(all(abs(y-va-(vb-va)*i/(len(values)-1)) <= 1e-7 for i, y in enumerate(values)),
                    "unexpected stimulus " + node)

    targets = {r["output"]: r["target_v"] for r in params["rails"].values()}

    # Last tolerance violation + one sample, relative to the releasing edge.
    def settled(start, stop):
        end = start*per_us
        for node, target in targets.items():
            for j, value in enumerate(window(node, start, stop), start*per_us):
                if abs(value/target-1) > .05:
                    end = max(end, j+1)
        return end / per_us - start

    events = {"startup": (0, 700, 500), "branch_short": (2110, 2490, 150),
              "overload": (2720, 3090, 200), "bus_short": (3310, 3790, 250),
              "restart": (4400, 5000, 500)}
    recover = {k: settled(a, b) for k, (a, b, _) in events.items()}
    for key, (a, b, deadline) in events.items():
        require(recover[key] <= deadline, key + " recovery exceeded deadline")
        band("bus", a + deadline, b, 4.8, 5.1)
        band("Gusb", a + deadline, b, .30, .38)
    rated = {node: mean(node, 600, 700) for node in (*targets, "bus", "Gusb", "Gfuse", "L33", "Gin18")}
    minima = {}
    for label, start, stop in (("switch", 750, 1220), ("child_step", 1280, 1440),
                               ("parent_step", 1450, 1800), ("branch_short", 1900, 2110),
                               ("overload", 2500, 2700), ("bus_short", 3100, 3300),
                               ("dual_loss", 3800, 4400)):
        minima[label] = {k: min(window(k, start, stop)) for k in (*targets, "mux", "bus")}
    for node, target in targets.items():
        band(node, 0, STOP_US, -.01, 1.05*target)
        band(node, 0, 10, -.01, .01)
        band(node, 500, 1900 if node == "v12" else 2500, .95*target, 1.05*target)
        for a, b, fraction in ((2690, 2700, .85), (3290, 3300, .75), (4380, 4400, .30)):
            band(node, a, b, -.01, fraction*target)
    band("bus", 500, 2500, 4.75, 5.1)
    band("Gbat", 600, 700, -6e-6, 1e-6)
    band("Gusb", 800, 1140, -6e-6, 1e-6)
    band("Gbat", 800, 1140, .30, .40)
    band("Gbat", 1230, 1270, -6e-6, 1e-6)
    band("Gusb", 1230, 1270, .30, .38)

    def handover(node, start, stop):
        # Delay from the source ramp edge until the new path carries 0.25 A.
        transition = next((i for i, value in enumerate(window(node, start, stop))
                           if value >= .25), None)
        require(transition is not None, "no source handover " + node)
        return transition / per_us

    transfer = {"to_backup": handover("Gbat", 750, 800),
                "to_usb": handover("Gusb", 1150, 1230)}
    reverse = {}
    for key in ("Gusb", "Gbat"):
        band(key, 0, STOP_US, -6e-6, 1.001 * params["mux_limit_a"])
        values = window(key, 750, 1220)
        backflow = [max(0., -x) for x in values]
        reverse[key] = dict(peak_a=max(backflow), charge_c=data["time_s"][1]
                            * (sum(backflow) - .5 * (backflow[0] + backflow[-1])))
        require(reverse[key]["charge_c"] < 3e-9, "excess reverse charge " + key)

    child = {k: mean(k, 1320, 1370) - rated[k] for k in ("Gin18", "L33", "Gfuse")}
    require(.05 < child["Gin18"] < .08 and abs(child["Gin18"]-child["L33"]) < .003
            and .03 < child["Gfuse"] < .06, "1.8 V step did not propagate upstream")
    step_a = mean("Gfuse", 1550, 1690) - rated["Gfuse"]
    require(.23 < step_a < .34 and .010 < rated["v33"]-minima["parent_step"]["v33"] < .07,
            "3.3 V step did not load the bus")
    band("v12", 1950, 2090, .03, .06)
    band("L12", 1950, 2090, .8, .91)
    band("Gfuse", 1900, 2100, .2, .6)
    limit = params["fuse_limit_a"]
    band("Gfuse", 0, STOP_US, -1e-6, limit*1.001)
    band("Gfuse", 3110, 3150, .99*limit, 1.001*limit)
    if params["parallel_ilim"]:
        band("bus", 2650, 2700, 3., 3.3)
        band("bus", 3150, 3300, .08, .11)
        for a, b in ((2550, 2700), (3150, 3300)):
            band("Gfuse", a, b, .99*limit, 1.001*limit)
            band("mux", a, b, 4.75, 5.1)
    else:
        # With a single ILIM resistor the upstream path, not the eFuse,
        # limits sustained current once the intermediate capacitor drains.
        band("bus", 2650, 2700, 2.1, 2.5)
        band("bus", 3220, 3300, .05, .07)
        band("mux", 3220, 3300, .08, .11)
        for node in ("Gfuse", "Gusb"):
            band(node, 3220, 3300, .99*params["mux_limit_a"], 1.001*params["mux_limit_a"])
    balance = energy(data, binding, params)
    require(balance["max_cumulative_error_fraction"] <= .005, "power tree energy imbalance")
    return dict(rated=rated, minima_v=minima, recovery_us=recover, reverse=reverse,
                handover_us=transfer,
                child_step_delta_a=child, parent_step_delta_a=step_a,
                peak_fuse_a=max(data["Gfuse"]), sustained_short_a=mean("Gfuse", 3220, 3300),
                energy=balance)


def compare(coarse, fine):
    delta = {}
    for key in ("mux", "bus", "v33", "v18", "v12", "Gusb", "Gbat", "Gfuse"):
        require(len(coarse[key])*2-1 == len(fine[key]), "unmatched output grids")
        error = max(abs(a-b) for a, b in zip(coarse[key], fine[key][::2]))
        require(error < (.06 if key.startswith("G") else .01), "grid sensitivity " + key)
        delta[key] = error
    return delta


def simulate(args, binding, parallel):
    params = parameters(binding, parallel)
    prefix = "" if parallel else "reference-"
    runs, results = {}, []
    for label, step in (("coarse", .5), ("fine", .25)):
        netlist = deck(binding, params, step)
        data, receipt = solve(args.bin, netlist, step)
        results.append(data)
        (args.out / (prefix + label + ".cir")).write_text(netlist, encoding="ascii")
        csv_path = args.out / (prefix + label + ".csv")
        with csv_path.open("w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(data)
            writer.writerows(zip(*data.values()))
        runs[label] = dict(**receipt, metrics=measure(data, binding, params),
                           csv_sha256=sha256(csv_path.read_bytes()).hexdigest())
    return dict(parameters=params, runs=runs, max_grid_deltas=compare(*results))


def audit(args):
    binaries = {k: sha256(getattr(args, k).read_bytes()).hexdigest() for k in ("bin", "sdk")}
    binding = bind(args.sdk, args.library)
    reference = simulate(args, binding, False)
    variant = simulate(args, binding, True)
    before = reference["runs"]["fine"]["metrics"]
    after = variant["runs"]["fine"]["metrics"]
    require(before["recovery_us"]["bus_short"] > after["recovery_us"]["bus_short"] + 30
            and before["energy"]["fuse_j"] < after["energy"]["fuse_j"]
            and before["energy"]["mux_j"] > after["energy"]["mux_j"],
            "expected fault dissipation to shift downstream")
    require(binding == bind(args.sdk, args.library), "release changed during simulation")
    for key, digest in binaries.items():
        require(sha256(getattr(args, key).read_bytes()).hexdigest() == digest,
                "binary changed during simulation")
    return dict(format="circuitcraft.power-tree/1", status="PASS", scope="averaged_system",
                vendor_models_verified=0, templates_verified=0, measured_hardware=False,
                applications_sha256=APPS_SHA, pin=binding["pin"], binaries=binaries, binding=binding,
                drive_us=DRIVE, reference=reference, **variant)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("bin", "sdk", "library", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    try:
        require(not args.out.is_symlink(), "output directory must not be a symlink")
        for key, value in vars(args).items():
            setattr(args, key, value.resolve(strict=key != "out"))
        require(not args.out.exists() and not args.out.is_relative_to(args.library)
                and not args.out.is_relative_to(Path(__file__).resolve().parents[1])
                and not any((p / ".git").exists() for p in args.out.parents),
                "use a new private results directory outside repositories")
        args.out.mkdir(mode=0o700)
        report = audit(args)
        (args.out / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        parser.error(str(error) if type(error) is ValueError else type(error).__name__)
    result = report["runs"]["fine"]["metrics"]
    print(json.dumps(dict(status=report["status"], scope=report["scope"], rated=result["rated"],
                          recovery_us=result["recovery_us"], peak_fuse_a=result["peak_fuse_a"])))


if __name__ == "__main__":
    main()
