# 单元件模型校准

`calibrate` 用给定电路和观测点拟合一个线性 R、L 或 C 的有效值。先锁定拟合值，再用另外一组数据比较标称值和拟合值。两组都保留逐点误差、来源和不确定度。程序不读取外部模型、不修改网表、器件库或原理图。此分析用于辨识一个具体电路在指定温度、探针及激励下的等效参数。其他器件的偏差、线缆和探头负载也可能被吸收到该值中。

## 先跑解析示例

```sh
cargo build --locked --release
mkdir -p target/calibration
for example in dc-divider ac-inductor rc-step
do
  target/release/circuitcraft calibrate --matrix auto "examples/calibration/$example.json" > "target/calibration/$example.json"
done
cargo test --locked --release --test calibration
```

每个请求内含一份 SPICE 网表。示例观测值按理想公式生成并保留约 12 位有效数字。全部标记为 `synthetic`，这些数据不能用于声称实物精度。

| 输入 | 观测依据 | 标称值 | 解析真值 | 本机拟合值 | 留出点 RMSE |
| --- | --- | ---: | ---: | ---: | ---: |
| [直流分压](../examples/calibration/dc-divider.json) | Vin × R2 / (10 kΩ + R2) | 10 kΩ | 12 kΩ | 12 kΩ | 2.85 × 10⁻¹² V |
| [交流 RL 滤波](../examples/calibration/ac-inductor.json) | 1 V 激励下的 10 Ω 电阻端电压幅值 | 1 mH | 2 mH | 2 mH | 2.21 × 10⁻¹² V |
| [斜坡启动](../examples/calibration/rc-step.json) | 1 kΩ 驱动，100 µs 内上升至 3.3 V | 1 µF | 1.2 µF | 1.20000003 µF | 4.12 × 10⁻⁸ V |

RC 示例以 τ = R × C、T = 100 µs、u = min(t, T) 计算观测值。`V(t) = 3.3 × [u + τ × (exp(−u/τ) − 1) × exp(−(t − u)/τ)] / T`。交流示例用 `10 / sqrt(10² + (2πfL)²)`。合成分压中的部分测量点位于直流扫描网格之间，可检查插值。

## 请求字段

| 字段 | 约定 |
| --- | --- |
| `netlist` | 仅一条 `.dc`、`.ac` 或 `.tran`。求解器以完整网表运行，温度保持不变。 |
| `parameter` | `reference` 为实际展开后的元件名。`unit` 必须是 `ohm`、`H` 或 `F`。`min` 和 `max` 是对应 SI 单位的正数，必须包含该温度的网表有效标称值。上下限比在 1.000001 至 10⁹ 之间。 |
| `probe` | `kind` 为 `voltage` 或 `current`。`target` 是节点名或支路元件名，输出单位 `unit` 分别为 `V` 或 `A`。`axis_unit` 对时间为 `s`、频率为 `Hz`，直流扫描按源选 `V` 或 `A`。AC 取复数模长，直流及瞬态保留符号。 |
| `tolerance` | `absolute` 与结果同单位，必须为正。`relative` 是 0 至 1 的比例，0.01 代表 1%。 |
| `fit` 和 `validation` | 各有独立 `source` 和 `points`，每组 3 至 2048 点。每点填写 `at`、`value` 和 `uncertainty`。最后一项为与 `value` 同单位的绝对不确定度半宽，合成数据允许取零，实测要求大于零。 |
| `source` | `kind` 为 `synthetic` 或 `measured`。`id` 是非空来源标识。实测必须填 `instrument` 和原始数据 `artifact_sha256`，摘要为 64 个小写十六进制字符。合成数据可选摘要，不能填仪器名。 |

两批来源类型须相同，标识和已提供的文件摘要必须各不相同。每批横轴严格递增或递减，两批之间不得有相同或浮点舍入后几乎相同的横坐标。用独立采集、互不重叠的点作留出验证。仅仅修改文件名或复制相同曲线后抽取不同位置，无法证明真实的独立性。程序核对声明结构，不验证仪器、文件来源或操作者身份。`hardware_verified` 始终为 `false`。

直流、时域及 AC 幅值统一在相邻模拟点之间作线性插值。AC 使用实际 Hz 坐标，先对各模拟点取模。每个残差的 `interpolated` 表示是否插值。程序拒绝外推。窄脉冲、尖锐谐振和不连续开关附近须加密模拟网格并复验，插值本身无法重建漏采的峰值。

## CSV 导入

