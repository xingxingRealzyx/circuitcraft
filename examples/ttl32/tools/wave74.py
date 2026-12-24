#!/usr/bin/env python3
"""Record four-state pin changes from a single testbench-driven ADD transaction."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
from check74 import (
    MASK,
    OUT,
    Simulator,
    X,
    Z,
    capture_address,
    check,
    drive,
    load_pc,
    pins,
    read_bus,
    read_reg,
    release,
)

RESULTS = Path(__file__).resolve().parents[1] / "results"
CARRY = [f"CARRY{i}" for i in range(4, 32, 4)] + ["COUT"]
RAW = {
    "EXT_DB": ("DB", "TB"),
    "U347_350_A": ("D", 347, "A"),
    "U335_338_B": ("D", 335, "B"),
    "U179_182_Q": ("RB", 179, "Q"),
}


def joined_board():
    raw, dec = [(OUT / f).read_bytes() for f in ("pin-netlist.json", "decode.json")]
    board, decoder = map(json.loads, (raw, dec))
    check(board["parts_sha256"] == decoder["parts_sha256"], "component catalog mismatch")
    check(set(decoder["ports"]["inputs"]) == set(pins("IR", 7)), "unexpected decoder ports")
    check(set(decoder["ports"]["inputs"]) <= set(board["ports"]["outputs"]), "IR not exported")
    for key in ("chips", "passives"):
        board[key].extend(decoder[key])
    board["ports"]["outputs"].extend(decoder["ports"]["outputs"])
    return board, [hashlib.sha256(x).hexdigest() for x in (raw, dec)]


def probes(board):
    groups = {
        "fetch": [
            "PC_CLK",
            "PC",
            "FETCH",
            "ADDR",
            "IR_CLK",
            "IR",
            "VALID32",
            "GROUP0_N",
            "GROUP1_N",
            "GROUP3_N",
            *board["ports"]["outputs"][-12:],
        ],
        "bus": ["DIR", "OE_N", "EXT_DB", "DB", "U347_350_A", "D"],
        "read_port": [
            "RSEL",
            "READ_EN",
            "ROW0_N",
            "ROW1_N",
            "ROW2_N",
            "ROW3_N",
            "U179_182_Q",
            "RB",
            "A_CLK",
            "B_CLK",
            "A",
            "B",
        ],
        "add": ["SUB", "OP", "ADDB", *CARRY, "SUM", "RESULT"],
        "write_port": [
            "ALU_OE_N",
            "U335_338_B",
            "WSEL",
            "WRITE_EN",
            "WADDR_CLK",
            "WA",
            "WEN_Q",
            "WCLK",
            "WRITE3_N",
            "X1_CLK",
            "X2_CLK",
            "X3_CLK",
        ],
    }
    widths = {
        name: 32
        for name in ("PC", "ADDR", "IR", "DB", "D", "RB", "A", "B", "ADDB", "SUM", "RESULT", *RAW)
    }
    widths.update(OE_N=4, RSEL=5, WSEL=5, WA=5, OP=3)
    return groups, widths


def read_probe(sim, name, width):
    # Read the individual driver's contribution BEFORE weak pull-down resolution.
    if name in RAW:
        bus, base, *pin = RAW[name]

        def lane(i):
            if base == "TB":
                key = "TB"
            elif pin[0] == "Q":
                key = f"U{base+i//8}.{1+i%8}Q"
            else:
                key = f"U{base+i//8}.{pin[0]}{1+i%8}"
            return sim.drivers[f"{bus}{i}"][key]

        levels = [lane(i) for i in range(width)]
    else:
        if width == 1:
            nets = [name]
        elif name == "OE_N":
            nets = [f"OE{i}_N" for i in range(4)]
        else:
            nets = pins(name, width)
        check(all(n in sim.drivers for n in nets), f"unknown signal {name}")
        levels = [sim.v[n] for n in nets]
    return "".join("01xz"[v] for v in reversed(levels))


class Scope(Simulator):
    def __init__(self, board):
        self.tracing = False
        super().__init__(board)
        self.groups, self.widths = probes(board)
        self.frames, self.marks = [], []
        self.tracing = True
        self.sample()

    def mark(self, label):
        self.marks.append((len(self.frames), label))

    def resolve(self, updated):
        super().resolve(updated)
        # One frame per external stimulus or simultaneous package update, even
        # if none of the observed nets changed. The initial state is settled.
        if self.tracing:
            self.sample()

    def sample(self):
        self.frames.append(
            {
                n: read_probe(self, n, self.widths.get(n, 1))
                for group in self.groups.values()
                for n in group
            }
        )

    def vcd(self):
        lines = [
            "$version TTL32 check74 four-state event simulation $end",
            "$comment Unitless delta index only. No physical timescale. $end",
            "$scope module ttl32 $end",
            "$var integer 32 ! delta_index $end",
        ]
        ids = {}
        for group, signals in self.groups.items():
            lines.append(f"$scope module {group} $end")
            for name in signals:
                code = f"v{len(ids)}"
                ids[name] = code
                width = self.widths.get(name, 1)
                suffix = f" [{width-1}:0]" if width > 1 else ""
                lines.append(f"$var wire {width} {code} {name}{suffix} $end")
            lines.append("$upscope $end")
        lines.extend(["$upscope $end", "$enddefinitions $end"])
        prior = {}
        for delta, frame in enumerate(self.frames):
            lines.append(f"#{delta}")
            if not delta:
                lines.append("$dumpvars")
            lines.append(f"b{delta:b} !")
            for name, bits in frame.items():
                if prior.get(name) != bits:
                    lines.append((bits if len(bits) == 1 else f"b{bits} ") + ids[name])
            if not delta:
                lines.append("$end")
            prior = frame
        return "\n".join(lines) + "\n"


def testbench(board):
    s = Scope(board)
    check(all(s.v[n] == X for n in pins("IR")), "IR reset unexpectedly")
    s.mark("读未初始化的 x3，观察 Q 和 RB 的未知值")
    s.step(**drive("RSEL", 3, 5))
    s.step(READ_EN=1)
    s.drivers_on("RB", 15)
    check(all(s.v[n] == X for n in pins("RB")), "x3 unexpectedly initialized")
    s.step(READ_EN=0)
    s.mark("读取 x0 到 B，建立进位测试的初始条件")
    read_reg(s, 0, "B", 0)
    for reg, value in ((1, MASK), (2, 1)):
        s.mark(f"通过外部数据总线写入 x{reg} = 0x{value:08X}")
        capture_address(s, reg, 1)
        read_bus(s, value)
        s.pulse("WCLK")
        release(s)
        s.step(WRITE_EN=0)

    s.mark("从外部总线装入 PC，选择取指地址")
    load_pc(s, 0x80000000)
    s.step(FETCH=1)
    check(s.bus("ADDR") == 0x80000000, "fetch address")
    s.mark("外部存储器送出 0x002081B3，IR 锁存，译码拉低 OP33_N")
    memory = {0x80000000: 0x002081B3}  # ADD x3,x1,x2
    read_bus(s, memory[s.bus("ADDR")])
    s.pulse("IR_CLK")
    release(s)
    inst = s.bus("IR")
    check(inst == memory[s.bus("ADDR")], "wrong instruction")
    outputs = [n for n in board["ports"]["outputs"] if n.startswith("OP")]
    check(all(s.v[n] == int(n != "OP33_N") for n in outputs), "incorrect decode")
    check((inst >> 25) == 0 and ((inst >> 12) & 7) == 0, "not ADD")
    src1, src2, dest = (inst >> 15) & 31, (inst >> 20) & 31, (inst >> 7) & 31
    s.mark("从共享读口读取 x1 到 A，此时 B 仍为零")
    s.step(FETCH=0, SUB=0, **drive("OP", 0, 3))
    read_reg(s, src1, "A", MASK)
    check(s.bus("RESULT") == MASK and all(s.v[n] == 0 for n in CARRY), "carry baseline")
    s.mark("读取 x2 到 B，跨越 8 片加法器，结果经选择器输出")
    start = len(s.frames)
    read_reg(s, src2, "B", 1)
    check(s.bus("RESULT") == s.bus("SUM") == 0 and s.v["COUT"] == 1, "add result")
    rises = []
    for name in CARRY:
        positions = [i for i in range(start, len(s.frames)) if s.frames[i][name] == "1"]
        check(positions and positions == list(range(positions[0], len(s.frames))), "bad carry")
        rises.append(positions[0])
    check(rises == list(range(rises[0], rises[0] + 8)), "carry order")
    s.mark("锁存目的地址，启用 ALU 输出，向 x3 写回零后释放 D")
    capture_address(s, dest, 1)
    s.step(ALU_OE_N=0)
    s.drivers_on("D", 15)
    check(s.bus("D") == 0, "bad write data")
    s.pulse("WCLK")
    release(s)
    s.step(WRITE_EN=0)
    check(
        {n: cnt for n, cnt in s.clock_edges.items() if n.startswith("X")}
        == {"X1_CLK": 1, "X2_CLK": 1, "X3_CLK": 1},
        "write edge mismatch",
    )
    s.mark("读回 x3，检查有源驱动为零，再关闭读口")
    s.step(**drive("RSEL", dest, 5))
    s.step(READ_EN=1)
    s.drivers_on("RB", 15)
    check(s.bus("RB") == 0 and s.frames[-1]["U179_182_Q"] == "0" * 32, "x3 readback")
    s.step(READ_EN=0)
    for bus in ("DB", "D", "RB"):
        s.drivers_on(bus, 0)
        check(s.bus(bus) == 0, "weak pull-down")
    check(all(s.frames[-1][n] == "z" * 32 for n in RAW), "unreleased drivers")
    return s, rises


def explain(s, rises, digests):
    def at(name, value):
        return next(i for i, f in enumerate(s.frames) if f[name] == value)

    marks = "\n".join(f"| {i} | {note} |" for i, note in s.marks)
    return f"""# 74HC 单条 ADD 引脚波形

