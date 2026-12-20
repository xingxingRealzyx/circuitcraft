# 参数研究

一个研究包含一份 SPICE 网表、一个测量目标和一组试验条件。求解器先算独立的标称波形，再为每组参数从原始偏置条件重新求解。试验间不继承上一次的波形、牛顿初值或自适应步长。

## 从分压器开始

```sh
cargo build --locked --release
target/release/circuitcraft check-study examples/divider-study.json
target/release/circuitcraft study - < examples/divider-study.json > target/divider.json
```

[样例](../examples/divider-study.json)中，输入 3.3 V，R1、R2 均为 10 kΩ、容差 ±5%。标称输出 1.65 V。取两只电阻的四种端点组合，按 `3.3 × R2 / (R1 + R2)` 得到 1.65、1.5675、1.7325、1.65 V。示例合格区间为 1.6 至 1.7 V，四组中两组合格。角点通过比例不能用来预测量产良率。

Rust 使用 `circuitcraft::study::check(&str)` 和 `circuitcraft::study::solve(&str)`，参数为完整 JSON 原文。两条 CLI 命令都能用文件名或 `-` 读标准输入。

## 请求

- `netlist` 为带标题、单条分析指令和 `.end` 的网表。可选工作点、直流扫描、交流或瞬态。
- `target` 与 `study.probe` 配对。使用 `voltage` 时填节点名，使用 `current` 时填支路名。电压对节点 0，支路电流为流入首端的电流。标识符按 ASCII 忽略大小写。
- `study.parts` 非空且位号不可重复。每项指定 `reference` 和百分数 `tolerance_pct`，如 5 表示 ±5%。仅可改变 R、L、C 的正值，容差大于 0 且小于 100。展开后的层级名例如 `R:X1:R3`，仅改变该实例。PCBCraft 调用时限定为图上已核对的被动器件，不能改写库内子电路。
- `study.measure` 为 `last`、`min` 或 `max`。使用输出采样顺序，反向直流扫描的末点是最后实际计算的源值。交流取复数模，其余保留符号。瞬态极值只覆盖输出轴，可能漏掉点间峰值。
- `study.lower` 和 `study.upper` 各自可选，单位为 V 或 A，含端点。只判断选定的测量值。若需验证整段波形都位于一个区间，应分别对最小值检查下限、对最大值检查上限。

| study.kind | 可变器件数 | 专用参数 | 每个器件如何取值 |
| --- | ---: | --- | --- |
| `sweep` | 1 | `points` 为 2 至 1001 | 围绕标称值，在 ± 容差范围等距取点，包含两端。偶数点不含中点 |
| `corners` | 1 至 8 | 无 | 枚举全部 2ⁿ 个端点组合。按数组顺序，第一个器件变化最快，从下限开始 |
| `monte_carlo` | 1 至 32 | `samples` 为 2 至 4096，`seed` 为 0 至 4294967295 的整数 | 在每个器件的范围内分别做独立均匀采样 |

专用参数不能混用。角点不保证覆盖非单调电路的内部极值。均匀独立模型没有考虑批次相关、温漂和器件偏压特性。

### 复现随机样本

每个偏移由固定种子、行序和列序决定。算法版本 `circuitcraft.uniform/1` 下，行列都从 0 起算。使用 Python 标准库可独立复算。

```python
import hashlib
import struct

def draw(seed, row, column, nominal, tolerance_pct):
    data = b"circuitcraft.uniform/1" + struct.pack(">III", seed, row, column)
    digest = hashlib.sha256(data).digest()
    offset = (int.from_bytes(digest[:8], "big") >> 11) / 2**52 - 1
    return nominal * (1 + tolerance_pct / 100 * offset)
```

例如种子 42 的首行首列，10 kΩ、±5% 对应 10400.311308 Ω。改变器件顺序会改变各自使用的随机序列。只增加样本数时前面的取值保持不变。

## 结果与限制

[噪声分析](noise.md)请使用 `solve` 单独运行。参数研究暂不接受 `.noise`，避免将频谱密度或带内有效值当成普通电压、电流波形。

从 0.5.0 起，`check-study` 与 `study` 均接受 [`--matrix auto|dense|sparse`](matrix.md)。例如 `target/release/circuitcraft study --matrix sparse examples/divider-study.json`。预检的 `matrix`、研究报告的 `matrix` 和 `nominal.matrix` 记录同一规模和后端。各组独立建立求解器，改变 RLC 数值后重新分解。

`check-study` 返回 `circuitcraft.study-check/1`。其中 `runs` 为样本组数，`samples` 为每组的输出点数。`study` 返回 `circuitcraft.study/1`。两者的 `input_sha256` 对输入 JSON 的原始字节计算，`nominal.input_sha256` 仅对网表原文计算。

- `nominal` 是可独立复核的完整标称报告，格式与 `solve` 相同。
- `study_result.nominal` 与 `unit` 为标称测量值及单位。每行 `rows[].values_si` 按请求中的器件顺序列出 Ω、H、F 数值，`value` 为本次测量，`pass` 是合格判定。
- `summary` 给出样本最小、最大、均值、总体标准差、P05、P50、P95 和合格数 `passed`。分位数在升序数组的 `q × (N − 1)` 位置线性插值。未设限时 `pass`、`passed` 为 null。统计不计额外的标称解。
- JSON 请求最多 6 MiB，其中网表最多 2 MiB。保留单次求解的矩阵及采样限制。包括标称解在内，整批最多 200 万个输出点，按节点与元件数合计最多 3200 万个采样值，瞬态内部最多 400 万次试步。每次只保留一组临时波形。失败时返回错误，停止整个研究，不把已完成行当成完整统计。
- [自动测试](../tests/study.rs)核对分压、瞬态 RC、交流 RL、反向直流、层级隔离、重复性和中途奇异矩阵。
