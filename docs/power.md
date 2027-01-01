# 开关电源、瞬态探针和周期稳态

本页对应开发版 Rust 库和命令行。运行内置样例只需本机 CircuitCraft。私有库联测及 ngspice 参考分别列在文末。

## 启动与稳态分开判定

```sh
cargo build --release --locked
bin=target/release/circuitcraft
"$bin" periodic examples/power/buck.json > target/buck.json
"$bin" periodic examples/power/buck-ramp.json > target/buck-ramp.json
python3 -B tools/verify_advanced.py --bin "$bin"
python3 -B tools/verify_advanced.py --bin "$bin" --matrix sparse
```

[原始样例](../examples/power/buck.json)和[输入缓升样例](../examples/power/buck-ramp.json)共用一套限值。5 V 输入、500 kHz 固定 PWM、10 µH 电感及 50 mΩ 铜阻、4.7 µF 电容及 25 mΩ ESR。2.5 Ω 负载并联电流源，在 100 至 102 µs 间增加 240 mA。两次都运行 175 周期，取最后一周期量测。第一组在直流偏置时输入已为 5 V，第二组输入从 0 到 5 V 线性上升 80 µs。两组均使用互补受控开关，没有真实控制器、死区和保护逻辑。

| 观测量 | 直接供电 | 输入缓升 | 本例要求 |
| --- | ---: | ---: | ---: |
| 全程最大输出电压 | 3.262 V | 2.536 V | ≤ 2.7 V |
| 全程最大电感电流绝对值 | 1.986 A | 1.415 A | ≤ 1.7 A |
| 稳态均压 | 2.40236 V | 2.40236 V | 2.4 V ± 30 mV |
| 稳态峰峰纹波 | 13.926 mV | 13.926 mV | ≤ 20 mV |
| 稳态最大电感电流绝对值 | 1.326 A | 1.326 A | ≤ 1.5 A |
| 判定 | `out_of_spec` | `within_limits` | 同一组限值 |

第一组同时触发 `peak_voltage` 和 `peak_current`。检查脚本要求精确命中这两项，也检查两份请求只改变了输入波形。脚本同时运行负载开关容差、温度、噪声、FFT、裕度和混合信号样例。

## periodic 请求和报告

`circuitcraft::periodic::solve` 和 `solve_with_backend` 接受与 CLI 相同的 JSON。报告格式为 `circuitcraft.periodic/1`。

- `netlist` 含一条 `.tran`。指定正值周期 `period_s`、正值目标 `target_v`、非地电压节点 `voltage` 和电流支路 `current`。按流入首端记正电流。设置正的全状态残差阈值 `voltage_tolerance_v` 和 `current_tolerance_a`。
- 仿真至少 4 个完整周期，每周期输出步数为整数，最快激励每周期至少 32 步。至少有一个变化的 PULSE 或无衰减 SIN。各周期激励的周期必须整除指定周期。启动延迟和 PWL 的末点之后至少留出 3 个整周期。带记忆的 T 线暂不接受。
- 最后三个周期的相邻同相边界和首尾边界都要检查矩阵状态，包括电感电流、电容支路及内部极点。检查最多 10 个边界的单向漂移，按局部几何衰减估算残余变化。残差小但缓慢充电的 RC 也可能被标为 `unsettled`。这是受迫周期的瞬态收敛检测，无法证明唯一性、全局稳定性或排除极慢模式。
- `peak_v`、`peak_current_a` 和 `first_90_pct_s` 观察全程。TR-BDF2 记录已接受的积分半步，Gear 记录已接受的内部步终点，第一次达到目标 90% 的时间按相邻点线性插值，未达到为 null。拒绝的试步不参与计算。峰值仍受时间分辨率限制。遇到窄脉冲应缩小步长再算。
- `last_cycle` 保留末周期非等间隔波形，包含左右边界。TR-BDF2 按接受步的中点及步长积分。Gear 按相邻端点的梯形积分计算均值和均方值。只有检测到收敛时才返回 `steady_state`。三个可选稳态上限分别为 `max_mean_error_v`、`max_ripple_v`、`max_abs_current_a`。另可指定全程上限 `max_peak_v` 和 `max_peak_current_a`。
- 任何已知超限均为 `out_of_spec`。无超限时，未收敛为 `unsettled`，收敛且提供限值为 `within_limits`，未提供限值为 `settled`。CLI 返回成功只表示报告已生成。自动验收要检查状态、限值范围和 `steady_state`。

可选 `power` 在末周期核算输入、负载、损耗和储能漂移。启用时同时检查功率方向、平衡及积分分辨率，见[周期功率示例](power-precision.md)。

