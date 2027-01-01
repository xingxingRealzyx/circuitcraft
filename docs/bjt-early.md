# BJT 的 Early 效应

固定基极偏置，改变集电极供电，观察输出电流随电压的变化。[正向 NPN 示例](../examples/semiconductors/bjt-early.cir)将电源从 1.2 V 扫到 4.2 V，2 V 工作点的集电极电流约 11.249 mA。[反向 PNP 示例](../examples/semiconductors/bjt-early-reverse.cir)将负电源接到发射极负载，集电极经 0 V 电流探针接地。−2 V 工作点流入集电极的电流约 3.084 mA。两个示例都使用合成模型。

```sh
cargo build --release --locked
target/release/circuitcraft solve examples/semiconductors/bjt-early.cir
target/release/circuitcraft solve examples/semiconductors/bjt-early-reverse.cir
```

## 模型与参数

```spice
.model np NPN(IS=1f BF=120 BR=4 VAF=45 VAR=12 IKF=10m IKR=5m TF=1.5n TR=4n)
```

`VAF` 和 `VAR` 分别表示正向、反向 Early 电压，单位为 V。各项可独立启用。输入正值时要求倒数有限，省略或置零时对应的倒数取零。未指定这些参数的旧模型保持[原高注入关系](semiconductor-p2.md)。[实例参数研究](active-study.md)可分别对已启用的 `VAF` 和 `VAR` 设置容差及温漂，保持共享同一模型卡的其他实例不变。

下面采用 NPN 极性。PNP 先反转两个结电压，最后反转端口电流和电荷。令 f 和 r 分别为 BE 和 BC 结的理想电流。关闭的项直接从公式中省略。

```text
D   = 1 − Vbc/VAF − Vbe/VAR
qb  = [1/2 + sqrt(1/4 + f/IKF + r/IKR)] / D
Ic  = (f − r)/qb − r/BR
Ib  = f/BF + r/BR
Qbe,diff = TF f/qb
Qbc,diff = TR r
```

正向 Early 效应通过 BC 结电压改变基区电荷。反向 Early 效应通过 BE 结电压起作用。两者与高注入共同决定传输电流。交流线性化和瞬态迭代都对两个结电压求导，包含集电极电压对正向扩散电荷的影响。耗尽电荷仍按各自的结参数单独计算。

若 D 或根号内的量非正，求解器报告基区电荷超出模型定义域。此模型未覆盖准饱和、偏压相关渡越时间和自热。

## 独立验证

```sh
cargo test --release --locked --test bjt_early
python3 -B tools/check_semiconductor.py --matrix dense --ngspice ngspice
python3 -B tools/check_semiconductor.py --matrix sparse --ngspice ngspice
```

[数值测试](../tests/bjt_early.rs)分别扰动 BE、BC 偏压，用中心差分核对电流与电荷对交流实部、虚部的贡献。固定 Vbe、反偏 BC 结并关闭高注入时，集电极电流斜率近似为 `(f + IS)/VAF`。令集电极电压线性上升，可直接核算额外的基极充电电流 `TF × f × (dVc/dt) / VAF`。反向测试单独开启 `VAR`，以发射极电压为扫描变量。

[外部对照工具](../tools/check_semiconductor.py)使用 ngspice 47 运行同一模型卡，比较工作点、直流扫描、交流复数响应和瞬态。参考瞬态最大步长为 2 ps，线性插值到原生输出时间。每个例子的输出节点电压和独立 0 V 探针电流各比较 1、61、61、1,101 个值。反向例子的输出节点在发射极。下表汇总两种矩阵后端的最大绝对差，限值沿用 5 µV 和 200 nA。

| 算例 | 输出电压 | 集电极电流 |
|---|---:|---:|
| 正向 NPN | ≤ 0.967 µV | ≤ 43.96 nA |
| 反向 PNP | ≤ 0.122 µV | ≤ 7.28 nA |

两个例子合计每后端 16 项、4,896 个采样值。连同既有四个半导体示例，每后端共 42 项、12,722 个采样值。对照反映给定模型和激励下的数值一致性，实际器件仍需实测标定。
