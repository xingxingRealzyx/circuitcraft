#!/usr/bin/env python3
"""Package only a clean, complete, locally audited TTL32-IDC route set."""

import argparse
import csv
import hashlib
import io
import json
import tempfile
from collections import Counter
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1] / "results/idc"
NAME = "TTL32-IDC-routed"
BOARDS = tuple(f"B{i:02}" for i in range(1, 31))
AUDIT_TABLES = (
    "route-boards",
    "route-crossboard",
    "route-endpoints",
    "route-leds",
    "route-failures",
)
CABLE_TABLES = (
    "placements",
    "pinout",
    "capacity",
    "wiremap",
    "cables",
    "joints",
    "jumpers",
    "nets",
    "boundaries",
    "raceways",
)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(stream, copy_to=None):
    h = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        h.update(chunk)
        if copy_to is not None:
            copy_to.write(chunk)
    return h.hexdigest()


def inventory(files, path, member, expected=None):
    """Keep small records immutable from preflight through compression."""
    data = path.read_bytes()
    if expected is not None:
        require(hashlib.sha256(data).hexdigest() == expected, "Stale input " + member)
    files[member] = (data, hashlib.sha256(data).hexdigest())
    return data


def as_csv(data):
    return csv.DictReader(io.StringIO(data.decode("utf-8"), newline=""))


def check_board(final, check, files, boards=BOARDS, four=False):
    bid = check["board"]
    require(
        bid in boards and check["status"] == "PASS" and check["summary_sha_matches"],
        f"{bid} not verified",
    )
    for flag in ("plane_seams_ok", "power_vias_ok", "gnd_joined", "vcc_joined"):
        require(check[flag] is True, f"{bid} failed {flag}")
    require(
        check["airwires"] == check["warnings"] == check["drc_errors"] == 0
        and check["leds"] == check["leds_joined"],
        f"{bid} audit incomplete",
    )
    folder = final / bid

    def add(name, expected=None):
        return json.loads(inventory(files, folder / name, f"final/{bid}/{name}", expected))

    summary = add("summary.json")
    require(
        summary["board"] == bid and summary["board_area_mm2"] == 10000, f"{bid} summary mismatch"
    )
    for flag in (
        "layout_checks_ok",
        "plane_seams_ok",
        "inner_coverage_ok",
        "power_vias_ok",
        "power_nets_joined",
        "fully_connected",
        "connectivity_complete",
        "drc_valid",
    ):
        require(summary[flag] is True, f"{bid} failed {flag}")
    require(
        not summary["codes"]
        and not summary["power_gaps"]
        and summary["unconnected_count"] == summary["errors"] == summary["warnings"] == 0,
        f"{bid} failed re-opening",
    )
    require(
        check["pcb_sha256"] == summary["pcb_sha256"]
        and check["tracks"] == summary["tracks"]
        and check["vias"] == summary["vias"],
        f"{bid} stale copper",
    )
    layers = len(summary["layers"])
    require(
        check["layers"] == layers
        and len(set(summary["layers"])) == layers
        and layers >= 4
        and layers % 2 == 0,
        f"{bid} layer count mismatch",
    )
    refs = summary["companions"]
    project = add("project.json", refs["project.json"])
    names = {f"{bid}.PcbDoc": "pcb", f"{bid}.SchDoc": "sch"}
    require(
        project["format"] == "pcbcraft.project/1"
        and len(project["documents"]) == 2
        and {r["file"]: r["kind"] for r in project["documents"]} == names
        and project["active"] in {r["design_id"] for r in project["documents"]},
        f"{bid} broken project references",
    )
    require(refs[f"{bid}.SchDoc"] == check["schematic_sha256"], f"{bid} schematic changed")
    for name, kind in names.items():
        path = folder / name
        require(path.is_file() and path.stat().st_size > 0, f"Missing {name}")
        files[f"final/{bid}/{name}"] = (
            path,
            check["pcb_sha256" if kind == "pcb" else "schematic_sha256"],
        )
    req = add("requirements.json", refs["requirements.json"])
    require(req["layer_count"] == layers, f"{bid} stale requirements")
    plan = add("plan.json", refs["plan.json"])
    if four:
        manufacturing = req["policy"]["brief"]["items"]["manufacturing"]
        require(
            summary["layers"] == ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
            and manufacturing["state"] == "required"
            and manufacturing["layer_count"] == 4
            and set(summary["via_spans"]) == {"F.Cu..B.Cu"}
            and summary["outer_coverage_ok"]
            and summary["ground_stitching_ok"]
            and len(summary["planes"]) == 4
            and {v["layer"]: v["net"] for v in summary["planes"]}
            == {"F.Cu": "GND", "B.Cu": "GND", "In1.Cu": "GND", "In2.Cu": "VCC"}
            and all(
                v["coverage_ok"]
                and (
                    v["coverage"] >= 0.60
                    if v["layer"].startswith("In")
                    else v["coverage"] >= 0.10 and v["stitching_vias"] > 0
                )
                for v in summary["planes"]
            )
            and all(key in ("0.175", "0.25") for key in check["widths_mm"])
            and set(check["power_widths_mm"]) == {"0.25"}
            and check["widths_mm"].get("0.25") == check["power_widths_mm"]["0.25"],
            f"{bid} four-layer constraints failed",
        )
        routes = add("routes.json", refs["routes.json"])
        require(
            routes["routed_sha256"] == summary["source_sha256"]
            and routes["plan_sha256"] == plan["plan_sha256"]
            and not routes["failed_searches"],
            f"{bid} stale route",
        )
        erc = json.loads(
            inventory(
                files,
                final.parent / "connected" / bid / "sheet.erc.json",
                f"final/{bid}/sheet.erc.json",
            )
        )
        require(
            erc["engine"] == "pcbcraft" and erc["valid"] and not erc["diagnostics"],
            f"{bid} ERC findings",
        )
    conn = add("connectivity.json", check["connectivity_sha256"])
    drc = add("drc.json", check["drc_sha256"])
    require(
        conn["document_id"] == drc["document_id"]
        and conn["revision"]
        == drc["revision"]
        == summary["revision"]
        == check["reported_revision"],
        f"{bid} stale native reports",
    )
    require(
        drc["valid"]
        and not drc["diagnostics"]
        and conn["complete"]
        and conn["fully_connected"]
        and not conn["airwires"]
        and not conn["limitations"]
        and len(conn["nets"]) == check["nets"]
        and all(n["component_count"] == 1 and n["unconnected_count"] == 0 for n in conn["nets"]),
        f"{bid} not clean",
    )
    return layers


