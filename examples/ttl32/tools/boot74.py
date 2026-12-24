#!/usr/bin/env python3
"""Run the initial contiguous Linux bus window through the 355-package pin model."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
from check74 import (
    MASK,
    Simulator,
    capture_address,
    check,
    drive,
    lane_en,
    load_pc,
    read_bus,
    release,
)
from wave74 import joined_board

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
BASE, SIZE, WINDOW = 0x80000000, 64 << 20, 512
DTB = BASE + SIZE - 16384


def digest(data):
    return hashlib.sha256(data).hexdigest()


def extend(value, bits):
    sign = 1 << (bits - 1)
    return ((value ^ sign) - sign) & MASK


def hex32(value):
    return f"0x{value:08x}"


class Unsupported(Exception):
    """An operation that this testbench cannot sequence on the wired board."""


class Boot:
    """No trace, software PC or shadow integer register file is available here."""

    def __init__(self, board, image, dtb):
        self.s = Simulator(board)
        self.opcodes = {
            n: int(n[2:4], 16)
            for n in board["ports"]["outputs"]
            if n.startswith("OP") and n.endswith("_N")
        }
        check(len(self.opcodes) == 12, "missing opcode outputs")
        self.ram = bytearray(SIZE)
        self.ram[: len(image)] = image
        self.ram[DTB - BASE : DTB - BASE + len(dtb)] = dtb
        self.beats = []
        self.log = []
        self.activity = Counter()
        self.csr = {0x300: 0, 0x304: 0, 0x305: 0, 0x340: 0, 0x344: 0, 0x3A0: 0, 0x3B0: 0, 0xF14: 0}
        self.csr_events = []
        self.stopped = None
        # The 574s don't reset. Exercise real write clocks to match the
        # CircuitCraft reset harness (x11 = DTB, all other GPRs initially 0).
        for reg in range(1, 32):
            read_bus(self.s, DTB if reg == 11 else 0)
            self.write(reg)
        load_pc(self.s, BASE)
        self.reset_counts = self.activity.copy()
        self.activity.clear()

    def select(self, reg):
        s = self.s
        s.drivers_on("RB", 0)
        s.step(**drive("RSEL", reg, 5))
        s.step(READ_EN=1)
        s.drivers_on("RB", 15)
        check([i for i in range(32) if s.v[f"ROW{i}_N"] == 0] == [reg], "wrong row")
        return s.bus("RB")

    def deselect(self):
        self.s.step(READ_EN=0)
        self.s.drivers_on("RB", 0)

    def latch(self, reg, side):
        s = self.s
        s.step(**{"ASRC_PC" if side == "A" else "BSRC_IMM": 0})
        data = self.select(reg)
        s.pulse(side + "_CLK")
        self.deselect()
        check(s.bus(side) == data, "incorrect operand capture")
        self.activity["read_" + side] += 1
        return s.bus(side)

    def write(self, reg):
        # D must remain driven throughout the setup and write strobes.
        check(0 < reg < 32, "cannot write x0")
        s = self.s
        s.drivers_on("D", 15)
        data = s.bus("D")
        capture_address(s, reg, 1)
        before = s.clock_edges.copy()
        s.pulse("WCLK")
        check(s.clock_edges - before == Counter({f"X{reg}_CLK": 1}), "wrong write clock")
        release(s)
        s.step(WRITE_EN=0)
        check(self.select(reg) == data, f"x{reg} readback")
        self.deselect()
        self.activity["writes_read_back"] += 1
        return data

    def alu(self, source, immediate, *, rhs=None, less=False):
        """A comes from PC or a 574 row. B comes from the immediate input or another row."""
        s = self.s
        s.step(SUB=int(less), **drive("OP", 2 if less else 0, 3))
        if source is None:
            s.step(ASRC_PC=1)
            s.pulse("A_CLK")
            check(s.bus("A") == s.bus("PC"), "PC operand")
        else:
            self.latch(source, "A")
        if rhs is None:
            s.step(BSRC_IMM=1, **drive("IMM", immediate))
            s.pulse("B_CLK")
            check(s.bus("B") == immediate, "immediate operand")
        else:
            self.latch(rhs, "B")
        self.activity["signed_less" if less else "add"] += 1
        return s.bus("RESULT")

    def commit(self, reg=None):
        # Route RESULT through U335..338 onto D, then clock PC or an integer row.
        s = self.s
        s.step(ALU_OE_N=0)
        s.drivers_on("D", 15)
        check(s.bus("D") == s.bus("RESULT"), "writeback transceiver")
        if reg is not None:
            return self.write(reg)
        s.pulse("PC_CLK")
        check(s.bus("PC") == s.bus("D"), "PC writeback")
        release(s)
        self.activity["pc_updates"] += 1

    def beat(self):
        s = self.s
        s.drivers_on("DB", 15)
        s.drivers_on("D", 15)
        check(s.bus("D") == s.bus("DB"), "data bus mismatch")
        mask = sum((1 - s.v[f"OE{i}_N"]) << i for i in range(4))
        self.beats.append(
            {
                "number": len(self.beats) + 1,
                "step": len(self.log) + 1,
                "address": s.bus("ADDR"),
                "data": s.bus("DB"),
                "byte_enable": mask,
                "write": bool(s.v["DIR"]),
                "fetch": bool(s.v["FETCH"]),
            }
        )

    def address(self):
        addr = self.s.bus("ADDR")
        if addr & 3 or not BASE <= addr <= BASE + SIZE - 4:
            raise Unsupported("unaligned or unmapped address " + hex32(addr))
        return addr - BASE

    def fetch(self):
        s = self.s
        s.step(FETCH=1)
        check(s.bus("PC") == s.bus("ADDR"), "address mux")
        offset = self.address()
        read_bus(s, int.from_bytes(self.ram[offset : offset + 4], "little"))
        s.pulse("IR_CLK")
        self.beat()
        check(s.bus("IR") == s.bus("DB"), "IR mismatch")
        release(s)
        s.step(FETCH=0)
        ir = s.bus("IR")
        active = [code for name, code in self.opcodes.items() if s.v[name] == 0]
        if not active:
            raise Unsupported("no major opcode selected")
        check(
            active == [ir & 127] and all(s.v[n] in (0, 1) for n in self.opcodes), "decoder mismatch"
        )
        return ir, active[0]

    def store_word(self, source, rs2, immediate):
        # Lock the base and displacement into A/B. Reuse the single read
        # port for store data while RESULT continues to drive the address.
        s = self.s
        address = self.alu(source, immediate)
        value = self.select(rs2)
        s.step(DIR=1, STORE_OE_N=0)
        s.step(**lane_en(15))
        check(s.bus("ADDR") == s.bus("RESULT") == address, "store address mux")
        check(s.bus("DB") == s.bus("RB") == value, "store data")
        offset = self.address()
        self.beat()
        self.ram[offset : offset + 4] = s.bus("DB").to_bytes(4, "little")
        release(s)
        s.drivers_on("RB", 0)
        self.activity["store_RB"] += 1

    def system(self, csr, f3, rs, rd):
        # Small external fixture for the eight CSR accesses in this window.
        # There is no hardware CSR file or privilege/exception sequencer.
        if (csr, f3) not in {
            (0x304, 1),
            (0x344, 1),
            (0x340, 5),
            (0x305, 1),
            (0x3B0, 1),
            (0x3A0, 1),
            (0xF14, 2),
            (0x300, 3),
        }:
            raise Unsupported("CSR outside boot fixture")
        if csr == 0xF14 and rs:
            raise Unsupported("write to mhartid")
        old = self.csr[csr]
        src = rs if f3 == 5 else self.latch(rs, "A")
        if csr == 0x304:
            self.csr[csr] = src & 0x80
        elif csr == 0x305:
            self.csr[csr] = (src & ~3) | int((src & 3) == 1)
        elif csr == 0x340:
            self.csr[csr] = src
        elif csr == 0x300:
            self.csr[csr] &= ~src
        # MTIP inactive, no PMP regions, hart ID fixed at zero.
        self.csr_events.append(
            {
                "step": len(self.log) + 1,
                "csr": hex(csr),
                "source": hex32(src),
                "old": hex32(old),
                "new": hex32(self.csr[csr]),
            }
        )
        if rd:
            # External fixture drives the old CSR value over the existing bus.
            read_bus(self.s, old)
            return self.write(rd)

    def instruction(self):
        s = self.s
        ir, opcode = self.fetch()
        rd, f3, rs1, rs2 = (ir >> 7) & 31, (ir >> 12) & 7, (ir >> 15) & 31, (ir >> 20) & 31
        source, delta = None, 4
        imm = extend(ir >> 20, 12)
        row = {
            "step": len(self.log) + 1,
            "beat": len(self.beats),
            "pc": hex32(s.bus("PC")),
            "ir": hex32(ir),
        }
        if opcode in (0x6F, 0x67):
            if opcode == 0x67:
                if f3 or rd:
                    raise Unsupported("only unlinked JALR supported")
                name, source, delta = "JALR", rs1, imm
            else:
                name = "JAL"
                if rd:
                    self.alu(None, 4)
                    row[f"x{rd}"] = hex32(self.commit(rd))
                delta = extend(
                    ((ir >> 31) << 20)
                    | (ir & 0xFF000)
                    | ((ir >> 20 & 1) << 11)
                    | (ir >> 21 & 1023) << 1,
                    21,
                )
        elif opcode in (0x17, 0x37) or opcode == 0x13 and not f3:
            name = {0x17: "AUIPC", 0x37: "LUI", 0x13: "ADDI"}[opcode]
            self.alu(
                {0x17: None, 0x37: 0, 0x13: rs1}[opcode], imm if opcode == 0x13 else ir & ~4095
            )
            if rd:
                row[f"x{rd}"] = hex32(self.commit(rd))
        elif opcode == 0x63 and f3 in (4, 5):
            name = "BLT" if f3 == 4 else "BGE"
            less = self.alu(rs1, None, rhs=rs2, less=True)
            check(less in (0, 1) and s.v["SLT"] == less, "invalid compare")
            row["taken"] = bool(less) == (f3 == 4)
            if row["taken"]:
                delta = extend(
                    ((ir >> 31) << 12)
                    | ((ir >> 7 & 1) << 11)
                    | ((ir >> 25 & 63) << 5)
                    | (ir >> 8 & 15) << 1,
                    13,
                )
        elif opcode == 0x23 and f3 == 2:
            name = "SW"
            self.store_word(rs1, rs2, extend(((ir >> 25) << 5) | rd, 12))
            row["store"] = hex32(self.beats[-1]["address"])
        elif opcode == 0x73:
            value = self.system(ir >> 20, f3, rs1, rd)
            name = {1: "CSRRW", 2: "CSRRS", 3: "CSRRC", 5: "CSRRWI"}[f3]
            if rd:
                row[f"x{rd}"] = hex32(value)
        elif opcode == 0x0F and ir == 0x100F:
            name = "FENCE.I"  # synchronous memory, no instruction cache
        else:
            raise Unsupported("instruction outside prefix sequencer")
        if self.alu(source, delta) & 3:
            raise Unsupported("unaligned PC or JALR requiring bit clear")
        self.commit()
        row.update(op=name, next_pc=hex32(s.bus("PC")))
        self.log.append(row)

    def execute(self):
        while len(self.beats) < WINDOW:
            try:
                self.instruction()
            except Unsupported as err:
                self.stopped = {
                    "reason": str(err),
                    "pc": hex32(self.s.bus("PC")),
                    "step": len(self.log) + 1,
                }
                break
        for bus in ("D", "DB", "RB"):
            self.s.drivers_on(bus, 0)


def store_checks(board):
    """Separate instruction stream: Linux zero stores alone cannot validate data selection."""
    offsets = [-2048, -2047, -4, -1, 0, 1, 4, 2044, 2047]
    program = bytearray()
    for offset in offsets:
        raw = offset & 4095
        ir = ((raw >> 5) << 25) | (2 << 20) | (1 << 15) | (2 << 12) | ((raw & 31) << 7) | 0x23
        program.extend(ir.to_bytes(4, "little"))
    cpu = Boot(board, program, b"")
    cases = []
    for i, offset in enumerate(offsets):
        target = BASE + 0x2000 + 4 * i
        value = 0xA55A0001 + 0x1020304 * i
        for reg, data in ((1, target - offset), (2, value)):
            read_bus(cpu.s, data)
            cpu.write(reg)
        cpu.instruction()
        addr = target - BASE
        check(cpu.ram[addr : addr + 4] == value.to_bytes(4, "little"), "nonzero store RAM")
        beat = cpu.beats[-1]
        check(
            beat["write"]
            and not beat["fetch"]
            and beat["byte_enable"] == 15
            and beat["data"] == value
            and beat["address"] == target,
            "nonzero store bus",
        )
        cases.append(
            {
                "rs1": hex32(target - offset),
                "imm": offset,
                "rs2": hex32(value),
                "address": hex32(target),
            }
        )
    return cases


def trace_hash(beats):
    return digest(json.dumps(beats, sort_keys=True, separators=(",", ":")).encode())


def run():
    board, wiring = joined_board()
    image = (ROOT / "linux/Image").read_bytes()
    dtb = (ROOT / "linux/sixtyfourmb.dtb").read_bytes()
    check(len(image) < DTB - BASE and len(dtb) <= BASE + SIZE - DTB, "boot image size")
    cpu = Boot(board, image, dtb)
    cpu.execute()
    # No reference address, instruction, data or control value was loaded
    # until execution finished. Compare every bus field from raw observations.
    reference = json.loads((RESULTS / "boot-pins.json").read_bytes())
    check(reference["passed"], "reference boot failed")
    check(
        reference["inputs"]["image_sha256"] == digest(image)
        and reference["inputs"]["dtb_sha256"] == digest(dtb),
        "reference boot inputs differ",
    )
    check(
        reference["wiring"]["netlist_sha256"] == wiring[0]
        and reference["wiring"]["decoder_sha256"] == wiring[1],
        "reference netlists differ",
    )
    expected = reference["trace"][:WINDOW]
    check([t["number"] for t in expected] == list(range(1, WINDOW + 1)), "trace is not contiguous")
    first = None
    for i, (actual, target) in enumerate(zip(cpu.beats, expected), 1):
        if actual != target:
            first = {"beat": i, "actual": actual, "expected": target}
            break
    passed = cpu.stopped is None and cpu.beats == expected
    stores = [x for x in cpu.beats if x["write"]]
    result = {
        "format": "ttl32.boot74/1",
        "passed": passed,
        "stopped": cpu.stopped,
        "image_sha256": digest(image),
        "dtb_sha256": digest(dtb),
        "netlist_sha256": wiring[0],
        "decoder_sha256": wiring[1],
        "scope": "First contiguous bus window only. Untimed four-state simulation.",
        "testbench": [
            "initial register writes",
            "RAM",
            "CSR effects",
            "FENCE.I ordering",
            "immediate wiring",
            "secondary decode and microsequencing",
        ],
        "packages": len(board["chips"]),
        "reset": dict(cpu.reset_counts),
        "activity_after_reset": dict(cpu.activity),
        "events_including_reset": {
            "stimuli": cpu.s.cycles,
            "delta_steps": cpu.s.waves,
            "ic_evaluations": cpu.s.ops_run,
            "max_delta": cpu.s.delta_max,
        },
        "comparison": {
            "target_beats": WINDOW,
            "observed_beats": len(cpu.beats),
            "matching_prefix": first["beat"] - 1 if first else min(WINDOW, len(cpu.beats)),
            "first_mismatch": first,
            "actual_sha256": trace_hash(cpu.beats),
            "expected_sha256": trace_hash(expected),
            "reference": "results/boot-pins.json",
        },
        "instructions": len(cpu.log),
        "operations": dict(Counter(row["op"] for row in cpu.log)),
        "branches_taken": sum(row.get("taken", False) for row in cpu.log),
        "next_pc": hex32(cpu.s.bus("PC")),
        "stores": len(stores),
        "first_store": hex32(stores[0]["address"]) if stores else None,
        "last_store": hex32(stores[-1]["address"]) if stores else None,
        "csr_testbench_events": cpu.csr_events,
        "independent_sw_cases": store_checks(board),
        "instruction_log": cpu.log,
        "observed_beats": cpu.beats,
    }
    return result


def describe(report):
    c, a, e = report["comparison"], report["activity_after_reset"], report["events_including_reset"]
    status = "通过" if report["passed"] else "未通过"
    notes = report["stopped"] or c["first_mismatch"]
    detail = f"\n停止或首个失配信息为 `{notes}`。\n" if notes else ""
    return f"""# Linux 启动前 {WINDOW} 拍的 74HC 引脚仿真

