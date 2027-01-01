# 电源器件、组合工况和闭环复核

本页记录第四批电源验证及后续复测。另见[第五批、收敛复测与功率分析](power-precision.md)及[联合选型](power-optimizer.md)。

本轮验证自有库 R30 中的应用模板。原厂文件由使用者在本机单独提供。M27 优先读取[正式绑定](power-vendors.md)，候选及 M26 复测继续使用对应候选区。工具不写入发布索引，不从网表取文件名或命令。原模板、额外元件、原厂求解失败和自编工程模型分别记录。通过仿真不能替代器件认证或实板验证。

## 在本地复现

从 CircuitCraft 根目录执行。需要 Python 3.9 或更高版本、可信的本机 ngspice 47、配套库和 SDK。设置 `ngspice` 为可执行文件路径，`vendor_dir` 为本人有权使用的 TI 文件目录。新输出目录应在两个仓库外，原始波形较大，建议预留至少 3 GiB。工具直接调用无头 CLI。

```sh
library=../pcbcraft-library
cargo build --release --locked
cargo build --release --locked --manifest-path "$library/sdk/Cargo.toml"
work=$(mktemp -d)
python3 -B tools/check_power_devices.py --bin target/release/circuitcraft \
  --sdk "$library/sdk/target/release/craft-library" --library "$library" \
  --vendor-dir "$vendor_dir" --ngspice "$ngspice" --out "$work/devices" --jobs 2 \
  --case usb --case transition --case buck --case mux_vendor --case latch \
  --case power_cycle --case mux --case buck_proxy
python3 -B tools/check_power_corners.py --bin target/release/circuitcraft \
  --sdk "$library/sdk/target/release/craft-library" --library "$library" \
  --vendor-dir "$vendor_dir" --ngspice "$ngspice" --out "$work/corners" --jobs 2
python3 -B tools/check_power_tree.py --bin target/release/circuitcraft \
  --sdk "$library/sdk/target/release/craft-library" --library "$library" --out "$work/tree"
```

在器件库中运行 `tools/stage_ti_p1.py --batch fourth` 可准备四款新增候选，`--batch first-fourth` 可准备前四批 17 款候选，`--batch all` 覆盖五批 23 个候选绑定，含组合工况所需的 `TPS63000_TRANS.lib`。传给两个工具的 `--vendor-dir` 也可指向该暂存输出目录。原始文件名和端口要求见下表。仅测试部分器件时，在第一条 Python 命令中重复指定 `--case`。工程模型无需提供原厂文件，仍会检查自有库和模板。

### 分开读取功能和精度

