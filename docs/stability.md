# 反馈环路的交流裕度

先在网表中断开要观察的反馈环路，保留负载及直流偏置，指定一路小信号激励。CircuitCraft 以两个节点相对地的电压计算返回比，给出扫频内的单位增益穿越、相位穿越及对应裕度。工具不自动断环，也不判定闭环稳定性。

## 从三极点电路开始

```sh
cargo build --release --locked
target/release/circuitcraft stability examples/stability/three-pole.json > target/three-pole.json
target/release/circuitcraft stability --matrix sparse - < examples/stability/low-margin.json > target/low-margin.json
cargo test --locked --test stability
```

[三极点基准](../examples/stability/three-pole.json)和[增益提高后的对照](../examples/stability/low-margin.json)均为三个缓冲隔离的同频极点。令单级极点频率 fp 为 1 kHz，返回比 L = K/(1+jf/fp)³。理论单位增益频率为 fp × √(K^(2/3) − 1)，相位到 −180° 的频率为 fp × √3。每十倍频程采样 100 点，得到下表。

| K | 单位增益频率 | 相位裕度 | −180° 频率 | 增益裕度 | 状态 |
| --- | ---: | ---: | ---: | ---: | --- |
| 4 | 1,232.8 Hz | 27.14° | 1,732.1 Hz | 6.02 dB | margins_available |
| 16 | 2,312.9 Hz | −19.85° | 1,732.1 Hz | −6.02 dB | review |

## 设置与读数

使用 `circuitcraft::stability::solve`、`solve_with_backend` 或以上 CLI 命令。JSON 请求限 4 MiB，网表限 2 MiB。报告格式为 `circuitcraft.stability/1`，包含请求及网表摘要、矩阵、温度、探针、极性、频响和诊断。

| 字段 | 设置 |
| --- | --- |
| `netlist` | 网表只使用一条 `.ac`，至少三个不同频率。仅一个独立交流源的幅值非零 |
| `injection` | 注入端电压探针节点名 |
| `returned` | 返回端电压探针节点名，与注入端不同。两个探针均不能接地 |
| `polarity` | 按闭环特征式 1+L 选择符号。`as_measured` 使用 L = V(returned)/V(injection)，`negated` 对该比值取负。示例的首级已反相，因此选择 `negated` |

1. `points` 是采样频率、幅度 dB 和连续展开的相位角。相邻相位差按 (−180°, 180°] 选择最短路径。低频相位接近反相、扫频范围不足、相邻相位变化达到 90° 或间隔大于 0.1 个十倍频程时给出提示。两个探针中任一电压为零或非有限值时终止。
2. `unity_gain_crossings` 记录 0 dB 穿越及相位裕度，定义为相位加 180° 后折回 (−180°, 180°]。`phase_crossings` 记录穿过 180° 奇数倍的位置，增益裕度等于该位置幅度 dB 的相反数。使用对数频率轴对 dB 和相位线性插值。精确命中采样点只记录一次。
3. 上升和下降穿越均计算裕度。相切、边界命中或整段与阈值重合会保留事件和方向标记，不推断裕度。后者另有终点 `end_hz`。`minimum_phase_margin_deg` 和 `minimum_gain_margin_db` 取各自已确定的最小有符号裕度。没有明确穿越时对应值为 `null`。
4. 缺少任一裕度时 `status` 为 `incomplete`。两项都有结果但存在提示时为 `review`，如多重穿越、非正裕度或采样较疏。两项均可读且未触发提示时为 `margins_available`。程序不预设合格门槛。

在实际电源设计中，应先确认断环没有改变原工作点、源阻抗及负载。对 PWM 电源需提供适合工作点的线性小信号模型或平均模型。这里不执行开关周期稳态或周期线性化。频率采样可能遗漏窄谐振与额外穿越，需加密复算，尤其是多环路和含开环不稳定极点的系统。

## AC loop margins

Supply a manually opened, correctly biased loop with one driven AC source and one AC sweep. Use the commands above or call `circuitcraft::stability::solve`. Specify distinct, non-ground nodes in `injection` and `returned`. For the characteristic equation 1+L, select `as_measured` for L = V(returned)/V(injection) or `negated` to reverse the sign.

Unwrapped phase and gain in dB are interpolated against log frequency. The report lists all sampled gain and odd-180° phase crossings. Inspect every warning and both crossing lists. Endpoints, tangencies and threshold plateaus have no unique bracketed margin. Missing margins are null. No status certifies stability. Check the original loading, bias and sweep resolution independently. Switching converters require a suitable small-signal model.