**{status}，连续匹配 {c['matching_prefix']} / {WINDOW} 个总线事务。** 从 `linux/Image` 的 0x80000000 开始，执行了 {report['instructions']} 条指令和 {report['stores']} 次整字存储。写地址从 `{report['first_store']}` 到 `{report['last_store']}`。下一条 PC 为 `{report['next_pc']}`。后续记录不连续，因此止于首段。
{detail}
先独立执行，再读取 [CircuitCraft 完整启动记录](boot-pins.json) 的 trace 对照序号、指令步号、地址、数据、字节使能、方向和取指标志。[逐条指令与实测总线记录](boot74.json) 包含输入文件摘要、指令地址、跳转去向、写回值及 CSR 访问。观测窗口 SHA-256 为 `{c['actual_sha256']}`。

| 检测项目 | 次数 |
|---|---:|
| 经 ALU 写回 PC | {a.get('pc_updates', 0)} |
| 寄存器写入后经共享读口核对，不含上电初始化 | {a.get('writes_read_back', 0)} |
| 加法，含地址和 PC 更新 | {a.get('add', 0)} |
| 有符号比较 | {a.get('signed_less', 0)} |
| 条件分支成立 | {report['branches_taken']} |
| 器件求值，含上电初始化 | {e['ic_evaluations']:,} |

