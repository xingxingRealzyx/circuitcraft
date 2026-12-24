#!/usr/bin/env python3
"""Assemble the audited four-layer TTL32 projects and their matched IDC pin tables."""

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path

if __package__:
    from . import package_routes as pkg
else:
    import package_routes as pkg

ROOT = Path(__file__).resolve().parents[1] / "results/idc4"
NAME = "TTL32-IDC-4L"
require = pkg.require


def add_bytes(files, name, data):
    files[name] = data, hashlib.sha256(data).hexdigest()


def part_map(old, current):
    """Trace every original device, including passive parts and the LED rows."""
    require(old["source_sha256"] == current["source_sha256"], "Unrelated circuit revisions")

    def components(design):
        entries = {}
        for card in design["boards"]:
            for item in card["parts"]:
                ref = item["ref"]
                require(ref not in entries, f"Duplicate reference {ref}")
                entries[ref] = card["id"], item
        return entries

    previous = components(old)
    latest = components(current)
    require(previous.keys() == latest.keys(), "Changed circuit reference inventory")
    table = io.StringIO(newline="")
    rows = csv.writer(table, lineterminator="\n")
    rows.writerow(
        [
            "reference",
            "model",
            "section",
            "previous_board",
            "board",
            "side",
            "x_mm",
            "y_mm",
            "rotation_deg",
            "project",
        ]
    )
    for ref, (bid, part) in latest.items():
        old_id, old_part = previous[ref]
        require(all(old_part[k] == part[k] for k in ("model", "section")), f"Changed part {ref}")
        rows.writerow(
            [
                ref,
                part["model"],
                part["section"],
                old_id,
                bid,
                part["side"],
                part["x"],
                part["y"],
                part["rotation"],
                f"final/{bid}/project.json",
            ]
        )
    return table.getvalue().encode()


def sources(root, files):
    def read(name, expected=None):
        return pkg.inventory(files, root / name, name, expected)

    partition = json.loads(read("partition-audit.json"))
    links = json.loads(read("interconnect/review.json"))
    layout = json.loads(read("layout.json", links["layout_sha256"]))
    read("interboard.csv", links["interboard_sha256"])
    pin_audit = json.loads(read("connected/pin-audit.json"))
    original = json.loads(read("connected/native-audit.json"))
    read("connected/inputs.json", original["reports"]["inputs.json"])
    require(
        files["connected/pin-audit.json"][1] == original["reports"]["pin-audit.json"],
        "Stale pin audit",
    )
    previous = json.loads((root.parent / "idc/layout.json").read_bytes())
    require(len(previous["boards"]) == 30, "Expected the original 30-card layout")
    add_bytes(files, "part-map.csv", part_map(previous, layout))
    boards = tuple(row["id"] for row in layout["boards"])
    count = len(boards)
    require(
        boards == tuple(f"B{i + 1:02}" for i in range(count))
        and count == partition["board_count"] == links["boards"] == original["boards"]
        and original["documents"] == 2 * count
        and original["requirements"] == "required"
        and not original["erc"]
        and original["pin_audit"] == pin_audit["totals"]
        and original["stackup_layers"] == 4
        and layout["layers"] == ["signal", "GND", "VCC", "signal"]
        and layout["width_mm"] == layout["height_mm"] == 100
        and layout["thickness_mm"] == 1.6
        and layout["source_sha256"] == partition["source_sha256"]
        and links["layout_sha256"] == partition["layout_sha256"]
        and links["interboard_sha256"] == partition["interboard_sha256"]
        and partition["device_count"] == 9788,
        "Board series or frozen input mismatch",
    )
    require(
        links["pin_assignment_passed"]
        and links["logical_splice_continuity_passed"]
        and links["networks"] == partition["signal_nets"]
        and links["signal_terminals"] == partition["signal_terminals"]
        and links["contacts_per_pair"] == 50
        and set(pkg.CABLE_TABLES + ("towers", "pin_costs")) <= links["csv_sha256"].keys(),
        "Unverified cable set",
    )
    for key, expected in links["csv_sha256"].items():
        require(key.isidentifier(), "Unexpected table name")
        read(f"interconnect/{key}.csv", expected)
    exits = json.loads(read("interconnect/exits.json"))
    cables = {r["cable"]: r for r in pkg.as_csv(files["interconnect/cables.csv"][0])}
    require(
        len(cables) == len(exits["cables"]) == links["fitted_pairs"]
        and {x["cable"] for x in exits["cables"]} == cables.keys(),
        "Incomplete cable exits",
    )
    for row in exits["cables"]:
        line = cables[row["cable"]]
        require(
            all(str(row[k]) == line[k] for k in line) and len(row["points"]) >= 2, "Cable mismatch"
        )
    read("raceway-options.csv")
    towers = list(pkg.as_csv(files["interconnect/towers.csv"][0]))
    require(
        tuple(t["board"] for t in towers) == boards
        and len({(t["tower"], t["level"]) for t in towers}) == count,
        "Inconsistent tower placement",
    )
    return boards, links, pin_audit, original, towers


