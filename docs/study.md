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

- `netlist` 为带标题、单条分析指令和 `.end` 的网表。可选工作点、直流扫描、交流、瞬态或噪声。
- `target` 与 `study.probe` 配对。使用 `voltage` 时填节点名，使用 `current` 时填支路名。电压对节点 0，支路电流为流入首端的电流。标识符按 ASCII 忽略大小写。
- `study.parts` 在温度研究中可省略，其余模式至少指定一列，位号与参数组合不可重复。每项指定 `reference` 和百分数 `tolerance_pct`，如 5 表示 ±5%。省略 `parameter` 时只改变正值 R、L、C，也可[显式指定有源参数](active-study.md)。除纯温漂列外，容差大于 0 且小于 100。展开后的层级名例如 `R:X1:R3`，仅改变该实例。PCBCraft 调用时限定为图上已核对的被动器件，不能改写库内子电路。
- `study.measure` 在常规研究中为 `last`、`min` 或 `max`。使用输出采样顺序，反向直流扫描的末点是最后实际计算的源值。交流取复数模，其余保留符号。瞬态极值只覆盖输出轴，可能漏掉点间峰值。瞬态还可测量阈值时间。
- `study.lower` 和 `study.upper` 各自可选，单位为 V、A 或阈值测量的秒，含端点。只判断选定的测量值。若需验证整段波形都位于一个区间，应分别对最小值检查下限、对最大值检查上限。

| study.kind | 可变参数列数 | 专用参数 | 每个器件如何取值 |
| --- | ---: | --- | --- |
| `sweep` | 1 | `points` 为 2 至 1001 | 围绕标称值，在 ± 容差范围等距取点，包含两端。偶数点不含中点 |
| `corners` | 1 至 8 | 无 | 枚举全部 2ⁿ 个端点组合。按数组顺序，第一个器件变化最快，从下限开始 |
| `monte_carlo` | 1 至 32 | `samples` 为 2 至 4096，`seed` 为 0 至 4294967295 的整数 | 默认独立均匀采样，相关矩阵见下文 |
| `worst_case` | 1 至 8 | `points` 可取 3 至 17 的奇数，默认 3 | 枚举每列含标称值和上下限的等距组合，第一列变化最快 |
| `temperature` | 0 至 32 | `temperatures_c` 为 2 至 101 个严格递增温度 | 逐温度重算，范围为 −100 至 300 °C |

所有研究都可给定 `temperatures_c` 和 `workers`。`points`、`samples`、`seed` 及 `correlation` 必须与模式匹配。

## 容差与温度联合验证

```sh
target/release/circuitcraft study examples/reliability/hot-switch.json
target/release/circuitcraft study examples/reliability/matched-divider.json
target/release/circuitcraft study examples/reliability/enable-delay.json
```

- [负载开关](../examples/reliability/hot-switch.json)沿用 30 mΩ 方案。`worst_case` 用 5 档电源电压、5 档导通电阻、5 档负载和 3 个温度做 375 次试验。假设导通电阻每升高 1 °C 增加 4000 ppm，结果 373 行通过。在 85 °C、4.85 V、1.1 A 和 48.048 mΩ 下，输出 4.7971472 V，比 4.8 V 下限低 2.8528 mV。热系数是示例假设。
- [匹配分压器](../examples/reliability/matched-divider.json)给两只电阻设定 0.9 的相关性。1024 组样本依次在 −40、27、85 °C 重算。三温合计 2969/3072 行通过，全部温度都合格的样本有 983/1024 组。省略相关矩阵后降为 522/1024 组。选型时须依据实测或厂方统计设定相关性。有限样本通过率不能直接解释为产品良率。
- [使能延时](../examples/reliability/enable-delay.json)用 `first_rise` 和 `threshold=2` 测量 RC 节点第一次上升至 2 V 的时间。12 组角点中的最慢组合是 −40 °C 两列正偏差，约 1.04525 ms，超过 1.04 ms 上限约 5.25 µs。`first_fall` 对下降沿同理。阈值单位为 V 或 A，时间按相邻输出点线性插值，从瞬态起点计秒。首点须严格位于预期边沿之前的一侧，任何一行未捕获穿越都会返回错误。缩短输出间隔有助于检查事件是否漏采。

`worst_case` 搜索离散网格中的最差值。一般电路的全局极值可能位于网格之间。测试中的谐振电路四个端点全过，增加中点后可以发现超限。输出 `study_result.worst_case` 也适用于角点、扫描、温度和随机样本。`min_row` 和 `max_row` 使用从 1 开始的行号，极值相同时取第一行。`margin` 为最小值减下限和上限减最大值中更小者，负数表示超限，`limiting_row` 指向该行。没有限值时两项均为空。

### 相关容差

`monte_carlo` 的 `correlation` 为按 `parts` 顺序排列的对称方阵，主对角为 1，其他值在 [−1, 1] 内。它指定均匀相对偏差之间的目标 Pearson 相关系数。负标称值与正标称值的实际 SI 数值相关性符号相反。完全匹配与完全反相关分别可设为 1、−1。省略矩阵或提供单位阵时保持原独立样本流。