每条指令通过 PC、地址选择器、外部数据总线、IR 和一级译码。寄存器值只存于 574 模型。SW 把基址和偏移锁存到 A、B，ALU 保持地址，读口再选 rs2，经 245 驱动写数据。内核在这里仅写零。另用 {len(report['independent_sw_cases'])} 条独立 SW 指令验证非零数据、正负偏移及零偏移，均以自然对齐地址写入仿真 RAM，未计入上表。

测试台承担上电写入、RAM、次级译码、立即数拼接、时序、{len(report['csr_testbench_events'])} 次 CSR 访问和无缓存下的 FENCE.I。此段未覆盖普通数据加载、外设、中断或后续用户态。{report['packages']} 片四态模型不含物理传播时延。总线事务计数不代表硬件时钟周期。

在 examples/ttl32 目录执行 `python3 tools/boot74.py --check` 可重新仿真并逐字节核对结果。去掉 `--check` 可重新生成这两份报告。
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="recompute and compare without writing"
    )
    args = parser.parse_args()
    report = run()
    outputs = {"boot74.json": json.dumps(report, indent=2) + "\n", "boot74.md": describe(report)}
    for name, content in outputs.items():
        path = RESULTS / name
        if args.check:
            check(path.read_bytes() == content.encode(), "stale output " + name)
        else:
            path.write_bytes(content.encode())
    c = report["comparison"]
    check(report["passed"], report["stopped"] or c["first_mismatch"] or "incomplete trace")
    print(
        f"PASS {c['matching_prefix']}/{WINDOW} beats, {report['instructions']} instructions, "
        f"{report['stores']} stores, {len(report['independent_sw_cases'])} extra SW cases, "
        f"trace SHA-256 {c['actual_sha256']}"
    )


if __name__ == "__main__":
    main()
