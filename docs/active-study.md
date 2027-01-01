# 有源器件实例参数研究

[5 V 负载开关](../examples/power/active-study.json)演示了如何联合检查电源、开关和负载的容差。输入电压为 5 V ±3%，导通电阻为 50 mΩ ±30%，负载电流为 1 A ±10%。要求输出在 4.8 至 5.2 V 之间。

```sh
cargo build --release --locked
target/release/circuitcraft check-study examples/power/active-study.json
target/release/circuitcraft study examples/power/active-study.json
```

输出可用 `Vout = VIN − RON × ILOAD` 独立核算。标称输出 4.95 V，8 个角点中 6 个通过，范围为 4.7785 至 5.1185 V。两组欠压都发生在输入为 4.85 V、导通电阻为 65 mΩ 时。按最大电流 1.1 A 反推，要满足 4.8 V 下限，导通电阻上限约为 45.45 mΩ，还应为走线和连接器留出压降裕量。示例只计理想恒流负载与开关电阻，角点通过比例不能预测量产良率。

[调整版](../examples/power/active-study-30m.json)只把导通电阻标称值降到 30 mΩ，保持容差和判据不变。用 `target/release/circuitcraft study examples/power/active-study-30m.json` 复算，8 个角点全部通过，范围为 4.8071 至 5.1311 V。最坏情况下只剩 7.1 mV 裕量。30 mΩ 是选型目标，尚未绑定具体料号。

## 指定参数

沿用[参数研究](study.md)的 `sweep`、`corners`、`monte_carlo`、种子和结果结构。给 `study.parts` 的每一列指定实例、参数和相对容差即可。例如以下两列可一起用于二极管的四角点分析。

```json
[
  {"reference":"D:X1:D1","parameter":"IS","tolerance_pct":20},
  {"reference":"D:X1:D1","parameter":"N","tolerance_pct":5}
]
```

- 位号和参数名按 ASCII 忽略大小写。同一实例可有多个不同参数，禁止重复同一列。只改变指定实例，不会改写共享的 `.model` 或其他子电路实例。内部 `@` 支路保留给求解器。
- 省略 `parameter` 仍只改变正值 R、L、C。扫描允许一列，角点最多 8 列，蒙特卡洛最多 32 列。每行的 `values_si` 按输入列序给出实际参数。默认独立取样，列顺序影响随机序列。也支持[相关容差与温度联动](study.md#容差与温度联合验证)。
- 除纯温漂列外，`tolerance_pct` 必须大于 0 且小于 100。每列按 `标称值 × (1 + 相对偏差)` 计算，零标称值无法指定百分比容差。负偏置和负阈值保留符号，例如 −5 V 的 ±10% 扫描从 −4.5 V 到 −5.5 V。

| 实例 | `parameter` | 数值和适用范围 |
| --- | --- | --- |
| R、L、C | 省略或 `value` | 工作温度下的 Ω、H、F |
| 独立 V、I | `DC` | 非零直流值，单位 V 或 A。拒绝带 PULSE、SIN、PWL 波形或被本次 `.dc` 扫描的源。交流和噪声分析只改直流偏置，保留交流激励 |
| SW、VSWITCH | `RON`、`ROFF` | Ω。延用开关模型的控制阈值及过渡形式 |
| D | `IS`、`N`、`RS` | 27 °C 饱和电流 A、发射系数、串联电阻 Ω。RS 须原本大于零，同步更新该实例的内部串联支路 |
| NPN、PNP | `BF`、`BR` | 正向、反向电流增益 |
| NMOS、PMOS | `BETA`、`VTO`、`LAMBDA` | 有效 `KP × W / L`（A/V²）、有符号阈值 V、沟道长度调制系数 1/V。BETA 直接改变该实例的有效系数，保持几何尺寸与寄生参数不变 |
| OPAMP | `AOL`、`GBW`、`ROUT` | 线性开环增益、增益带宽积 Hz、输出电阻 Ω。GBW 适用于交流、瞬态和噪声分析 |
| OPAMP | `EN`、`IN`、`FCORNER` | 输入电压噪声 V/√Hz、电流噪声 A/√Hz、电压噪声转角频率 Hz，仅用于 `.noise` |
| NPN、PNP | `IKF`、`IKR` | 正反向高注入拐点电流 A，原模型需已启用该参数 |
| NPN、PNP | `VAF`、`VAR` | [正反向 Early 电压](bjt-early.md)，单位 V，原模型需已启用该参数 |
| NMOS、PMOS | `NFACTOR` | 弱反型斜率因子，要求所有试验值在 1 至 10 内 |

## 温度和求解边界

网表的 `.temp` 指定独立标称解温度，默认 27 °C。可用 `temperatures_c` 覆盖各组工作温度。每行先在 27 °C 的原始二极管模型上一起修改 IS、N，再按该行的 N 和原有 EG、XTI 重新换算工作温度下的饱和电流。RLC 的变化按已经应用 TC1、TC2 的数值计算。BJT 的结电流按温度模型处理，BF、BR、MOS 沟道参数、开关电阻和运放参数的额外温漂可逐列设定 `tc_ppm_per_c` 或 `drift_si_per_c`。

运放每行按 `τ = AOL / (2π × GBW)` 重算主极点。仅修改 AOL 时保持原 GBW。预检会组合检查各实例端点的派生系数是否可表示。正式求解仍可能出现非收敛或奇异矩阵，此时整批报错，不输出残缺统计。恒定的结果也可能是所选工作点对某参数不敏感，例如始终导通的 SW 与 ROFF 无关。瞬态极值只反映输出采样点。

[自动测试](../tests/active_study.rs)覆盖高温二极管、层级电源初值、双向晶体管增益、开关、MOS、运放频响和噪声，并检查冲突参数及极端组合的预检错误。