## 闭环负载阶跃

[闭环样例](../examples/power/closed-loop.cir)使用 1.6 MHz 锯齿、比例积分、电感电流反馈、占空比限幅和互补 VSWITCH。零伏源测量电感电流。5 V 输入在 100 µs 内上升，参考在 110 至 260 µs 内升至 3.3 V。电流源在 500 至 502 µs 减载 150 mA，620 至 622 µs 恢复，800 µs 结束。该样例为通用控制电路。未建模 PG 输出、芯片内部时序、保护和实际损耗。

```sh
python3 -B tools/check_closed_loop.py --bin target/release/circuitcraft > target/control.json
python3 -B tools/check_closed_loop.py --bin target/release/circuitcraft --verify > target/control-audit.json
```

`--verify` 追加全窗数值核验，核对输入和原始求解输出的摘要，保留 `operating_status` 与 `numerical_status`。任一项失败时总结果为 FAIL。工作指标通过但数值覆盖不足时为 HOLD。这两种情况都会输出报告并返回非零退出码。完整核验会多次求解，运行时间可能超过十分钟。

平滑开关在快速边沿有漏算风险。普通 TR-BDF2 分别检查两个半步内控制电压的变化。若穿越过渡区且单个半步变化大于过渡带宽的八分之一，就二分重试。附加搜索下限取当前局部步长上限的 1/4096 和浮点时间保护值中的较大者，避免对理想跃变无限切分。三点控制电压范围与过渡区相交且跨度不超过带宽时，将局部误差要求加严 32 倍。原有收敛、步长和报告误差检查继续生效。独立回归用 1 ns 斜坡驱动 1 ps 的开关过渡，对照 RC 卷积结果。

可同时附加 `--library /path/to/pcbcraft-library --sdk /path/to/craft-library`，验证自有库审核模板的引脚、标称外围和激励。带库指纹的报告请写到仓库以外。控制器保持通用模型。检查脚本使用三段时间加权测量、开关活动、启动时间、峰值、最低电压和电荷平衡。PG 仅接上拉，不参与判定。

| 观测窗 | 输出平均值 | 平均负载 | 窗内电压极差 |
| --- | ---: | ---: | ---: |
| 450 至 500 µs | 3.3010 V | 300.09 mA | 2.29 mV |
| 570 至 620 µs | 3.3065 V | 150.60 mA | 8.40 mV |
| 750 至 800 µs | 3.2984 V | 299.86 mA | 2.87 mV |

本次 macOS arm64 开发版对 43,521 个输出样点完成 4,044,499 次数值检查，超差 0 次。电感的 43,520 个积分区间全部通过。三个电容共有 130,560 个积分区间，其中 127,606 个通过，2,954 个积分精度不足。工作指标为 PASS，全窗数值结论和总结果均为 HOLD。

窗口极差包含恢复趋势，不能直接解释成开关纹波。原厂宏模型的[原生测试与外部参考](vendor-startup.md)单独记录。

## 长瞬态只保留需要的探针

```sh
target/release/circuitcraft check-trace examples/power/trace.json
target/release/circuitcraft trace examples/power/trace.json > target/probes.json
```

[请求](../examples/power/trace.json)包含一条瞬态网表、`voltages` 节点列表及 `currents` 元件列表。可省略任一列表，共 1 至 1,024 路。预检检查回流路径、矩阵和输出规模，解析大小写并拒绝重复、地及内部探针。报告预算按探针数与时间点数的乘积计算，最多 200 万个值。输出最多 10 万个时间点。默认 TR-BDF2 最多试步 200 万次，选用 [Gear](gear.md) 时为 600 万次。全电路状态仍参与求解。报告含 `check`、`time_s`、`voltages_v` 和 `currents_a`。Rust 入口为 `circuitcraft::trace::{check, solve, check_with_backend, solve_with_backend}`。默认选择性报告与完整报告使用相同的 TR-BDF2 流程。`trace` 与 `periodic` 均可选 Gear，`check-trace` 可做选择性瞬态预检。偏置电感和损耗支路另见[磁性元件](magnetics.md)。

### 限定记录时段与抽样间隔

[长瞬态示例](../examples/analog/long-trace.json)让 RC 电路先进入稳态，只记录 220 至 250 ms，观察 230 ms 附近的电源跌落。网表采用 `.tran 1u 250m`，在请求顶层增加 `"capture": {"start_s": 0.22, "end_s": 0.25, "stride": 200}`。

```sh
target/release/circuitcraft check-trace examples/analog/long-trace.json
target/release/circuitcraft trace examples/analog/long-trace.json > target/long-trace.json
```

