"""Static package, connectivity and load checks for a complete TTL32 HC board.

Pin loads are counts, not capacitance or timing limits. Distinct output-enable
nets require the four-state simulator to check actual bus handovers.
"""

import hashlib
import json
from collections import Counter, defaultdict

from check74 import FAST_LOGIC, HC74, MODELS, check, fast_models, pin_function

RAILS = {"GND": 0, "VCC": 1}
INPUTS = {"CLK", "RESET_N"}
FANOUT_WARNING = 100
# Kinghelm, https://item.szlcsc.com/3175190.html. Contacts 1..6 from
# left to right (top view). Signal assignment belongs to this board.
CONNECTORS = {
    "1x6": {
        "part_id": "C2905416",
        "mpn": "KH-2.54FH-1X6P-H8.5",
        "footprint": "HDR-TH_6P-P2.54-V-F",
    },
}


def header(rx=False, onboard=False):
    """A board with its own oscillator uses the host clock pin as another return."""
    return {
        **CONNECTORS["1x6"],
        "ref": "J1",
        "model": "1x6",
        "section": "interface",
        "pins": {
            "1": "VCC",
            "2": "GND",
            "3": "GND" if onboard else "CLK",
            "4": "RESET_N",
            "5": "TX",
            "6": "RX" if rx else "GND",
        },
    }


def status_header():
    nets = ["GND", "RX_READY", "TX_BUSY", "POWER_OFF", "REBOOT", "FAULT"]
    return dict(header(), ref="J2", pins={str(i): n for i, n in enumerate(nets, 1)})


def _catalog(board):
    def verified(path, key):
        raw = path.read_bytes()
        check(board.get(key) == hashlib.sha256(raw).hexdigest(), f"{key} mismatch")
        return json.loads(raw)

    catalog = verified(MODELS, "parts_sha256")
    if any(c["model"] == "74HC74" for c in board["chips"]):
        catalog["models"]["74HC74"] = verified(HC74, "hc74_sha256")
    if "storage_sha256" in board:
        from hc_storage import STORAGE

        catalog["models"].update(verified(STORAGE, "storage_sha256")["models"])
    if "clock" in board or any(c["model"] in ("OSC", "74HCT244") for c in board["chips"]):
        from hc_clock import CLOCK

        catalog["models"].update(verified(CLOCK, "clock_sha256")["models"])
    catalog["models"].update(fast_models(board))
    return catalog


def _when(*conditions):
    """Return the required control levels, or None for a disabled path."""
    levels = {}
    for net, level in conditions:
        if RAILS.get(net, levels.get(net, level)) != level:
            return None
        if net not in RAILS:
            levels[net] = level
    return frozenset(levels.items())


def _terminals(chip, sinks, sources):
    ref, model, pins = chip["ref"], chip["model"], chip["pins"]
    if model in ("FLASH512K", "SRAM512K"):
        inputs = [f"A{i}" for i in range(19)] + ["/CE", "/OE", "/WE"]
        outputs = [f"DQ{i}" for i in range(8)]
    else:
        inputs, outputs, _ = pin_function(model, ref)
    check(set(inputs + outputs).union(RAILS) == pins.keys(), f"{ref} terminal mismatch")

    def connect(collection, pin, condition):
        if condition is not None:
            collection[pins[pin]].append((f"{ref}.{pin}", condition))

    if model in ("FLASH512K", "SRAM512K"):
        for pin in inputs:
            connect(sinks, pin, _when())
        if model == "FLASH512K":
            check(pins["/WE"] == "VCC", f"{ref} boot flash must be write protected")
        for pin in outputs:
            connect(sources, pin, _when((pins["/CE"], 0), (pins["/OE"], 0), (pins["/WE"], 1)))
            if model == "SRAM512K":
                connect(sinks, pin, _when((pins["/CE"], 0), (pins["/WE"], 0)))
        return
    if model in ("74HC245", "74HCT245"):
        for pin in ("DIR", "/OE"):
            connect(sinks, pin, _when())
        # A 245 cannot provide the data it needs to receive on the same pin.
        # Account for direction on both sides even when DIR is not tied.
        for direction, rx, tx in ((1, "A", "B"), (0, "B", "A")):
            active = _when((pins["/OE"], 0), (pins["DIR"], direction))
            for lane in range(1, 9):
                connect(sinks, rx + str(lane), active)
                connect(sources, tx + str(lane), active)
        return

    for pin in inputs:
        connect(sinks, pin, _when())
    enabled = _when()
    if model == "74HC574":
        enabled = _when((pins["/OE"], 0))
    if model == "OSC":
        enabled = _when((pins["OE"], 1))
    for lane, pin in enumerate(outputs):
        if FAST_LOGIC.get(model, model) == "74HCT244":
            enabled = _when((pins[f"/OE{1 + lane // 4}"], 0))
        connect(sources, pin, enabled)