[转换工具](../tools/calibration_csv.py)读取不含观测点的 [RC 请求模板](../examples/calibration/rc-template.json)及两份单独的 UTF-8 文件。每份第一行必须明确轴、读数和单点不确定度的单位，例如 `at[ms],value[mV],uncertainty[µV]`。后续每行三个十进制数，允许科学记数法。支持 V、A、Hz、s 和 p、n、u 或 µ、m、k、M、G 前缀，区分大小写。每份记录 3 到 2,048 行，单调且无重复坐标，按原始字节记录 SHA-256。输出文件必须是新文件。

```sh
python3 -B tools/calibration_csv.py --kind synthetic \
  --template examples/calibration/rc-template.json \
  --fit examples/calibration/rc-fit.csv --validation examples/calibration/rc-validation.csv \
  --out target/calibration/from-csv.json
target/release/circuitcraft calibrate target/calibration/from-csv.json
python3 -B tools/check_calibration.py --bin target/release/circuitcraft --ngspice "$NGSPICE"
```

实测使用 `--kind measured --instrument "仪器型号及记录编号"`，给出正的不确定度。两份 CSV 的文件名主干作为记录 ID，文件名和摘要均需不同。数据单位须与模板匹配。保留原始仪器数据、接线与环境说明以供复核。来自同一条记录的两份重命名或拆分文件不能证明重复性。转换工具生成请求，求解器另行核对网表、探针和适用范围。

[外部对照](../tools/check_calibration.py)用 ngspice 47 分别生成两档网格的分压、RL 和 RC 合成参考，分别供拟合和留出验证。两套矩阵均应从给定标称值恢复已知参数，要求相对误差不超过 1e-5 且留出误差优于标称值。工具固定使用三个合成电路，外部进程不执行用户提供的网表。

## 拟合与独立判定

每个观测值 y 的误差带为 `b = absolute + relative × abs(y)`。设 `u` 为不确定度半宽，`e = prediction − y`。优化目标是仅对拟合组最小化 `e / hypot(b, u)` 的均方根。分母用于按容差和不确定度缩放，不能解释为统计显著性。

1. 先计算网表标称值，在给定正区间上均匀取 33 个对数网格点，保留标称解作为候选。围绕最优候选左右各至多一个网格步长作 46 次黄金分割细化。搜索不会访问验证点的残差。
2. 可辨识性检查在拟合值附近按因子 1.05 做上下扰动。若整个搜索范围较窄，则用上下限比的平方根。仅检查区间内可行的方向。任一方向的归一化均方误差增加不超过 1，标记 `weak_response`。若粗网格上另有相隔超过一个步长且同样接近的局部极小值，记录 `competing_minimum`。这是有限分辨率诊断，不能证明参数全局唯一或给出置信区间。
3. 按固定拟合值重跑，统计两组的标称值与校准后误差。在每个点，`abs(e) + u ≤ b` 为通过，`abs(e) > b + u` 为确定超限，其余属于 `uncertain`。验证集归一化 RMS 超过 `原值 × 1.000001 + 0.000001` 或确定失败数增加时，标记 `validation_degraded`。
4. 检查 `fit` 与 `validation` 中的 `baseline`、`calibrated` 和 `residuals`。`parameter.fitted` 为 SI 单位的有效值，只覆盖本次求解实例。若原值有温度系数、表达式或共享参数，需另行判断回填方式。

| 状态，按优先级排列 | 含义 |
| --- | --- |
| `unidentifiable` | 参数不敏感或存在可竞争的局部极小值 |
| `validation_regression` | 留出评价比标称值退化 |
| `out_of_spec` | 至少一个拟合点或留出点确定超限 |
| `at_limit` | 命中搜索边界或相对距离不超过 10⁻⁷，需复查参数范围 |
| `uncertain` | 存在不确定度区间跨越误差带的点 |
| `pass` | 以上问题均不存在，且两组全部点均通过 |

`circuitcraft.calibration/1` 报告包含输入和网表 SHA-256、程序版本、矩阵、求解温度、搜索曲线、辨识诊断和预算。`pass` 返回 0。其余数值结论保留完整 JSON，返回 2。输入不合法、预算超限或任何一次求解失败时返回 1，标准错误输出诊断，不会忽略失败样本。

请求最多 6 MiB，内嵌网表最多 2 MiB。每次校准最多运行 85 次，预检按上限计入 200 万个样点和 3200 万个节点及电流读数的预算。全部瞬态试算共享 400 万次内部积分尝试。超过预算时可先缩小无关网络和扫描窗口。