实现按[高斯 copula 的相关映射](https://web.njit.edu/~marvin/papers/rismc-mv-ress-final.pdf#page=23)将每个相关系数 ρ 换算成潜在正态相关系数 `2 sin(πρ/6)`。转换后的矩阵必须半正定。程序不自动修补不相容的矩阵。用下文的独立均匀流第 2j、2j+1 两列做 Box–Muller 变换，经下三角因子混合，再用标准正态累积分布还原均匀偏差。样本相关系数会有统计误差。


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

## 温度与带内噪声

```sh
target/release/circuitcraft study examples/power/temperature.json
target/release/circuitcraft study examples/power/noise.json
target/release/circuitcraft study examples/power/active-study.json
```

- 顶层 `.temp 85` 指定标称工作温度，默认 27 °C。温度研究每行覆盖工作温度，从原始模型重新计算，将试验温度写入 `temperature_c`。网表声明的温度仍用于独立标称解。温度是最外层循环。同一组参数偏差在各温度复用，展开网表乘温度点数不得超过 64 MiB。
- R、L、C 支持 `TC1` 和 `TC2`。标称值乘以 `1 + TC1 × ΔT + TC2 × ΔT²`，ΔT 为相对 27 °C 的差值。缺省系数为零。无源值必须保持正且有限。
- 结热电压按 kT/q，饱和电流按温度比、EG 和 XTI 调整。二极管可显式指定 EG、XTI 和串联 RS。BJT 双结和 MOS 体结按内置近似处理。MOS 沟道 VTO/KP、BJT BF/BR、运放参数、寄生电容及开关电阻没有自动温漂。未求结温或自热。结果恒定也可能来自这些模型限制。
- 每列可设 `tc_ppm_per_c`（相对系数，ppm/°C）及 `drift_si_per_c`（绝对系数，参数单位/°C）。ΔT 从 27 °C 算起。先算 `中心值 = 基值 × (1 + tc_ppm_per_c × 10⁻⁶ × ΔT) + drift_si_per_c × ΔT`，再乘 `1 + tolerance_pct / 100 × 偏差`。RLC 的基值包含网表的 TC1/TC2，避免重复指定同一温漂。二极管 IS 和 N 在 27 °C 参考参数上改动后再换算到工作温度。禁止越零或改变参数符号。`kind=temperature` 中的列必须给 `tolerance_pct=0` 和至少一种非零温漂。
- [噪声分析](noise.md)须有非零带宽。测量 `output_noise_rms` 时 `probe` 选 voltage，目标填 .noise 的输出正端，负端由网表定义。测量 `input_noise_rms` 时目标为所选输入源位号，电压源选 voltage、电流源选 current。零增益下的未定义输入等效噪声会使整批报错。
- 1 mA 二极管示例从 −40 °C 的 0.7722 V 降至 125 °C 的 0.4778 V。噪声示例的 4 组容差角点有 2 组低于 430 nV RMS 上限。

## 结果与限制

从 0.5.0 起，`check-study` 与 `study` 均接受 [`--matrix auto|dense|sparse`](matrix.md)。例如 `target/release/circuitcraft study --matrix sparse examples/divider-study.json`。预检的 `matrix`、研究报告的 `matrix` 和 `nominal.matrix` 记录同一规模和后端。各组独立建立求解器，按本次实例值重新分解。

`check-study` 返回 `circuitcraft.study-check/1`。其中 `runs` 为样本组数，`samples` 为每组的输出点数。`study` 返回 `circuitcraft.study/1`。两者的 `input_sha256` 对输入 JSON 的原始字节计算，`nominal.input_sha256` 仅对网表原文计算。

- `nominal` 是可独立复核的完整标称报告，格式与 `solve` 相同。
- `study_result.nominal` 与 `unit` 为标称测量值及单位。每行 `rows[].values_si` 按请求列序列出实际 SI 数值，无参数列时为空数组，`value` 为本次测量，`pass` 是合格判定。
- `summary` 给出样本最小、最大、均值、总体标准差、P05、P50、P95 和合格数 `passed`。分位数在升序数组的 `q × (N − 1)` 位置线性插值。未设限时 `pass`、`passed` 为 null。统计不计额外的标称解。
- 给定温度时，`temperature_summary.by_temperature` 分温度统计，`combinations` 为每个温度的组合数，`passed_at_all_temperatures` 统计同一组合跨全部温度通过的数量，未设限时为空。
- `study.workers` 取 1 至 8，默认 1。预检与结果中的 `workers` 为实际使用数，最多等于行数。并行时各线程独立建立电路和求解器，按固定行序合并。全部线程与标称解共用瞬态试步预算。瞬态样例改成 `kind=monte_carlo`、`samples=96`、`seed=77`，可比较 1 和 4 个线程在同一组 288 个工况下的输出。
- 合并温度后至多 65,536 行，参数值总数至多 524,288 个。
- JSON 请求最多 6 MiB，其中网表最多 2 MiB。保留单次求解的矩阵及采样限制。包括标称解在内，整批最多 200 万个输出点，按节点与元件数合计最多 3200 万个采样值，瞬态内部最多 400 万次试步。每个线程仅保留一组临时波形。失败时返回错误，停止整个研究，不把已完成行当成完整统计。
- [自动测试](../tests/study.rs)核对分压、瞬态 RC、交流 RL、反向直流、层级隔离、重复性和中途奇异矩阵。[联合验证](../tests/reliability.rs)核对跨温样本追踪、匹配与反相关、温漂、内部谐振极值、边沿插值和线程一致性。

开发版保留原 JSON 请求。Rust 调用方直接构造结构体时，旧调用请为新增的可选字段填写 `None`，并处理新增的 `WorstCase`、`FirstRise`、`FirstFall` 枚举分支。