| 工况 | 对应型号 / 文件 | 本轮结论 |
| --- | --- | --- |
| `usb` | TPS2051BDBVR · [SLVM382A](https://www.ti.com/lit/zip/SLVM382A) · `TPS2051B_TRANS.lib` | 5 V 供电、过载、OC、恢复和关断通过。细参考电压 RMS 差 0.063 mV |
| `transition` | TPS63070RNMR · [SLVMBP8A](https://www.ti.com/lit/zip/SLVMBP8A) · `TPS63070_TRANS.lib` | 3.7 → 2.7 → 3.7 V 功能通过，加密后仍未通过逐点对照，参考网格自身也超限 |
| `buck` | TPS54302DDCR · [SLVMBL9A](https://www.ti.com/lit/zip/SLVMBL9A) · `TPS54302_TRANS.lib` | 已通过偏置，150 µs 预跑完成，长程在约 391.11 µs 牛顿迭代失败 |
| `mux_vendor` | TPS2121RUXR · [SLVMCO8A](https://www.ti.com/lit/zip/SLVMCO8A) · `TPS2121_TRANS.lib` | 原生已完成 33 ms，供电方向、切换和保持电压未达标 |
| `latch` | TPS259472LRPWR · [SLVMDJ6A](https://www.ti.com/lit/zip/SLVMDJ6A) | 原件加密，且为系列模型。仅验证自编过压、锁存、复位近似 |
| `mux` | TPS2121RUXR | 自编选路近似。供电方向符合预期，回切低于 4.75 V |
| `buck_proxy` | TPS54302DDCR | 自编闭环开关近似。8 V 输入、4.125 Ω 负载，首个稳态窗 3.281 V、约 3.65 mV 峰峰值 |

器件工具核对 SDK 快照、应用索引、主器件、焊盘对应、厂商端口顺序、每个无源元件与两端网络。TPS63070 的两组重复电源端口分别对应库中合并的 7、12 脚，FB2 按应用接地，见[引脚说明](https://www.ti.com/lit/ds/symlink/tps63070.pdf#page=3)。TPS259472L 的 1、4、7、10 脚各有两个焊盘。TPS54302 仅把 EN 初值放到对应的外部悬空节点，保留 COMP 初值。TPS2121 只去掉两行空续行。两端都用相同工作副本，分别记录原始和有效 SHA-256。

[保护测试](power-protection.md)详述 USB 过载、电子保险丝、VCOMP 选路和慢斜坡反例。[开关近似](../tools/power_buck.py)采用 0.596 V 参考、5 ms 软启动和 400 kHz，PI 增益、电流反馈和开关边沿属于工程假设。模型含 0.4 Ω 合计导通损耗，未还原内部控制器、跳脉冲、扩频和过温保护。卸载峰值 3.409 V，恢复负载后最低 3.154 V。

- 一次原生稀疏 Gear 瞬态加两次 ngspice 47 参考，三次都检查各自完整波形。原生侧检查输入摘要、探针、采样和积分诊断。外部侧拒绝警告、失败、截断、缺列和越过最大步长的数据。比较时在全部原生时刻插值外部数据，按时间积分误差平方，另存最大绝对差。开关节点边沿计数用于确认活动，不能据此推断实际开关频率。
- 三次独立功能判据通过且两次输出 RMS 差均不超过该工况的回归限值，才通过功能检查。限值为保护与选路 5 mV、开关近似 10 mV、第四批原厂降压和升降压 30 mV，第五批 5 mV。两档参考也做双向插值对照。原厂还要满足[前三批](power-vendors.md)的输出全程 RMS ≤ 额定值的 0.1% 和峰差 ≤ 1%。工程近似单列 `ENGINEERING_PASS`。仅 `VENDOR_PASS` 进入本批完整原件通过清单。
- TPS63070 原生 69,226 个输出点、3,170,743 个内部接受步。采用梯形积分、KLU、ITL4=200、最大步 12 和 8 ns 的两次对照分别完成 2,450,499 和 2,504,229 点。原生三段均值 3.3405、3.3400、3.3402 V。两组逐点 RMS 差 14.94、11.14 mV，最大差 48.36、29.55 mV，故记为 `FUNCTION_ONLY`。其他步长存在收敛失败。两套求解器的差异需进一步定位。
- `INCOMPLETE`、`MISSING`、`FUNCTION_ONLY` 或 `FAIL` 都会让批处理返回 1。批次有失败时仍保留逐例结果。自编模型通过不会替换对应原件的状态。库和模型身份不符会拒绝继续。

## TPS63000 前馈电容筛选

[组合工况工具](../tools/check_power_corners.py)以 C24966 原应用起步，沿用[第三批的原件兼容处理](power-vendors.md)。仅在基准失败时扫描 SDK 核实的七个单颗候选，均跨接 VOUT 和 FB。固定 3.7 V、100 mA、27 °C，600 µs 减载一半、750 µs 恢复，过渡 2 µs。由 33 Ω 电阻与卸载电流源共同实现。目标是本例的 3.3 V 输出。以下限值属于工程筛选条件。

1. 550 µs 前从低电平达到 90%，峰值不超过 3.465 V，550 µs 后不低于 3.135 V。稳态窗为 550–600、700–750、950–1000 µs。每窗平均偏差 ≤ 3%，峰峰值 ≤ 16.5 mV。负载边沿后 100 µs 内回到目标稳态窗均值 ±0.5%，保持到下一事件且至少 20 µs。始终在带内返回 0。
2. 可行项按正过冲 / 165 mV、最坏均值误差 / 99 mV、最坏纹波 / 16.5 mV 三项之和排序，分数相同时先选小电容。最多复验前两项，第一项全过即停。原生标称重算把内部步上限从 20 ns 减到 10 ns，输出间隔 12.5 ns。外部对照用 ngspice 47 梯形积分、常规稀疏求解器和 10 ns 步上限。两端都须过功能及逐点检查，标称加密前后的峰值和纹波变化各须小于 3.3 mV。
3. 对每项交叉组合输入 3.5 / 4.2 V、负载 50 / 100 mA、温度 0 / 60 °C，以及两组联动无源偏差。正组为上臂电阻 +1%、下臂 −1%、输出电容 −10%、电感 −20%、前馈 −5%，负组相反。这些是假设，未穷举独立容差。温度只作用于支持温度方程的元件，不能代表芯片全温保证。输入和负载功率按时间积分。短窗储能和未建模损耗会使表观功率比超过 1，报告标记异常，不能作为实物效率。
4. 在 VOUT 与高阻反馈网络之间插入相反极性的多频小信号。500 µs 后开始激励，频率 4–394 kHz，12 个整周期频点。对两次开关瞬态相减，分别在 1.0–1.5 与 1.5–2.0 ms 做复数同步积分。用 `-V(out)/V(sense)` 估计返回比。要求驱动复数误差 < 2%、两窗复数相对差 < 15%、单一下穿点、估计相位裕量在 45° 至 180° 之间。标称和低输入重载点分别复测 1 mV / 20 ns 与 0.5 mV / 10 ns，要求交越频率差 < 10%、相位裕量差 < 5°。另测高输入轻载点。无可信穿越时不报告裕量，不外推增益裕量。该方法只用于开关电路筛查。

本轮原模板峰值 3.493 V。1.5 pF 仍超限，100 pF 的最坏窗纹波 21.93 mV。标称排序为 47、33、22、20、16 pF。前两项的 16 个组合各有 16 个通过原生功能检查，12 个通过外部功能检查。两端功能与逐点误差同时通过的分别是 0 和 2 个。3.5 V 正组的参考纹波最高达 19.18 和 20.22 mV，环路复测也未达一致性要求。工具保留 `HOLD` 并返回 1。不会自动修改器件库。多路联合仿真和故障恢复另见[供电树](power-tree.md)。
