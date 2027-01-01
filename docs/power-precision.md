# 开关电源精度、功率和原厂复核

先用[全库回归](power-catalog.md)筛查 116 个模板的接线和工程行为，再按料号做原厂对照。两组数据有重叠。113 个工程模型通过规定工况，3 个仅通过外围检查。按原始模板去重，前四批有 14 个通过原厂对照，本批新增 4 个。旧记录沿用各批当时的版本和判据。候选绑定、正式入库、器件实测是三个独立环节。

## 用库内示例复现

```sh
cargo build --release --locked
target/release/circuitcraft periodic --matrix sparse examples/power/buck-energy.json
python3 -B tools/check_loop_response.py --bin target/release/circuitcraft --pwm
python3 -B tools/verify_advanced.py --bin target/release/circuitcraft --matrix sparse
```

[同步降压示例](../examples/power/buck-energy.json)在 500 kHz 下输出约 2.4022 V，纹波 13.93 mV 峰峰值。Gear 给出输入 3.00538 W、负载 2.88471 W、损耗 120.62 mW，其中绕组串阻 72.37 mW，两开关分别约 24.50 和 23.62 mW，电容 ESR 约 0.13 mW。末周期效率 95.985%。删除 `gear_control` 并改用 `"integration":"tr_bdf2"`，效率约 95.993%。这些数值依赖示例的导通电阻与寄生假设，未计入真实栅极驱动、磁芯损耗或 PCB 发热。

### 选择时间分辨率

[Gear](gear.md) 在 `trace`、`check-trace` 和 `periodic` 中接受以下可选参数。默认积分法仍是 TR-BDF2，后者拒绝 Gear 专用参数。

| `gear_control` 字段 | 默认 | 作用 |
| --- | --- | --- |
| `relative_tolerance` | 0.001 | 局部误差相对容差，允许 10⁻⁶ 至 10⁻³ |
| `event_tolerance_s` | 10⁻¹² | 交叉事件定位容差，允许 10⁻¹⁵ 至 10⁻¹² 秒 |
| `affine_events` | false | 在已有事件检测上识别含差分电压、常数与线性组合的行为源阈值 |
| `windows` | [] | 至多 128 个按时间排序、互不重叠的局部细化区间 |

每个区间指定 `start_s`、`end_s` 和正值 `max_step_s`。区间位于瞬态范围内。边界会被命中，内部步长受局部上限与全局 `max_internal_step_s` 中更小者约束。`trace` 保持原来的输出时刻，`diagnostics.window_steps` 逐区间记录接受步数。`periodic` 的 `last_cycle` 则保留末周期实际接受时刻。局部加密不等于捕获了所有快速事件，提取窄峰值时还要缩小输出间隔。

### 末周期功率

`periodic` 先检查同相全状态残差与慢漂移。未收敛时不提供功率。可选 `power.inputs` 列出供电的独立 V/I 源，`power.loads` 列出吸收功率的电阻或独立 V/I 源。支路名不区分大小写，不允许重复。按电流流入首端为正，电源提供功率取负号。`min_efficiency` 为 0 至 1 的可选下限。

- 未指定为负载的 R、S、D 逐支路记录损耗。C、L 和饱和电感单列净吸收功率。其他源按各自周期均值的绝对值求和。暂不支持含 Q、A、M 或 T 的功率请求。
- `balance_residual_w` 为输入减负载及损耗。TR-BDF2 用已求解的中点，Gear 用相邻端点做梯形积分。另对每两个采样间隔做一次梯形估计，`integration_delta_w` 是非储能支路的最大差值。各项均按周期长度归一化。
- 反向端口、非正输入或负载超出输入标为 `invalid_flow`。未分配源、积分差异、储能漂移或功率残差超出输入的 0.5% 时，分别标为 `unassigned_source`、`undersampled` 或 `unbalanced`。这些状态隐藏效率并报告 `power_balance`。平衡时才计算负载除以输入，低于门槛报告 `efficiency`。
- 两种积分估计相近也可能共同漏掉事件。[窄脉冲回归](../tests/power_precision.rs)中，每 100 µs 导通 41 ns，粗网格须拒绝给出效率。局部加密后效率约 70.9%，未达到 80% 下限。

## 环路判据

[测量工具](../tools/check_loop_response.py)使用正反多音激励与两个整周期窗。单一下降的 0 dB 交越必须位于频带内。相位展开后，按对数频率插值每个奇数倍 180° 的穿越，取最小增益裕量。端点接触、切触、重复性不足或方向不确定均不能用作双裕量证据。

三极点解析对照给出相位裕量 27.14°、增益裕量 6.02 dB，仿真得到约 27.58°、6.22 dB，按 45° 要求应失败。1.6 MHz [PWM 示例](../examples/power/closed-loop.cir)另在反馈端加入 1 kΩ 和 820 pF，12 个频点覆盖 4–394 kHz。测得交越约 21.46 kHz、相位裕量 75.45°、增益裕量 22.23 dB。激励减半后两项变化约 0.30° 和 0.38 dB。

