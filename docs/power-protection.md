# 限流、锁存和双电源切换

[工况与判据](../tools/power_protection.py)覆盖 R30 的三个应用模板。每例保留 U1 脚序和全部无源器件，在外部增加电源、负载和故障激励。表中的数据来自 CircuitCraft 原生瞬态。右列与 ngspice 47 的半步长参考波形比较，数值取整。两个求解器使用同一模型，结果一致只说明数值复现情况。

| 工况 | 证据 | 原生结果 | VOUT 均方根差 / 最大绝对差 |
| --- | --- | --- | --- |
| `usb` · C24593 | TPS2051B 原厂候选 | 限流 1.031 A，恢复 4.987 V | 0.063 / 2.92 mV |
| `latch` · C2870148 | TPS259472L 工程近似 | 钳位 5.684 V，限流 1.852 A，复位后 4.986 V | 0.608 / 69.67 mV |
| `mux` · C485916 | TPS2121 工程近似 | 切到 IN2 最低 4.775 V，回切最低 4.365 V | 0.194 / 11.52 mV |

**若下游要求 4.75 V，默认 10 µF 的工程示例不能满足。** `ENGINEERING_PASS` 以指定激励下的器件动作和数值对照为准。单独的 `above_4v75` 反映设计余量。工程模型不计入原厂通过数，任何一次完整性或收敛失败的试验都不能用于验收。

## 复现

在 CircuitCraft 根目录运行。准备可信的本地 R30/M26 库、配套 SDK、ngspice 47 和已经授权的 TI 原件。将 `ngspice` 设为可执行文件路径，`vendor_dir` 指向包含 `TPS2051B_TRANS.lib` 的库外目录。模型文件内容须保持原始字节。输出放在新的私有目录。

```sh
library=../pcbcraft-library
cargo build --release --locked
cargo build --release --locked --manifest-path "$library/sdk/Cargo.toml"
work=$(mktemp -d)
python3 -B tools/check_power_devices.py --bin target/release/circuitcraft \
  --sdk "$library/sdk/target/release/craft-library" --library "$library" \
  --ngspice "$ngspice" --vendor-dir "$vendor_dir" --out "$work/protection" \
  --case usb --case latch --case mux
```

[批处理工具](../tools/check_power_devices.py)分别运行原生 Gear 和两档外部参考。各引擎独立检查时窗内所有保存点，在相邻样点之间线性插值事件时间。日志中的 `V1` 与 `V2` 是电源正端流入源内的电流，负值表示向负载供电。原生输出步长依次为 500 ns、1 µs、500 ns，全程分别为 40、75、33 ms。输入阶跃或开关动作附近的局部误差可能明显大于全程均方根差，例如锁存关断附近的 69.67 mV。

不使用厂商模型也能运行[单元测试](../tests/test_power_protection.py)和下文的调参对照。单元测试检测缺样、毛刺、电流方向错误和未复位误重启等故障。构建 release 后还会执行工程模型的真实瞬态，去掉过载时不得误锁存，C3 降到 1 µF 时应检出掉压。

```sh
python3 -B -m unittest discover -s tests -p test_power_protection.py
python3 -B tools/power_protection.py --bin target/release/circuitcraft \
  --ngspice "$ngspice" > "$work/mux-tuning.json"
```

## USB 配电开关