def inspect_audit(final, files, boards=BOARDS, links=None, audit=None):
    report = json.loads(inventory(files, final / "route-audit.json", "final/route-audit.json"))
    require(
        report["format"] == "ttl32.route-audit/1"
        and report["board_level_passed"] is True
        and report["strict_zero_diagnostics"] is True
        and report["splice_graph_verified"] is True
        and not report["codes"],
        "Run check_routes.py --strict and resolve all findings before packaging",
    )
    require(
        len(report["boards"]) == len(boards)
        and {r["board"] for r in report["boards"]} == set(boards),
        "Expected all cards from the frozen layout",
    )
    totals = report["totals"]
    cards = len(boards)
    nets = links["networks"] if links else 2830
    branches = links["signal_terminals"] if links else 7305
    headers = links["fitted_pairs"] if links else 217
    pins = audit["totals"]["terminals"] if audit else 77632
    if audit:
        require(
            audit["match"]
            and pins == 66782 + headers * 50
            and report["stackup_layer_counts"] == {"4": cards},
            "Unexpected four-layer pin inventory",
        )
    for key, value in {
        "verified_boards": cards,
        "routed_clean_of_errors": cards,
        "verified_reopen_summary_digests": cards,
        "airwires": 0,
        "drc_errors": 0,
        "warnings": 0,
        "cross_board_nets": nets,
        "cross_board_joined": nets,
        "cross_board_branches": branches,
        "cross_board_branches_joined": branches,
        "leds": 1344,
        "leds_joined": 1344,
        "vcc_joined_boards": cards,
        "gnd_joined_boards": cards,
        "headers": headers,
        "idc_pads": headers * 50,
        "parts": 9788 + headers,
        "pins": pins,
        "intentional_nc": links["insulated_ends"] if links else 507,
    }.items():
        require(totals[key] == value, "Unexpected audit count for " + key)
    require(
        totals["power_vias_contacted"] == totals["power_vias_checked"] > 0,
        "Power vias not verified",
    )
    for name in AUDIT_TABLES:
        fn = name + ".csv"
        table = as_csv(inventory(files, final / fn, "final/" + fn, report["csv_sha256"][name]))
        if name == "route-failures":
            require(next(table, None) is None, "Unresolved diagnostics")
        if name == "route-leds":
            require(sum(r["joined"] == "True" for r in table) == 1344, "Incomplete LED list")
        if name == "route-crossboard":
            require(
                sum(r["local_copper_joined"] == "True" for r in table) == nets,
                "Incomplete cross-board list",
            )
        if name == "route-endpoints":
            require(
                sum(r["status"] in ("single", "joined", "intentional_nc") for r in table) == pins,
                "Incomplete endpoint list",
            )
    return report