[打开 VCD](pins.vcd) 查看 `ADD x3,x1,x2`。外部测试台提供存储器和控制脉冲，指令寄存器、一级译码、共享读口、加法器、写回与读回均由两份网表的 355 片逻辑器件仿真。这里记录独立测试向量，不代表 Linux 启动时的指令轨迹。

**横轴为无量纲 delta 序号。** 共 {len(s.frames)} 帧，0 为初始稳态。每次外部激励或一轮器件同步更新推进一格。文件未指定物理时间单位。若查看器默认显示时间，请以 `ttl32.delta_index` 为准。不能用它推算主频或建立保持时间。

| 起始 delta | 事件 |
|---:|---|
{marks}

IR 在 {at('IR', f'{0x002081B3:032b}')} 锁存，OP33_N 在 {at('OP33_N', '0')} 变为低电平。放大 `add` 分组的 {rises[0]}–{rises[-1]}，可看到 U9 至 U16 的 CARRY4、CARRY8、CARRY12、CARRY16、CARRY20、CARRY24、CARRY28、COUT 依次从 0 变为 1，SUM 每次多清零四位。RESULT 在 {at('RESULT', '0'*32)} 归零，X3_CLK 在 {at('X3_CLK', '1')} 上升。

`x` 表示未知，`z` 表示高阻。观察 `read_port.U179_182_Q`，x3 初读为未知，写回后在 {at('U179_182_Q', '0'*32)} 有源驱动零，最后在 {len(s.frames)-1} 释放为高阻。RB、D、DB 有弱下拉，所有驱动释放后仍读作零。可同时检查 `bus.EXT_DB`、`bus.U347_350_A` 和 `write_port.U335_338_B` 的驱动状态。

在 examples/ttl32 目录运行 `python3 tools/wave74.py --check` 可重放并逐字节验证两个结果文件。去掉 `--check` 可重新生成。

| 输入网表 | SHA-256 |
|---|---|
| [数据通路](../hardware/pin-netlist.json) | `{digests[0]}` |
| [一级译码](../hardware/decode.json) | `{digests[1]}` |
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare without changing any file")
    args = parser.parse_args()
    board, digests = joined_board()
    scope, rises = testbench(board)
    data = scope.vcd().encode()
    files = {"pins.vcd": data, "pins.md": explain(scope, rises, digests).encode()}
    for name, payload in files.items():
        path = RESULTS / name
        if args.check:
            check(path.read_bytes() == payload, f"{path} differs from simulation output")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
    print(
        f"PASS {len(scope.frames)} frames, carry deltas {rises}, VCD SHA-256 {hashlib.sha256(data).hexdigest()}"
    )


if __name__ == "__main__":
    main()
