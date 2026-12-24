#!/usr/bin/env python3
"""Trace TI maximum delays through the physical TTL32 netlist. Python 3.9+."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "models"
OUT = ROOT / "hardware"
RAILS = {"VCC", "GND"}
TARGETS = (1, 2, 8)
PROGRAMS = {"sum": 0, "shift": 1, "slt": 2, "sltu": 3, "xor": 4, "or": 6, "and": 7}
LABELS = {
    "sum": "加减",
    "shift": "移位",
    "slt": "有符号比较",
    "sltu": "无符号比较",
    "xor": "异或",
    "or": "或",
    "and": "与",
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(path, schema):
    data = json.loads(path.read_text())
    if data.get("format") != schema:
        raise ValueError(f"bad schema in {path}")
    return data


class Timing:
    """Package arc expansion. Each trace ends at a physical input or output."""

    def __init__(self, netlist, parts, timing):
        self.timing = timing["models"]
        self.chips = netlist["chips"]
        self.arcs = defaultdict(list)
        self.inputs = defaultdict(set)
        self.outputs = defaultdict(set)
        self.capture = defaultdict(list)
        self.refs = {}
        self.ports = set(netlist["ports"]["inputs"] + netlist["ports"]["inout"])
        for chip in self.chips:
            ref, family = chip["ref"], chip["model"]
            part = parts["models"][family]
            if ref in self.refs or any(chip[k] != part[k] for k in ("mpn", "part_id", "footprint")):
                raise ValueError(f"{ref}: duplicate reference or part mismatch")
            if self.timing[family]["part_id"] != part["part_id"]:
                raise ValueError(f"{ref}: timing model mismatch")
            if chip["physical"] != part["pins"] or set(chip["pins"]) != set(part["pins"]):
                raise ValueError(f"{ref}: pin map mismatch")
            self.refs[ref] = chip
            self.expand(chip)
        undriven = set(self.inputs) - set(self.outputs) - self.ports - RAILS
        if undriven:
            raise ValueError(f"undriven inputs: {sorted(undriven)}")
        for pin in netlist["ports"]["outputs"]:
            if pin not in self.outputs:
                raise ValueError(f"unconnected output {pin}")

    def expand(self, chip):
        m, ref, p = chip["model"], chip["ref"], chip["pins"]
        pins = {n: f"{ref}.{i}({n})" for i, n in enumerate(chip["physical"], 1)}
        t = self.timing[m]

        def arc(a, y, k, condition=None):
            ns = t["max_ns"][k]
            if ns <= 0:
                raise ValueError(f"bad delay {ref} {k}")
            self.inputs[p[a]].add(pins[a])
            self.outputs[p[y]].add(pins[y])
            if p[a] in RAILS or p[y].startswith("NC_"):
                return
            self.arcs[p[y]].append((p[a], ns, pins[a], pins[y], m, k, condition))

        if m == "74HC283":
            for i in range(4):
                arc("CIN", f"S{i}", f"cin_s{i}")
                for j in range(i + 1):
                    for ab in "AB":
                        arc(f"{ab}{j}", f"S{i}", "ab_s")
                for ab in "AB":
                    arc(f"{ab}{i}", "COUT", "ab_cout")
            arc("CIN", "COUT", "cin_cout")
        elif m == "74HC138":
            for i in range(8):
                for pin in ("A", "B", "C", "G1", "/G2A", "/G2B"):
                    arc(pin, f"/Y{i}", "abc_y" if pin in "ABC" else "enable_y")
        elif m == "74HC574":
            for i in range(1, 9):
                d, q = f"{i}D", f"{i}Q"
                arc("CLK", q, "clk_q")
                arc("/OE", q, "enable")
                self.inputs[p[d]].add(pins[d])
                self.capture[p[d]].append((pins[d], p["CLK"], t["required_ns"]["setup"]))
        elif m == "74HC245":
            self.inputs[p["DIR"]].add(pins["DIR"])
            for i in range(1, 9):
                for direction, a, b in ((1, "A", "B"), (0, "B", "A")):
                    if p["DIR"] in RAILS and direction != int(p["DIR"] == "VCC"):
                        continue
                    condition = (p["DIR"], direction)
                    arc(a + str(i), b + str(i), "data", condition)
                    arc("/OE", b + str(i), "enable", condition)
        elif m in ("74HC04", "74HC08", "74HC32", "74HC86", "74HC157"):
            for i in range(1, 7 if m == "74HC04" else 5):
                y = f"{i}Y"
                if m == "74HC04":
                    arc(f"{i}A", y, "a_y")
                else:
                    for n, ab in enumerate("AB"):
                        select = (p["SEL"], n) if m == "74HC157" else None
                        arc(f"{i}{ab}", y, "ab_y", select)
                    if m == "74HC157":
                        arc("SEL", y, "sel_y")
                        arc("/G", y, "g_y")
        else:
            raise ValueError(f"unsupported chip {m}")

    def path(self, label, start, finish, capture=None, op=None, direction=1, driver=None):
        # A 245 only drives one way for a given transaction. A fixed opcode
        # prunes the unused data legs of the RESULT tree, not the variable
        # shift and sign selectors. D and RB are evaluated one source at a time.
        fixed = {"GND": 0, "VCC": 1, "DIR": direction}
        if op is not None:
            fixed.update({f"OP{i}": (op >> i) & 1 for i in range(3)})
        stack = set()

        @lru_cache(None)
        def visit(net):
            if net in stack:
                raise ValueError(f"combinational cycle at {net}")
            if net in fixed:
                return None
            if re.fullmatch(start, net):
                return (0, [], net)
            stack.add(net)
            best = None
            for src, ns, pin, dst, m, k, cond in self.arcs[net]:
                if cond and fixed.get(cond[0], cond[1]) != cond[1]:
                    continue
                if driver and re.fullmatch("D[0-9]+", net):
                    if self.refs[dst.split(".")[0]]["pins"]["/OE"] != driver:
                        continue
                prev = visit(src)
                if prev is None:
                    continue
                arrival = prev[0] + ns
                if best is None or arrival > best[0]:
                    edge = dict(
                        source=src,
                        input=pin,
                        output=dst,
                        net=net,
                        family=m,
                        arc=k,
                        ns=ns,
                        arrival_ns=arrival,
                    )
                    best = (arrival, prev[1] + [edge], prev[2])
            stack.remove(net)
            return best

        endpoints = {}
        critical = None
        for net in sorted(set(self.outputs) | set(self.capture)):
            if net in RAILS or not re.fullmatch(finish, net):
                continue
            arrival = visit(net)
            if not arrival:
                continue
            loads = (
                [(None, None, 0)]
                if capture is None
                else [entry for entry in self.capture[net] if re.fullmatch(capture, entry[1])]
            )
            for pin, clk, setup in loads:
                required = arrival[0] + setup
                endpoints[net] = max(required, endpoints.get(net, 0))
                if critical is None or required > critical["required_ns"]:
                    critical = dict(
                        label=label,
                        launch=arrival[2],
                        end=net,
                        capture_pin=pin,
                        capture_clock=clk,
                        arrival_ns=arrival[0],
                        setup_ns=setup,
                        required_ns=required,
                        trace=arrival[1],
                        slack_ns={str(f): 1000 // f - required for f in TARGETS},
                    )
        if not critical:
            raise ValueError(f"no path for {label} ({start} -> {finish})")
        critical["endpoint_ns"] = endpoints
        critical["conditions"] = {
            "source": start,
            "sink": finish,
            "capture": capture,
            "op": op,
            "dir": direction,
            "writeback_enable": driver,
        }
        return critical

    def paths(self):
        operand = "[AB]_CLK"
        alu = "SUB|LEFT|ARITH|OP[012]|[AB]_CLK"
        write = "X[0-9]+_CLK|PC_CLK|IR_CLK"
        paths = {
            "sum": self.path("加减最高和位", operand, "SUM[0-9]+"),
            "carry": self.path("加减进位", operand, "COUT"),
            "slt": self.path("有符号比较", operand, "SLT"),
            "sltu": self.path("无符号比较", operand, "SLTU"),
            "boolean": self.path("布尔逻辑", operand, "(?:XOR|AND|OR)[0-9]+"),
            "shift": self.path("桶形移位", operand, "SHIFT[0-9]+"),
            "result": self.path("操作数至结果选择", operand, "RESULT[0-9]+"),
            "op": self.path("操作选择至结果", "OP[012]", "RESULT[0-9]+"),
            "alu_control": self.path(
                "运算控制至写回", "SUB|LEFT|ARITH|OP[012]", "D[0-9]+", write, driver="ALU_OE_N"
            ),
        }
        for name, code in PROGRAMS.items():
            paths["write_" + name] = self.path(
                LABELS[name] + "写回", operand, "D[0-9]+", write, code, driver="ALU_OE_N"
            )
        paths.update(
            {
                "read_data": self.path(
                    "寄存器 Q 至操作数", "X[0-9]+_CLK", "[AB]LATCH[0-9]+", operand
                ),
                "read_select": self.path("读地址至操作数", "RSEL[0-4]", "[AB]LATCH[0-9]+", operand),
                "read_enable": self.path("读使能至操作数", "READ_EN", "[AB]LATCH[0-9]+", operand),
                "write_bank": self.path("写地址至分组译码", "WADDR_CLK", "WRITEBANK[0-3]_N"),
                "write_addr": self.path("写地址锁存至写时钟逻辑", "WADDR_CLK", "X[0-9]+_CLK"),
                "write_pulse": self.path("写脉冲至寄存器时钟", "WCLK", "X[0-9]+_CLK"),
                "addr": self.path("运算结果至地址口", alu, "ADDR[0-9]+"),
                "addr_add": self.path("加法寻址", operand, "ADDR[0-9]+", op=0),
                "fetch": self.path("PC 至地址口", "PC_CLK", "ADDR[0-9]+"),
                "store": self.path(
                    "寄存器读口经写回至外部数据口",
                    "READ_EN|X[0-9]+_CLK|RSEL[0-4]",
                    "DB[0-9]+",
                    driver="STORE_OE_N",
                ),
                "pc_write": self.path(
                    "PC 经内部总线写回", "PC_CLK", "D[0-9]+", write, driver="PC_OE_N"
                ),
                "pc_a": self.path("PC 至 A 锁存", "PC_CLK", "ALATCH[0-9]+", "A_CLK"),
                "imm_b": self.path("立即数至 B 锁存", "IMM[0-9]+", "BLATCH[0-9]+", "B_CLK"),
                "bus_input": self.path(
                    "外部读数据至写回", "DB[0-9]+", "D[0-9]+", write, direction=0
                ),
                "bus_enable_read": self.path(
                    "外部读使能至写回", "OE[0-3]_N", "D[0-9]+", write, direction=0
                ),
                "bus_enable_write": self.path("外部写使能至输出", "OE[0-3]_N", "DB[0-9]+"),
                "wb_enable": self.path(
                    "内部写回使能至采样", "(?:ALU|PC|STORE)_OE_N", "D[0-9]+", write
                ),
                "read_decoder": self.path("读使能至行选择", "READ_EN", "ROW[0-9]+_N"),
            }
        )
        return paths

    def fanout(self):
        rows = []
        for name in self.inputs.keys() | self.outputs.keys():
            if name in RAILS or name.startswith("NC_"):
                continue
            inputs, drivers = self.inputs[name], self.outputs[name]
            # Count bidirectional pins only once. A deselected output still
            # presents capacitance even if it is not a logical input.
            pads = len(inputs | drivers)
            sinks = pads - int(bool(drivers))
            if sinks >= 8:
                rows.append(
                    dict(
                        net=name,
                        input_pins=len(inputs),
                        driver_pins=len(drivers),
                        other_pins=sinks,
                        total_pins=pads,
                    )
                )
        return sorted(rows, key=lambda d: (-d["other_pins"], d["net"]))


def analyze(net_path, lib):
    parts_path, limits_path = lib / "74xx.json", lib / "timing74.json"
    net = load(net_path, "ttl32.pin-netlist/1")
    if net["parts_sha256"] != digest(parts_path):
        raise ValueError("netlist built with a different pin model, regenerate it first")
    parts = load(parts_path, "craft.digital.parts/1")
    limits = load(limits_path, "craft.digital.timing/1")
    timing = Timing(net, parts, limits)
    paths = timing.paths()
    critical = max(("write_" + k for k in PROGRAMS), key=lambda k: paths[k]["required_ns"])
    totals = paths[critical]
    fanout = timing.fanout()
    for row in fanout:
        row["pf_per_other_pad_if_no_trace"] = round(limits["output_load_pf"] / row["other_pins"], 3)

    req = timing.timing["74HC574"]["required_ns"]
    tx = timing.timing["74HC245"]["max_ns"]
    off = max(tx["disable"], timing.timing["74HC574"]["max_ns"]["disable"])
    q = {k: v["required_ns"] for k, v in paths.items()}
    guard = {
        "hc574_minimum_ns": req,
        "waddr_clk_to_wclk_before_skew_ns": q["write_bank"],
        "wclk_low_after_pulse_before_address_change_ns": q["write_pulse"],
        "d_valid_after_wclk_rise_ns": q["write_pulse"] + req["hold"],
        "wclk_high_minimum_sufficient_ns": q["write_pulse"] + req["clock_high"],
        "wclk_low_minimum_sufficient_ns": q["write_pulse"] + req["clock_low"],
        "read_enable_off_to_rb_release_ns": q["read_decoder"] + off,
        "read_enable_on_to_capture_ns": q["read_enable"],
        "hc245_release_ns": tx["disable"],
        "hc245_enable_ns": tx["enable"],
        "hc245_release_then_enable_ns_excluding_dir_and_peer": tx["disable"] + tx["enable"],
    }
    wb = totals["required_ns"]
    budgets = {
        str(f): {
            "period_ns": 1000 // f,
            "setup_slack_ns": 1000 // f - wb,
            "minimum_whole_periods_for_writeback": (wb * f + 999) // 1000,
            "whole_period_slack_ns": ((wb * f + 999) // 1000) * (1000 // f) - wb,
            "wclk_50pct_pulse_slack_ns": 500 / f
            - max(
                guard["wclk_high_minimum_sufficient_ns"], guard["wclk_low_minimum_sufficient_ns"]
            ),
            "meets_idealized_setup_only": 1000 // f >= wb,
        }
        for f in TARGETS
    }
    references = {
        part: {
            "mpn": parts["models"][part]["mpn"],
            "datasheet": parts["models"][part]["datasheet"],
            "revision": timing.timing[part]["revision"],
            "pages": timing.timing[part]["pages"],
        }
        for part in sorted({c["model"] for c in net["chips"]})
    }
    return {
        "format": "ttl32.pin-timing/1",
        "critical_writeback": critical,
        "scope": "Maximum delay estimates, no min-delay, board, PVT load extraction or signoff",
        "inputs": {p.name: digest(p) for p in (net_path, parts_path, limits_path)},
        "conditions": {k: limits[k] for k in ("vcc_v", "ambient_c", "output_load_pf")},
        "packages": len(net["chips"]),
        "arcs": sum(map(len, timing.arcs.values())),
        "families": dict(sorted(Counter(c["model"] for c in net["chips"]).items())),
        "budgets_mhz": budgets,
        "guard_intervals": guard,
        "flagged_nets": fanout,
        "paths": paths,
        "sources": references,
        "unclosed": [
            "hold",
            "clock_skew_and_glitches",
            "capacitive_loading",
            "external_peer_turnaround",
            "route_delay",
            "memory_timing",
            "microsequencer_timing",
            "signal_and_power_integrity",
        ],
    }


def markdown(report):
    paths = report["paths"]
    worst = paths[report["critical_writeback"]]
    t = report["conditions"]
    g = report["guard_intervals"]
    r = g["hc574_minimum_ns"]
    warnings = {f["net"]: f for f in report["flagged_nets"]}
    md = [
        "# TTL32 引脚级静态延迟估算",
        "",
        f"**{report['packages']} 片逻辑器件，{report['arcs']:,} 条非恒定时序弧。** "
        f"最长写回路径为{worst['label']}，端到端需要 **{worst['required_ns']} ns**。"
        "该数值只覆盖网表中的逻辑与寄存器，不能据此认定实板最高频率或每秒指令数。",
        "",
        f"使用 TI 原厂上限，VCC {t['vcc_v']} V，环境温度 {t['ambient_c'][0]} 至 {t['ambient_c'][1]} °C，"
        f"每个受测输出按 {t['output_load_pf']} pF 条件估算。默认零走线延迟、零时钟偏斜和零抖动。"
        "由各引脚的真实连线反向遍历扇入，取最大到达时间。固定操作码时排除未选择的数据腿，"
        "变量选择端也参与求最大值。分支重汇可能产生不可同时激活的保守路径。",
        "",
        "## 一个完整写回阶段的建立时间",
        "",
        "| 目标 | 周期 ns | 单周期余量 ns | 所需整周期下界 | 分配后余量 ns | WCLK 半周期保守余量 ns |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for mhz, item in report["budgets_mhz"].items():
        md.append(
            f"| {mhz} MHz | {item['period_ns']} | {item['setup_slack_ns']:+} | "
            f"{item['minimum_whole_periods_for_writeback']} | {item['whole_period_slack_ns']:+} | "
            f"{item['wclk_50pct_pulse_slack_ns']:+g} |"
        )
    md += [
        "",
        "用操作数锁存时钟到实际目的寄存器时钟的间隔减去路径延迟和建立时间。"
        "不把译码器延迟当作额外可借用时间。多周期要求所有操作数、控制和总线驱动持续稳定至采样后。"
        "这不含指令提取、译码、分时读取、迭代乘除、存储器等待和总线交接所占阶段。",
        "",
        "## 逐路径复核",
        "",
        "建立要求为 0 表示仅报告到达输出的时间。对应余量是该段与一个完整周期之差，外部器件的建立要求须另扣。",
        "",
        "| 功能 | 起点 → 终点 | 传播 ns | 建立 ns | 共需 ns | 1 MHz | 2 MHz | 8 MHz |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for row in paths.values():
        slacks = " | ".join(f"{n:+}" for n in row["slack_ns"].values())
        md.append(
            f"| {row['label']} | `{row['launch']}` → `{row['end']}` | {row['arrival_ns']} | "
            f"{row['setup_ns']} | {row['required_ns']} | {slacks} |"
        )
    md += [
        "",
        "## 最长写回路径的物理引脚",
        "",
        "| 芯片 | 输入 → 输出 | 输出网 | 本级 ns | 累计 ns |",
        "|---|---|---|---:|---:|",
    ]
    for edge in worst["trace"]:
        md.append(
            f"| {edge['family']} | `{edge['input']}` → `{edge['output']}` | "
            f"`{edge['net']}` | {edge['ns']} | {edge['arrival_ns']} |"
        )
    md += [
        f"| 74HC574 | `{worst['capture_pin']}` 采样 | `{worst['capture_clock']}` | "
        f"{worst['setup_ns']} | {worst['required_ns']} |",
        "",
        "## 时钟和总线约束",
        "",
        f"- 74HC574 采样前数据至少稳定 {r['setup']} ns，采样后至少保持 {r['hold']} ns。"
        f"芯片时钟高、低脉宽最少为 {r['clock_high']} 和 {r['clock_low']} ns。"
        "缺少最小传播延迟，不能验证同沿保持、时钟树偏斜及毛刺。",
        f"- WCLK 低时用 WADDR_CLK 锁住写地址与写使能，"
        f"等待至少 {g['waddr_clk_to_wclk_before_skew_ns']} ns 让分组译码稳定再拉高 WCLK。"
        f"最后一级译码加反相最长 {paths['write_pulse']['required_ns']} ns，"
        f"D 必须保持到 WCLK 上升后至少 {g['d_valid_after_wclk_rise_ns']} ns。"
        f"WCLK 拉低后还应等待 {g['wclk_low_after_pulse_before_address_change_ns']} ns 再改变地址。"
        "实际还需为布线、偏斜及过渡留裕量。",
        f"- 以门路径最小延迟为零保守估计，WCLK 高、低脉冲各留 "
        f"{g['wclk_high_minimum_sufficient_ns']} 和 {g['wclk_low_minimum_sufficient_ns']} ns "
        "可覆盖最坏脉冲缩短。8 MHz 等占空比不能据此保证脉宽。",
        f"- RB 分时读取应先撤销 READ_EN，至少等待 {g['read_enable_off_to_rb_release_ns']} ns "
        "让原有 574 或 x0 的 245 释放。禁能时改变地址并等译码稳定，"
        f"再使能读，至少 {g['read_enable_on_to_capture_ns']} ns 后采样。不能带使能直接切地址。",
        f"- 74HC245 先拉高 /OE，留足 {g['hc245_release_ns']} ns 等待高阻。"
        "确认对端释放，在禁能期间改变 DIR，方向稳定后再拉低 /OE。"
        f"使能到有效最长 {g['hc245_enable_ns']} ns。两项合计 "
        f"{g['hc245_release_then_enable_ns_excluding_dir_and_peer']} ns，仅为芯片片段预算。"
        "驱动对端关断、DIR 稳定、布线、接收建立均另计。没有完成总线无冲突签核。",
        "",
        "## 负载与未闭合项",
        "",
        f"共 {len(warnings)} 条网连接至少 8 个其他芯片引脚。表内按一个驱动有效、"
        "其余禁能输出仍挂在网上统计，双向引脚只计一次。引脚预算为给定负载除以其他引脚数，"
        "未扣布线、连接器、下拉和探头。它用于筛查，不是器件实际输入电容。",
        "",
        "| 代表网络 | 其他连接引脚 | 每脚平均电容预算 pF |",
        "|---|---:|---:|",
    ]
    for name in (
        "D0",
        "RB0",
        "SUB",
        "FILL",
        "OP0",
        "LEFT",
        "OP1",
        "B0",
        "ASRC_PC",
        "BSRC_IMM",
        "FETCH",
    ):
        if name in warnings:
            row = warnings[name]
            md.append(
                f"| {name} | {row['other_pins']} | {row['pf_per_other_pad_if_no_trace']:.3f} |"
            )
    md += [
        "",
        "优先把 D 写回和 RB 读总线分组隔离，再为 SUB、FILL、OP 和时钟树做分层缓冲。"
        "重新布线后应提取实际负载，核对每组器件的最小延迟、边沿、偏斜和噪声。"
        "现有 10 kΩ 弱下拉不能在高速换向时提供有效数据。"
        "尚未建模外部控制器与存储器时序、走线串扰、供电扰动及上电复位。",
        "",
        "## 复现和依据",
        "",
        "在 examples/ttl32 目录运行 `python3 tools/timing.py`。"
        "[完整逐引脚结果](timing.json)含每个端点的时间、最慢引脚链及以下文件的 SHA-256。",
        "",
    ]
    for name, sha in report["inputs"].items():
        md.append(f"- `{name}` · `{sha}`")
    md.append("")
    for data in report["sources"].values():
        pages = "、".join(str(n) for n in data["pages"])
        md.append(f"- [{data['mpn']}]({data['datasheet']}) · {data['revision']} 第 {pages} 页")
    return "\n".join(md) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", type=Path, default=OUT)
    parser.add_argument("--library", type=Path, default=LIB)
    parser.add_argument("--check", action="store_true", help="compare against existing reports")
    args = parser.parse_args()
    results = ROOT / "results"
    results.mkdir(exist_ok=True)
    report = analyze(args.hardware / "pin-netlist.json", args.library)
    for name, text in (
        ("timing.json", json.dumps(report, ensure_ascii=False, indent=2) + "\n"),
        ("timing.md", markdown(report)),
    ):
        path = results / name
        if args.check:
            if not path.is_file() or path.read_text() != text:
                raise SystemExit(f"stale timing report: {path}")
        else:
            path.write_text(text)
    print(
        "Setup estimate (ns)",
        report["critical_writeback"],
        report["paths"][report["critical_writeback"]]["required_ns"],
    )


if __name__ == "__main__":
    main()