def _connections(sinks, sources, pulls, inputs, outputs):
    for net, drivers in sources.items():
        check(net not in RAILS and net not in inputs, f"output drives {net} at {drivers[0][0]}")
        if len(drivers) < 2:
            continue
        check(net in pulls, f"multiple drivers without bus bias on {net}")
        # A subset means the more restricted driver always enables both.
        # This catches shorted outputs even on a correctly biased bus.
        for i, (pin, active) in enumerate(drivers):
            for other, condition in drivers[:i]:
                check(
                    not (active <= condition or condition <= active),
                    f"co-enabled drivers on {net}: {pin}, {other}",
                )
    for net, loads in sinks.items():
        if net in RAILS or net in inputs:
            continue
        producers = sources.get(net, ())
        for pin, receive in loads:
            check(
                any(_when(*receive, *drive) is not None for _, drive in producers),
                f"floating input {pin} on {net}",
            )
    for net in sorted(inputs):
        check(net in sinks, f"unused external input {net}")
    for net in sorted(outputs):
        check(net in sources and not net.startswith("NC_"), f"undriven output {net}")
    for net in sorted(pulls):
        check(net in sinks or net in sources, f"disconnected pull-down on {net}")


def audit(board):
    """Validate a Circuit.finish dictionary and return a JSON-safe static report."""
    catalog = _catalog(board)
    ports = board["ports"]
    inputs = set(ports["inputs"])
    onboard = "clock" in board
    expansion = bool(board.get("expansion"))
    if expansion:
        import hc_io

        hc_io.check_ports(board)
    required = {"RESET_N"} if onboard else INPUTS
    check(
        required <= inputs <= required | {"RX"} | (set(hc_io.INPUTS) if expansion else set())
        and len(inputs) == len(ports["inputs"])
        and (expansion or not ports["inout"]),
        "only RESET_N and optional RX may drive the onboard clock board"
        if onboard
        else "only CLK, RESET_N and optional RX may drive the board",
    )
    outputs = set(ports["outputs"])
    refs, bypass, pulls = set(), set(), set()
    terminals = Counter()
    sources, sinks = defaultdict(list), defaultdict(list)
    bom = {}

    def part(item, library):
        ref, model, pins = item["ref"], item["model"], item["pins"]
        check(ref and ref not in refs, f"invalid or duplicate reference {ref}")
        refs.add(ref)
        check(model in library, f"{ref} unknown part {model}")
        expected = library[model]
        identity = {k: expected[k] for k in ("part_id", "mpn", "footprint")}
        check(all(item.get(k) == v for k, v in identity.items()), f"{ref} part mismatch")
        check(
            all(isinstance(n, str) and n.strip() == n and n for n in pins.values()),
            f"{ref} invalid net name",
        )
        terminals.update(pins.values())
        if model not in bom:
            bom[model] = dict(identity, quantity=0)
        bom[model]["quantity"] += 1
        return ref, pins, expected

    for chip in board["chips"]:
        if chip["model"] == "OSC":
            check(onboard, "oscillator without onboard clock configuration")
        ref, pins, expected = part(chip, catalog["models"])
        check(
            chip["physical"] == expected["pins"] and pins.keys() == set(expected["pins"]),
            f"{ref} pin mismatch",
        )
        check(all(pins[rail] == rail for rail in RAILS), f"{ref} bad supply")
        _terminals(chip, sinks, sources)
    chips = refs.copy()
    ic_pins = sum(terminals.values())
    if "leds" in board:
        import hc_led

        catalog["passives"]["KT-0603R"] = hc_led.LED
    for item in board["passives"]:
        ref, pins, _ = part(item, catalog["passives"])
        if "leds" in board and item["section"] == hc_led.SECTION:
            continue
        check(pins.keys() == {"1", "2"} and pins["2"] == "GND", f"{ref} passive wiring")
        if item["section"] == "bypass":
            near = item.get("near")
            check(
                item["model"] == "100nF"
                and pins["1"] == "VCC"
                and near in chips
                and near not in bypass,
                f"{ref} invalid bypass for {near}",
            )
            bypass.add(near)
        else:
            net = pins["1"]
            check(
                item["section"] == "weak_low"
                and item["model"] == "10k"
                and net not in RAILS
                and net not in pulls,
                f"{ref} invalid pull-down",
            )
            pulls.add(net)
    check(bypass == chips, f"missing bypass for {sorted(chips - bypass)}")
    connectors = board.get("connectors", [])
    for item in connectors:
        ref, pins, _ = part(item, CONNECTORS)
        if expansion and ref not in ("J1", "J2"):
            check(
                set(pins.values()) <= inputs | outputs | set(ports["inout"]) | set(RAILS),
                f"{ref} non-port",
            )
        elif ref == "J2" and "flash" in board:
            check(
                pins == status_header()["pins"] and set(pins.values()) <= outputs | {"GND"},
                "J2 status header mismatch",
            )
        else:
            check(
                ref == "J1" and pins == header("RX" in inputs, onboard)["pins"],
                f"{ref} header mismatch",
            )
        check("TX" in outputs, "J1 requires TX output")
    if "flash" in board:
        check(
            len(connectors) == 2 + (len(hc_io.headers()) if expansion else 0),
            "missing memory-board header",
        )
    if expansion:
        check(set(hc_io.GPIO) <= pulls, "missing GPIO pull-down")
        for pad in hc_io.GPIO:
            check(
                len(sources[pad]) == 1 and sources[pad][0][1] and sinks[pad], f"invalid GPIO {pad}"
            )
        outputs.update(hc_io.GPIO)
    if "leds" in board:
        panel = hc_led.verify(board, terminals)
        for row in board["leds"]["rows"]:
            outputs.update(row["nets"])
    _connections(sinks, sources, pulls, inputs, outputs)
    for net, count in terminals.items():
        if net.startswith("NC_"):
            check(count == 1 and net not in sinks, f"invalid no-connect {net}")

    # Count physical receiving pins, not distinct ICs or combinational arcs.
    loads = {n: len(pins) for n, pins in sinks.items() if n not in RAILS}
    # Account for both halves of the former datapath/controller boundary.
    interface = []
    packages = {chip["ref"]: chip for chip in board["chips"]}
    if "fast74_sha256" in board:
        from hc_fast import verify_distribution

        verify_distribution(packages, loads, leds="leds" in board)
    for group in ("datapath_inputs", "opcode_outputs"):
        for net in board.get(group, []):
            drivers = sources.get(net, ())
            check(
                len(drivers) == 1 and not drivers[0][1] and loads.get(net),
                f"{net} requires one permanent driver and at least one receiver",
            )
            ref, pin = drivers[0][0].split(".")
            package = packages[ref]
            interface.append(
                {
                    "group": group,
                    "net": net,
                    "driver": ref,
                    "mpn": package["mpn"],
                    "pin": package["physical"].index(pin) + 1,
                    "terminal": pin,
                    "receivers": loads[net],
                }
            )
    ranked = sorted(loads, key=lambda n: (-loads[n], n))
    report = {
        "chips": len(chips),
        "interface": interface,
        "passives": len(board["passives"]),
        "connectors": len(connectors),
        "pins": sum(terminals.values()),
        "ic_pins": ic_pins,
        "nets": sum(not n.startswith("NC_") for n in terminals),
        "shared_nets": sum(len(pins) > 1 for pins in sources.values()),
        "unloaded_outputs": sorted(
            n for n in sources.keys() - sinks.keys() - outputs if not n.startswith("NC_")
        ),
        "fanout": {
            "max": loads[ranked[0]],
            "net": ranked[0],
            "top": [{"net": n, "fanout": loads[n]} for n in ranked[:10]],
            "histogram": {str(k): v for k, v in sorted(Counter(loads.values()).items())},
            "warning_threshold": FANOUT_WARNING,
        },
        "warnings": [
            {"kind": "high_fanout", "net": n, "fanout": loads[n]}
            for n in ranked
            if loads[n] >= FANOUT_WARNING
        ],
        "bom": dict(sorted(bom.items())),
    }
    if "leds" in board:
        report["leds"] = panel
    if onboard:
        from hc_clock import verify_clock

        detail = verify_clock(board)
        if detail is not None:
            report["clock"] = detail
    return report