`screening_pass` 要求注入误差小于 2%、复测差小于 15%、相位裕量至少 45° 且低于 180°，有可测增益裕量时须至少 6 dB。缺少带内相位穿越时增益裕量为空，`both_margins_pass` 必为假。此工具只做频带内筛查。[TPS63000 联合搜索](power-optimizer.md)仍为 HOLD，不能套用 PWM 示例的结果。

## 原厂候选验证

需要配套的本地 R30/M27 或 R30/M26 SDK、ngspice 47 及本人有权使用的原厂文件。第五批用器件库的 `tools/stage_ti_p1.py --batch fifth` 在仓库外暂存。设置 `vendor_dir` 指向暂存目录，`ngspice` 指向可信的可执行文件。输出目录必须尚未创建。

```sh
library=../pcbcraft-library
work=$(mktemp -d)
check_devices() {
  python3 -B tools/check_power_devices.py --bin target/release/circuitcraft \
    --sdk "$library/sdk/target/release/craft-library" --library "$library" \
    --ngspice "$ngspice" --vendor-dir "$vendor_dir" "$@"
}
check_devices --case ldo18 --case ldo33 --case quiet25 --case select33 --out "$work/ldo"
check_devices --case dual_switch --feedforward --out "$work/c7"
# 当前原模板有失败，下一条命令预期返回 1
check_devices --case dual_switch --case compact --out "$work/switch"
```

[第五批工况](../tools/power_extended.py)检查输入斜坡、启动、输出上下限、纹波，以及额定、减半、恢复三个负载平台的输入电流。带使能的两款检查使能前输出与激励时序。开关型在三个窗口分别核对开关活动和 PG。每次独立运行原生 Gear 与两档 ngspice 参考。除功能及本批 5 mV 的 RMS 限值外，原生网格的全程输出与两档参考、两档参考互相在各自采样点上的输出误差均须满足 RMS ≤ 额定值的 0.1%、峰差 ≤ 1%。没有完整三组结果时不能通过。

| 工况 | 型号 | 时长 | 原模板结果 |
| --- | --- | ---: | --- |
| `ldo18` | TPS7A2018PDBVR | 2.5 ms | 通过，原生与两档参考的最坏峰差 0.054 mV |
| `ldo33` | TPS7A2033PDBVR | 2.5 ms | 通过，最坏峰差 0.072 mV |
| `quiet25` | TPS7A4901DGNR | 40 ms | 通过，最坏峰差 0.141 mV |
| `select33` | TPS7A4700RGWR | 80 ms | 通过，最坏峰差 0.329 mV，达到目标 90% 用时约 38.73 ms |
| `dual_switch` | TPS63020DSJR | 1 ms | 启动峰值约 3.5023 V，超过 3.465 V |
| `compact` | TPS63802DLAR | 1 ms | 两端启动不同，未通过 |

原件按哈希核对，两端采用相同工作副本。TPS7A20 家族按型号给定 `V_out`。为适配 ngspice 的 PSA 开关解析，同时交换一组开关的阻值对和阈值对，保持平滑插值关系。TPS63020 去掉一处重复的 `PARAMS:` 标记。TPS63802 把两个采样保持电容已有的 IC 条件映射到各自 Q 节点的偏置条件。原件和有效副本的摘要分别记录。

TPS63020 在 VOUT 与 FB 间加 C7（C1671，47 pF）后，启动峰值约 3.3053 V，原生与外部参考最坏峰差 2.93 mV。`--feedforward` 只接受单独的 `dual_switch`，结果写入 `dual_switch_c7`。通过状态为 `VARIANT_PASS`，不进入 `vendor_pass`，不写回模板。独立增加 22 µF 输出电容在 320 µs 短窗已达到约 3.4975 V，仍超限。两项均为独立工程试验，未验证完整温度范围、容差、实物环路和热表现。

### 跨模式与失败复测

对[第四批](power-devices.md)原件使用对应的 `vendor_dir`，执行 `check_devices --case transition --precision --out "$work/transition"`。该命令开启加权阈值定位，在 50–110、380–480、1200–1400、1800–2000 µs 区间将步长上限设为 8 ns。TPS63070 的降压、升压和恢复三个窗口，三条波形均值最大差约 0.364 mV，纹波最大差约 0.079 mV。但两档参考自身已有约 9.0 mV 全程 RMS 差，超过 3.3 mV 限值。`FUNCTION_ONLY` 和 `envelope` 不改变逐点验收结论。

TPS54302 已通过启动偏置，长程仍在约 391 µs 遇到牛顿迭代不收敛。TPS2121 原生可完成 33 ms，但供电和换路检查失败。TPS259472L 的现有厂商模型加密，单独记录[工程模型的两种复位方式](power-protection.md)。这些结果均不纳入通过数。