- `start_s` 和 `end_s` 的单位是秒，默认从零到 `.tran` 终点。区间须在仿真范围内，至少覆盖两个网格点。包含恰好落在边界上的点，边界落在网格之间时不插值。
- `stride` 默认为 1，必须是正整数。从区间首点开始，每隔指定点数取样，另保留区间末点。网格包括激励折点和传输线首程到达时刻，时间间隔可能不等。读波形时使用 `time_s`。
- 示例的 `check.grid_samples` 为 250,001，`check.samples` 为 151。报告中的 `extrema` 按 `V(out)`、`I(C1)` 等探针名列出 `min`、`max` 和对应的 `min_time_s`、`max_time_s`。统计覆盖记录区间内抽样前的全部网格点，包括未输出的点。例如输出电压在约 230.058 ms 低至 3.179 V。网格之间的内部积分步不计入极值。检查窄尖峰时应缩小 `.tran` 步长复算。
- 省略 `capture` 时沿用 10 万点上限及原报告格式。启用后完整网格最多 100 万点，输出仍限 10 万点、200 万个探针值。激励折点、传输线历史和内部试步另有限额。求解从偏置开始，一直推进至 `.tran` 终点。缩短记录区间或增大 `stride` 可节约报告内存，无法降低积分要求。预检通过后仍可能因拒绝试步或细分过多而超出预算。

## 支持的建模语法

| 范例 | 说明 |
| --- | --- |
| `V1 x 0 SIN(0 1 1k 0 0 90)` | 偏置、幅值、频率以及可选的延迟、衰减常数和角度。相位单位为度，衰减常数为每秒 |
| `I1 x 0 PULSE(0 1m 0 1n 1n 1u 2u)` | 低值、高值、延迟、上升、下降、高电平保持时间和周期。也接受无括号七字段形式。上升、下降、保持时间必须为正 |
| `S1 a b cp cn sw` | 由 V(cp,cn) 控制。`.model sw SW(RON=1 ROFF=1meg VT=2)` 高于阈值时导通，仅支持 VH=0 |
| `.model sw VSWITCH(RON=20m ROFF=1meg VON=1 VOFF=0)` | 两阈值间对电阻的对数作平滑三次插值。允许控制极性反转，VON 和 VOFF 必须不同。小信号包含控制电压偏导 |
| `G1 a b p n 2m` | 跨导源。E/G 另可用 [VALUE、TABLE 与 POLY(2)](behavior.md) |
| `F1 a b Vsense 2`、`H1 a b Vsense 100` | F 的输出电流从 a 流向 b，等于 Vsense 电流的 2 倍。H 的输出电压 V(a,b) 等于 Vsense 电流乘 100 Ω。感测源须为同一作用域的独立电压源，正方向为流入该源第一端 |
| `T1 a 0 b 0 Z0=50 TD=25n` | 无损传输线。直流为零延迟，交流施加复相位，瞬态按阻抗和延迟传播两端行波。历史只写入已接受的半步，按时间线性插值，先前历史取偏置值。报告电流流入第一端口。快速反射或多段级联需要加密时间网格，不含频散和损耗 |
| `.ic V(out)=1` | 每行一个初始节点电压。仅限瞬态网表。初始偏置钳位，积分开始释放。冲突约束可能使偏置奇异 |
| `C1 out 0 1u IC=0` | 接受电容 IC 数值。当前不支持跳过偏置的 `UIC`，初始电压由直流偏置决定。若需钳位，用上面的节点 `.ic` |
| `L1 in out 10u IC=-80m` | 线性及带 `IKNEE`、`LRATIO` 的[饱和电感](magnetics.md)均可读取一次 `IC=` 电流字段，单位为 A。当前瞬态从偏置解开始，初始电流由电路决定。该字段不能强制设置启动电流，`.tran ... UIC` 仍会报错 |
| `.temp 85`、`R1 a b 1k TC1=100u TC2=1u` | 无源件温度系数也可连写成 `TC=100u,1u`，参见[参数研究](study.md) |
| `.model d D(IS=10f N=1 RS=.3 EG=1.11 XTI=3)` | 串联电阻有独立热噪声。内部节点和支路无需外接，二极管端口报告包含位移电流。扩展参数及适用范围见[复合电流与微分电导](diode-recombination.md) |

SIN 自动补入极值，PULSE 补入边沿，传输线补入首程传播的激励折点。与独立 PWL 电压源直接并联且初始偏置一致的理想电容按分段斜率计算电流，折点取左极限，零时刻仍报告直流偏置电流。