def inspect_geometry(final, files, report):
    fn = "route-geometry.json"
    geo = json.loads(inventory(files, final / fn, "final/" + fn))
    require(
        not geo["issues"] and set(geo["cards"]) == {b["board"] for b in report["boards"]},
        "Geometry failures",
    )
    total = Counter()
    for board in report["boards"]:
        bid = board["board"]
        card = geo["cards"][bid]
        counts = card["counts"]
        require(
            not card["issues"]
            and card["pcb_sha256"] == board["pcb_sha256"]
            and card["layer_count"] == board["layers"]
            and counts["track"] == board["tracks"]
            and counts["trace_ends"] == 2 * board["tracks"]
            and counts["via"] == board["vias"]
            and counts["contacted_via"] == board["power_vias_checked"]
            and counts["plane_contact"] == counts["contacted_via"] + counts.get("contacted_pad", 0)
            and card["min_foreign_pad_to_via_nm"] >= 150000,
            f"{bid} geometry mismatch",
        )
        total.update(counts)
    require(dict(total) == geo["counts"], "Geometry count mismatch")
    return total


def index(report, geometry, files):
    totals = report["totals"]
    lines = [
        "# TTL32 · PCBCraft 板内布线验收",
        "",
        "在 PCBCraft 中打开下表的工程文件即可编辑相应的原理图和 PCB。",
        "",
        f"{len(report['boards'])} 张板均已重开检查，飞线、DRC 错误和警告均为零。共 {totals['parts']:,} 个器件、{totals['pins']:,} 个端子、{totals['tracks']:,} 段走线和 {totals['vias']:,} 个通孔过孔。",
        "",
        f"核对了 {geometry['trace_ends']:,} 个线段端点、{geometry['plane_contact']:,} 处电源地接触和 {totals['leds_joined']:,} 条 LED 链。{totals['cross_board_joined']:,} 个跨板信号的 {totals['cross_board_branches_joined']:,} 个板端分支均已连到本板器件，跨板段按接线表核对。",
        "",
        "板框 100 × 100 mm，名义厚度 1.6 mm。信号线宽 0.175 mm，电源地引线 0.25 mm，通孔外径 0.45 mm，钻孔 0.20 mm。最小间距 0.15 mm。叠层参数待板厂确认。未验证实物排线和整机供电，未做板级仿真，未放行生产。",
        "",
        "| 工程 | 层数 | 器件 | 走线段 | 通孔过孔 | GND 覆盖 | VCC 覆盖 | 飞线 | 错误 | 警告 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    four = report["stackup_layer_counts"] == {"4": len(report["boards"])}
    if four:
        lines[2] = (
            "点击板号下的 PCB 或原理图可查看原生文件。在解压根目录可用 `pcb project open --path final/B43` 打开整组图纸。各板的 `project.json` 是工程清单。"
        )
        cards = {row["board"]: row for row in as_csv(files["assembly.csv"][0])}
        lines[-2] = (
            lines[-2]
            .replace("GND 覆盖 | VCC 覆盖", "内一地 | 内二电源 | 顶面地 | 底面地")
            .replace("工程 |", "工程 | 主要功能 | LED | 组与位置 |")
        )
        lines[-1] = "|---|---|---|---|" + "---:|" * 11
        count = len(report["boards"])

        def span(k):
            positions = [float(row[k]) for row in cards.values()]
            return max(positions) - min(positions)

        group_count = len({r["tower"] for r in cards.values()})
        width, height, depth = span("x_mm") + 100, span("z_mm") + 1.6, span("y_mm") + 100
        minimum = {}
        for row in report["boards"]:
            summary = json.loads(files[f"final/{row['board']}/summary.json"][0])
            for plane in summary["planes"]:
                layer = plane["layer"]
                minimum[layer] = min(minimum.get(layer, 1.0), plane["coverage"])
        lines[2:2] = [
            f"全部采用四层板。顶底布线，内一层 GND，内二层 VCC。共 {totals['headers']} 个 50 针简牛座。",
            "",
            f"初始飞线 **{totals['pre_route_airwires']:,}** 条，最终飞线 **{totals['airwires']}** 条。{totals['intentional_nc']:,} 个牛角座备用针脚在原理图中显式标记为不连接，不计入待布网络。逐板 ERC 无诊断。",
            "",
            f"{count} 张板的两层内平面分别独立连通。内一层地铜最小覆盖率 {minimum['In1.Cu']:.2%}，内二层电源铜最小覆盖率 {minimum['In2.Cu']:.2%}。顶、底面地铜的最小覆盖率分别为 {minimum['F.Cu']:.2%} 和 {minimum['B.Cu']:.2%}。",
            "",
            "[原生工程打开记录](project-open.json) · [新旧版位号对照](../part-map.csv) · [逐芯接线表](../interconnect/wiremap.csv) · [组装索引](../assembly.csv)",
            "",
            f"当前按 {group_count} 组试排，裸板摆放范围为 {width:g} × {depth:g} × {height:g} mm，未计元件、固定件和排线。{totals['splice_joints']:,} 个接点和 {totals['splice_jumpers']:,} 条跳线按连接表核验，实物线束还需设计。",
            "",
            "两面地铜均用过孔连接内层地，每面至少覆盖 10%。跨板连接按针脚和接线表复核。原线槽容量不足，另附[并联线槽截面估算](../raceway-options.csv)。[分组和安装位置](../interconnect/towers.csv)仅供装配评估。",
            "",
        ]
    for row in sorted(report["boards"], key=lambda b: int(b["board"][1:])):
        bid = row["board"]
        summary = json.loads(files[f"final/{bid}/summary.json"][0])
        coverage = {
            p["net"]: p["coverage"]
            for p in summary["planes"]
            if p["layer"] in summary["layers"][1:-1]
        }
        faces = ""
        desc = ""
        entry = f"[{bid}]({bid}/project.json)"
        if four:
            card = cards[bid]
            entry = f"{bid} [PCB]({bid}/{bid}.PcbDoc) · [原理图]({bid}/{bid}.SchDoc)"
            desc = f" {card['section']} | {card['led_rows'] or '—'} | {card['tower']} / {card['level']} |"
            planes = {p["layer"]: p["coverage"] for p in summary["planes"]}
            faces = f" {planes['F.Cu']:.1%} | {planes['B.Cu']:.1%} |"
        lines.append(
            f"| {entry} |{desc} {row['layers']} | {row['parts']} | {row['tracks']:,} | {row['vias']:,} | {coverage['GND']:.1%} | {coverage['VCC']:.1%} |{faces} {row['airwires']} | {row['drc_errors']} | {row['warnings']} |"
        )
    lines.extend(
        [
            "",
            "[原生检查汇总](route-audit.json) · [铜线端点复核](route-geometry.json) · [跨板信号](route-crossboard.csv) · [LED](route-leds.csv) · [器件端子](route-endpoints.csv)",
            "",
        ]
    )
    return "\n".join(lines).encode()


def assemble(root):
    final = root / "final"
    files = {}
    report = inspect_audit(final, files)
    contact_counts = inspect_geometry(final, files, report)
    cable = root / "interconnect"
    links = json.loads(
        inventory(
            files,
            cable / "review.json",
            "interconnect/review.json",
            report["inputs_sha256"]["review.json"],
        )
    )
    require(
        links["logical_splice_continuity_passed"]
        and links["fitted_pairs"] == 217
        and links["pad_source"] == "installed library",
        "Invalid cable ledger",
    )
    for name in CABLE_TABLES:
        file = name + ".csv"
        inventory(files, cable / file, "interconnect/" + file, links["csv_sha256"][name])
    geometry = json.loads(inventory(files, cable / "exits.json", "interconnect/exits.json"))
    require(
        (geometry["levels"], geometry["tower_spacing"], geometry["pitch"]) == (15, 180, 32),
        "Changed tower positions",
    )
    exits = list(as_csv(files["interconnect/cables.csv"][0]))
    require(len(exits) == len(geometry["cables"]) == 217, "Incomplete cable geometry")
    for row, c in zip(exits, geometry["cables"]):
        require(
            all(str(c[k]) == v for k, v in row.items()), "Mismatched cable exit " + row["cable"]
        )
    positions = io.StringIO(newline="")
    table = csv.writer(positions, lineterminator="\n")
    table.writerow(
        [
            "board",
            "tower",
            "level",
            "x_mm",
            "y_mm",
            "z_mm",
            "width_mm",
            "height_mm",
            "layers",
            "headers",
            "project",
        ]
    )
    counts = Counter()
    for row in sorted(report["boards"], key=lambda c: c["board"]):
        bid = row["board"]
        layers = check_board(final, row, files)
        counts[layers] += 1
        col, level = divmod(int(bid[1:]) - 1, geometry["levels"])
        table.writerow(
            [
                bid,
                "LR"[col],
                level + 1,
                (col - 0.5) * geometry["tower_spacing"],
                0,
                -level * geometry["pitch"],
                100,
                100,
                layers,
                row["headers"],
                f"final/{bid}/project.json",
            ]
        )
    require(
        {str(k): v for k, v in counts.items()} == report["stackup_layer_counts"],
        "Layer totals changed",
    )
    distribution = "、".join(f"{k} 层 {v} 张" for k, v in sorted(counts.items()))
    text = f"""# TTL32 IDC 本机工程

解压后在 PCBCraft 打开 `final/B01/project.json`，其余板同理。原理图和 PCB 均在各板目录内。
两摞各 15 张，板距 32 mm，板型 100 × 100 mm。{distribution}。
`assembly.csv` 列出装配位置，`interconnect/wiremap.csv` 与 `joints.csv` 列出分线和接点。

板内飞线及 DRC 诊断均为零。核对了原理图、77,632 个引脚、1,344 路 LED 和 2,830 个跨板信号的板内连通性，见 `final/route-audit.json`。
跨板线束仅核对逻辑接线，实物与整机供电未验证。未做板级仿真，未放行生产。器件快照仅限本机使用。
"""
    for name, blob in (
        ("README.md", text.encode()),
        ("final/ROUTED.md", index(report, contact_counts, files)),
        ("assembly.csv", positions.getvalue().encode()),
    ):
        files[name] = (blob, hashlib.sha256(blob).hexdigest())
    return files


def write_verified(temp, files, level, prefix=NAME):
    """Hash while streaming, then re-read and check every uncompressed byte."""
    listing = "".join(f"{files[name][1]}  {name}\n" for name in sorted(files)).encode()
    with ZipFile(temp, "w", ZIP_DEFLATED, compresslevel=level, allowZip64=True) as archive:
        for name in [
            "README.md",
            "assembly.csv",
            *sorted(set(files) - {"README.md", "assembly.csv"}),
        ]:
            item, expected = files[name]
            source = item.open("rb") if isinstance(item, Path) else io.BytesIO(item)
            with source, archive.open(prefix + "/" + name, "w") as dest:
                require(digest(source, dest) == expected, "Input changed while packaging " + name)
        archive.writestr(prefix + "/SHA256SUMS", listing)
    with ZipFile(temp) as archive:
        members = [prefix + "/" + n for n in [*files, "SHA256SUMS"]]
        require(sorted(archive.namelist()) == sorted(members), "Archive member mismatch")
        require(archive.read(prefix + "/SHA256SUMS") == listing, "Manifest changed")
        for name, (_, expected) in files.items():
            with archive.open(prefix + "/" + name) as stream:
                require(digest(stream) == expected, "Zip verification failed " + name)


def package(root=ROOT, level=2):
    require(level in (1, 2, 3), "Use compression level 1 through 3")
    files = assemble(root)
    return publish(root, files, level, NAME)


def publish(root, files, level, prefix, *, local_tables=()):
    target = root / (prefix + ".zip")
    with tempfile.TemporaryDirectory(prefix=".routed-", dir=root) as folder:
        temp = Path(folder) / target.name
        write_verified(temp, files, level, prefix)
        with temp.open("rb") as stream:
            checksum = digest(stream)
        manifest = temp.with_suffix(".zip.sha256")
        manifest.write_text(f"{checksum}  {target.name}\n")
        overview = Path(folder) / "ROUTED.md"
        overview.write_bytes(files["final/ROUTED.md"][0])
        for name in local_tables:
            path = Path(folder) / name
            path.write_bytes(files[name][0])
            path.replace(root / name)
        overview.replace(root / "final" / "ROUTED.md")
        temp.replace(target)
        manifest.replace(target.with_suffix(".zip.sha256"))
    print(target, target.stat().st_size, checksum)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--level", type=int, choices=(1, 2, 3), default=2)
    args = parser.parse_args()
    package(args.root, args.level)