[TPS2051BDBVR 手册](https://www.ti.com/lit/ds/symlink/tps2051b.pdf)表 5-1 及电气特性给出 DBV 引脚、限流和故障去抖范围。[SLVM382A](https://www.ti.com/lit/zip/SLVM382A) 的九个模型端口按 `2 5 5 4 1 1 1 3 2` 映射到五脚器件。模型的并联输入、并联输出各自汇接，PWPD 只接地。此电气映射未覆盖 DBV 的封装寄生参数及热特性。

5 V 输入，EN 高有效，OC_N 经 10 kΩ 上拉到 3.3 V。25 Ω 负载从 4 ms 开始用 50 µs 增加 0.46 S 并联电导，总负载变成 2 Ω。18 ms 开始撤掉过载，35 ms 拉低 EN。检查正常供电、稳态限流、OC_N 唯一一对边沿、输出恢复和关断。故障信号在约 12.117 ms 拉低、26.095 ms 释放。相对负载变化起点的延时均落在 4 至 15 ms 窗内。输入电流瞬时峰值约 2.194 A，需要与 1.031 A 稳态平台分开评估。

## 锁存式电子保险丝

[TPS25947 手册](https://www.ti.com/lit/ds/symlink/tps25947.pdf)第 6.4、7.3 节和表 7-2、7-5 是工程模型的依据。TI 的 SLVMDJ6A 含加密模型，未导入或执行。`CC_LATCH` 仅适用本模板的 OVCSEL 与 ITIMER 开路设置，两个独立节点用 1 TΩ 引用地。限流由 3334 / 1800 得到，内部测试电流用于读取 ILM 电阻，不能据此预测实际 ILM 电压。10 nF 设置约 0.2 V/ms，通路取 28 mΩ。PG 监视三只 10 kΩ 电阻形成的三分之一分压，加入启动完成条件、1.20/1.09 V 回差和简化 RC 去抖。

- 10 Ω 负载在 5 V 下工作。32 至 35 ms 输入抬升至 7 V 再回到 5 V，检查输出钳位和 PG。
- 37 ms 起并联 0.5 S，先检查持续限流，再验证热关断。模型用通路损耗驱动单极热网络，环境 25 °C，热阻取手册中的 41.7 K/W。**22 µJ/K 热容是加速试验假设**。温升至 129 K 时锁存，降到 119 K 以下后允许通过 EN 清除。约 39.27 ms 是模型时间轴上的关断点，不能用于预测实物保护时间或安全工作区。
- 41 ms 开始撤掉过载。43 ms 把 EN 短时拉至 0.9 V，再拉高，输出须继续关断。46 ms 完整拉低 EN，47 ms 重新使能，检查第二次软启动和 PG。仅覆盖此复位路径，未模拟 VIN 重新上电复位、短路快断、精确计时或封装散热。

## 双输入 VCOMP 与保持电容

[TPS2121 手册](https://www.ti.com/lit/ds/symlink/tps2121.pdf)第 7.5、9.3.1、9.3.8 和 10.5 节给出建模依据。`CC_VCOMP` 使用 56 mΩ 通路、100 kΩ 限流电阻与 100 nF 软启动电容。固定 PR1、CP2、OV1、OV2 和 ST 接地。只评估两路输入已建立后的切换，未模拟完整上电定时、静态电流、热保护和其他优先模式。导通路径禁止反向电流，检测到的微小反向源电流还包括输入旁路电容放电，实际反灌性能须另行验证。

IN1 固定 5 V。IN2 在 24 至 26 ms 从 4.1 V 升至 5 V，同压时 IN2 接管，29 ms 开始下降。典型比较偏移 280 mV、回差 3.5% 对应上切约 4.72 V、回切约 4.545 V。控制器近似采用约 94 µs 的先断后通间隔。工具用两路供电电流穿越 10 mA 的先后次序判断换路，并检查换路前、同压、恢复后三段各自的供电电流。即使输出电压正常，两个输入都没有负载电流时也会拒绝通过。

独立调参保持 250 Ω 负载，改变 C3 有效容量与 IN2 从 5 V 到 4.1 V 的下降时间。每组都检查电流转移和原生与外部全程波形。报告中的 `verified` 说明两套计算复现了该工况，`above_4v75` 单独列出电压目标。修改容量的工况不写回器件库或模板。

| C3 有效值 | IN2 下降时间 | 回切最低电压 | IN1 回切峰值 | 全程换路达到 4.75 V |
| --- | --- | --- | --- | --- |
| 10 µF | 2 ms | 4.365 V | 0.478 A | 否 |
| 47 µF | 2 ms | 4.545 V | 0.777 A | 否 |
| 100 µF | 2 ms | 4.780 V | 0.724 A | 是 |
| 100 µF | 8 ms | 4.525 V | 1.045 A | 否 |

100 µF 在 2 ms 斜坡下只剩约 30 mV 余量。若 IN2 在 4.6 V 附近长期停留，它仍高于典型回切门限，任何有限保持电容都会逐渐放电。需要持续保证 4.75 V 时，宜评估提前切换的独立欠压监控或优先级模式，结合最差门限、换路延时、有效容量、ESR、负载和浪涌重新验证。

原厂 [SLVMCO8A](https://www.ti.com/lit/zip/SLVMCO8A) 如已在本机获得授权，可用 `--case mux_vendor` 单独诊断。测试台锁定原件及处理后摘要，只移除两条空续行，保留原模型方程。本轮原生在 ILIM 支路遇到奇异矩阵，外部参考也未完成。运行中止会留下 `INCOMPLETE` 并返回非零状态。工程结果与此报告分开记录。
