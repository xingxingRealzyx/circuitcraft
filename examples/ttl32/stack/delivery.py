"""Cross-check the film and native design, then prepare a local engineering archive."""

import argparse
import csv
import json
from collections import Counter
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile
from pour import require, sha, save, summarize

RESULTS = Path(__file__).resolve().parents[1] / "results"
ROOT = RESULTS / "idc"
RUN = RESULTS / "led-quick12"
FILM = RESULTS / "idc-film"


def read(f):
    return json.loads(f.read_bytes())


def rows(f):
    with f.open(newline="") as source:
        return list(csv.DictReader(source))


def table(f, data):
    with f.open("w", newline="") as target:
        w = csv.DictWriter(target, list(data[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(data)


def check():
    native = ROOT / "connected"
    links = ROOT / "interconnect"
    poured = ROOT / "poured"
    layout = read(ROOT / "layout.json")
    report = read(links / "review.json")
    audit = read(native / "pin-audit.json")
    boards = {c["id"]: c for c in layout["boards"]}
    info = summarize(poured)
    require(not info["pending"], "Not all PCB checks are finished")
    require(audit["match"] and report["logical_splice_continuity_passed"], "unverified pinout")
    require(report["pad_source"] == "installed library", "preview part")
    expected = read(native / "inputs.json")
    for path in (
        RUN / "board.json",
        ROOT / "layout.json",
        links / "placements.csv",
        links / "pinout.csv",
    ):
        require(sha(path) == expected[path.name], f"{path.name} changed")
    scene = read(FILM / "scene.json")
    require(sha(FILM / "TTL32-74.mp4") == read(FILM / "video-74.json")["sha256"], "changed MP4")
    require(
        scene["layout_sha256"] == sha(ROOT / "layout.json")
        and scene["harness_sha256"] == sha(links / "exits.json"),
        "stale film",
    )
    source = {r["board"]: r for r in scene["sources"]}
    pins = {r["board"]: r for r in audit["boards"]}
    require(
        boards.keys() == source.keys() == pins.keys() == info["boards"].keys(), "board set mismatch"
    )
    refs = {r["ref"]: r["board"] for r in rows(links / "placements.csv")}
    wires = {(r["ref"], r["pin"]): r for r in rows(links / "wiremap.csv")}
    require(len(wires) == len(refs) * 50, "ribbon count")
    for row in rows(links / "pinout.csv"):
        lead = wires[row["ref"], row["pin"]]
        require(
            lead["board"] == refs[row["ref"]] == row["board"] and lead["net"] == row["net"],
            "wrong wire",
        )
    dev = Counter()
    parts = Counter()
    led_map = {r["output"]: r for r in rows(RUN / "led-map.csv")}
    pre = {r["board"]: r for r in read(native / "validation.json")}
    results = []
    remaining = []
    complete = {}
    checked_lamps = []
    for key, card in boards.items():
        after = info["boards"][key]
        folder = poured / key
        pin = pins[key]
        route = read(folder / "routes.json")
        require(
            route["source_sha256"] == pin["pcb_sha256"] == sha(native / key / (key + ".PcbDoc")),
            key + " pad audit",
        )
        require(
            route["routed_sha256"]
            == after["source_sha256"]
            == source[key]["pcb_sha256"]
            == sha(ROOT / "routed" / key / (key + ".PcbDoc")),
            key + " route audit",
        )
        require(
            sha(folder / (key + ".SchDoc")) == pin["schematic_sha256"] == source[key]["sch_sha256"],
            key + " schematic",
        )
        require(read(native / key / "sheet.erc.json")["valid"], key + " ERC")
        parts.update(read(native / key / "parts.audit.json")["counts"])
        dev.update(route["objects"])
        con = read(folder / "connectivity.json")
        drc = read(folder / "drc.json")
        require(
            con["complete"] and con["revision"] == drc["revision"] == after["revision"],
            key + " version mismatch",
        )
        require(
            len(con["airwires"]) == after["unconnected_count"] == drc["unconnected_count"],
            key + " incomplete report",
        )
        require(
            Counter(i["code"] for i in drc["diagnostics"]) == after["codes"], key + " DRC mismatch"
        )
        nets = {n["name"]: n["component_count"] == 1 for n in con["nets"]}
        for net, joined in nets.items():
            complete[key, net] = joined
        for wire in con["airwires"]:
            rec = dict(board=key, net=wire["net"])
            for end in ("from", "to"):
                x = wire[end]
                rec.update(
                    {
                        end + "_layer": x["layer"],
                        end + "_x_mm": x["x"] / 1e6,
                        end + "_y_mm": x["y"] / 1e6,
                        end + "_id": x["object_id"],
                    }
                )
            remaining.append(rec)
        n = 0
        for output, led in led_map.items():
            if output not in nets:
                continue
            ok = nets[output] and nets[led["anode"]] and nets["GND"]
            checked_lamps.append(dict(board=key, **led, output_to_led_return=ok))
            n += int(ok)
        results.append(
            dict(
                board=key,
                role=card["name"],
                parts=pre[key]["parts"],
                headers=sum(b == key for b in refs.values()),
                led_outputs=n,
                tracks=after["tracks"],
                vias=after["vias"],
                pre_route_open=pre[key]["unconnected"],
                open=after["unconnected_count"],
                warnings=after["warnings"],
                rails=after["power_nets_joined"],
            )
        )
    require(len(checked_lamps) == len(led_map) == 1344, "LED inventory mismatch")
    require(
        dev["footprint"] == parts["baseline"]
        and not any(parts[n] for n in ("changed", "unknown", "unbound")),
        "part audit",
    )
    cross = []
    for line in rows(links / "nets.csv"):
        bad = [bid for bid in line["boards"].split() if not complete[bid, line["net"]]]
        cross.append(dict(**line, open_on_boards=" ".join(bad), local_copper_complete=not bad))
    require(len(cross) == report["networks"], "missing signals")
    table(ROOT / "boards.csv", results)
    table(ROOT / "open.csv", remaining)
    table(ROOT / "led-outputs.csv", checked_lamps)
    table(ROOT / "interboard-check.csv", cross)
    save(poured / "summary.json", info)
    count = lambda key: sum(b[key] for b in results)
    n_led = count("led_outputs")
    n_closed = sum(x["local_copper_complete"] for x in cross)
    planes = len(info["power_nets_joined"])
    others = ", ".join(f"{k} × {v}" for k, v in info["codes"].items() if k != "UNROUTED") or "无"
    summary = f"""# TTL32 · 牛角座与灰排线版

**工程尚未布通，请勿投板。** 本地设计包含私有器件库快照，仅供内部复核。打开各板目录中的 `project.json` 可以编辑 PCBCraft 原理图和 PCB。

- 两摞各 15 张 100 × 100 mm 四层板，中心距 32 mm。板号 B01–B15 在左，B16–B30 在右，均从上至下。
- {dev["footprint"]:,} 件匹配正式库 R17，含 {len(refs)} 只星坤 C5147213。{audit["totals"]["terminals"]:,} 个器件端子核对通过，原理图 ERC 零报错。库匹配不能代替生产审查。
- 实际外层铜线 {dev["track"]:,} 段，通孔过孔 {dev["via"]:,} 个。{planes}/30 块板的内层地与供电网络均连通，电源地过孔接触 {info["contacted_vias"]:,}/{info["same_net_vias"]:,}。这项检查不覆盖整机电源分配。
- 原生检查的板内未连接数从 {count("pre_route_open"):,} 降至 **{len(remaining):,}**。其余 DRC 诊断为 {others}。逐项见 [飞线及坐标](open.csv) 和各板 `drc.json`。
- {n_led:,}/1,344 条指示灯输出从驱动端经电阻、灯和回地的局部连接完整。此项未验证驱动器输入和时钟。
- {len(cross):,} 条跨板信号的线束端点分配通过，其中 {n_closed:,} 条在各自涉及的板上都完成本地铜连接。见 [逐网核对](interboard-check.csv)。线束需 {report["joints"]:,} 个两线或三线接点，{report["jumpers"]:,} 段续接线。
- 装配采用单母头 50 芯灰排线，另一端分线接合。插合深度、弯折、分线后长度、护套空间、接合工艺和信号质量均待验证。供电和地按独立母排规划。详见 [连接器](interconnect/placements.csv)、[每芯去向](interconnect/wiremap.csv)、[接合点](interconnect/joints.csv)、[线槽估算](interconnect/raceways.csv)。
- 影片使用原生板文件的焊盘、走线和过孔，封装外观、插合动作和护套为三维示意。板内检查确认铺铜前后全部非铺铜对象不变。LED 和显像管内容复用了早先的逻辑网表运行及外接串口终端回放，未对这套板实测启动，也未重新仿真。

|板号|器件|简牛|灯输出接通|铜线段|过孔|未连接|警告|
|---|---:|---:|---:|---:|---:|---:|---:|
"""
    for r in results:
        summary += f"|[{r['board']}](poured/{r['board']}/project.json)|{r['parts']}|{r['headers']}|{r['led_outputs']}|{r['tracks']}|{r['vias']}|{r['open']}|{r['warnings']}|\n"
    (ROOT / "REVIEW.md").write_text(summary)
    print(summary.split("|板号")[0])


def archive():
    out = ROOT / "TTL32-IDC.zip"
    temp = out.with_suffix(".tmp")
    files = [
        ROOT / n
        for n in (
            "REVIEW.md",
            "boards.csv",
            "open.csv",
            "led-outputs.csv",
            "interboard-check.csv",
            "layout.json",
            "assembly-check.json",
            "assembly-clearance.json",
            "interboard.csv",
            "split.json",
            "connected/pin-audit.json",
            "connected/inputs.json",
            "connected/connector-pads.csv",
            "poured/summary.json",
        )
    ]
    files += sorted((ROOT / "interconnect").glob("*.csv")) + sorted(
        (ROOT / "interconnect").glob("*.json")
    )
    for item in read(ROOT / "layout.json")["boards"]:
        name = item["id"]
        files += sorted((ROOT / "poured" / name).glob("*"))
        files += [ROOT / "connected" / name / n for n in ("sheet.erc.json", "parts.audit.json")]
    with ZipFile(temp, "w", ZIP_DEFLATED, compresslevel=2) as archive:
        for f in files:
            archive.write(f, "TTL32-IDC/" + str(f.relative_to(ROOT)))
        for n in ["scene.json", "video-74.json"]:
            archive.write(FILM / n, "TTL32-IDC/film/" + n)
    with ZipFile(temp) as archive:
        require(archive.testzip() is None, "archive CRC check failed")
        names = set(archive.namelist())
        require(
            sum(n.endswith(".PcbDoc") for n in names)
            == sum(n.endswith(".SchDoc") for n in names)
            == 30,
            "missing board files",
        )
    temp.replace(out)
    print(out, out.stat().st_size, sha(out))


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--zip", action="store_true")
    args = a.parse_args()
    check()
    if args.zip:
        archive()