def verify_source(bid, record, files):
    def body(name):
        return files[f"final/{bid}/{name}"]

    route = json.loads(body("routes.json")[0])
    require(
        route["source_sha256"] == record["pcb_sha256"]
        and route["plan_sha256"] == record["plan_sha256"]
        and body(bid + ".SchDoc")[1] == record["schematic_sha256"]
        and all(
            body(k)[1] == record["files"][k]
            for k in ("sheet.erc.json", "plan.json", "requirements.json", "project.json")
        ),
        f"{bid} project differs from audited input",
    )


def assemble(root=ROOT):
    files = {}
    boards, links, pins, original, towers = sources(root, files)
    final = root / "final"
    report = pkg.inspect_audit(final, files, boards, links, pins)
    contacts = pkg.inspect_geometry(final, files, report)
    require(
        report["fixed_four_layer"]
        and files["final/route-geometry.json"][1] == report["geometry_sha256"],
        "Stale geometry report",
    )
    for name in (
        "connected/inputs.json",
        "connected/pin-audit.json",
        "interconnect/review.json",
        "interboard.csv",
    ):
        require(
            files[name][1] == report["inputs_sha256"][Path(name).name],
            f"Audit input changed: {name}",
        )
    cards = {v["id"]: v for v in json.loads(files["layout.json"][0])["boards"]}
    opened = json.loads(
        pkg.inventory(files, final / "project-open.json", "final/project-open.json")
    )["projects"]
    require(tuple(row["board"] for row in opened) == boards, "Missing project-open verification")
    originals = {b["board"]: b for b in original["projects"]}
    rows = {row["board"]: row for row in report["boards"]}
    table = io.StringIO(newline="")
    out = csv.writer(table, lineterminator="\n")
    out.writerow([*towers[0], "section", "led_rows", "idc50", "layers", "project"])
    for placement, native in zip(towers, opened):
        bid = placement["board"]
        row = rows[bid]
        layers = pkg.check_board(final, row, files, boards, True)
        verify_source(bid, originals[bid], files)
        require(
            native["stackup"]["layer_count"] == 4
            and native["stackup"]["revision"] == row["reported_revision"]
            and native["counts"]["track"] == row["tracks"]
            and native["counts"]["via"] == row["vias"]
            and native["design_id"] == json.loads(files[f"final/{bid}/project.json"][0])["active"]
            and native["sha256"]
            == {
                n: files[f"final/{bid}/{n}"][1]
                for n in ("project.json", bid + ".PcbDoc", bid + ".SchDoc")
            },
            f"{bid} project re-open report changed",
        )
        out.writerow(
            [
                *placement.values(),
                cards[bid]["name"],
                " ".join(r["name"] for r in cards[bid]["led_rows"]),
                row["headers"],
                layers,
                f"final/{bid}/project.json",
            ]
        )
    add_bytes(files, "assembly.csv", table.getvalue().encode())
    add_bytes(files, "final/ROUTED.md", pkg.index(report, contacts, files))
    totals = report["totals"]
    groups = len({p["tower"] for p in towers})
    readme = f"""# TTL32 · 四层板原生工程

解压后从 [逐板验收与工程索引](final/ROUTED.md) 选择板号，用 PCBCraft 打开对应的 .PcbDoc 和 .SchDoc。命令行可执行 `pcb project open --path final/B43` 校验工程目录和活动页。`project.json` 为工程清单。每块板都有原理图、PCB、冻结要求和原生检查结果。板号属于本次重新分板，从旧版 30 张板查找器件时请使用[位号对照表](part-map.csv)。影片保留旧版装配。

- {len(boards)} 张 100 × 100 × 1.6 mm 四层板，按 {groups} 组列出[安装位置](assembly.csv)。顶底走信号并铺地，内一层地，内二层电源。保留 0.175 mm 信号线、0.25 mm 电源地引线、0.15 mm 最小间距和 0.45/0.20 mm 通孔过孔。
- 原网表 9,788 个器件与 {totals["headers"]} 个 50 针牛角座的端子均已核对。{totals["intentional_nc"]:,} 个备用端子有显式不连接标记。[原理图输入审查](connected/native-audit.json) 中的未布线计数属于布线前。最终板内连通性和 DRC 见[重开结果](final/route-audit.json)。
- 对照 [针脚表](interconnect/pinout.csv)、[逐芯连接](interconnect/wiremap.csv)、[接点](interconnect/joints.csv) 和[跳线](interconnect/jumpers.csv) 复核 {totals["cross_board_joined"]:,} 个跨板信号。每个 IDC 端的灰排线需要分线连接，不能把相邻两板同号端子直接对插。
- [并联线槽表](raceway-options.csv) 仅估算直段容量。原线槽不足。弯折、实际线长、接头、固定、整机供电及信号完整性均未验证。未做仿真或生产放行，计划保持 DRAFT。工程包含本机私有库快照，仅供本地使用。

可在解压根目录执行 `shasum -a 256 -c SHA256SUMS` 核验文件。
"""
    add_bytes(files, "README.md", readme.encode())
    return files


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--level", type=int, choices=(1, 2, 3), default=2)
    args = parser.parse_args()
    pkg.publish(
        args.root,
        assemble(args.root),
        args.level,
        NAME,
        local_tables=("part-map.csv", "assembly.csv"),
    )
