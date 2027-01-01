# CircuitCraft

[English](README.en.md) · [安装与校验](INSTALL.md) · [GitHub Releases](https://github.com/xingxingRealzyx/circuitcraft/releases) · [贡献指南](CONTRIBUTING.md)

[GPL-3.0-only](LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md) · [官网](https://pcbcraft.ai/) · [PCBCraft](https://github.com/xingxingRealzyx/pcbcraft) · [EMCraft](https://github.com/xingxingRealzyx/emcraft) · [ArrayCraft](https://github.com/xingxingRealzyx/arraycraft)

独立的 Rust 电路求解库与命令行工具。0.6.0 支持一组明确的 SPICE 语法，可计算节点电压、支路电流、输出噪声及输入等效噪声。求解在本地完成。运行时无需 ngspice、PCBCraft 或 EMCraft。

开发版支持 [RV32 与 74HC 数字仿真](docs/digital.md)。[TTL32 单核 CPU 示例](examples/ttl32/)提供两条独立路径。74HC 引脚网表能自主运行裸机程序，加上 [64 MiB SRAM 和并行 NOR](examples/ttl32/README.md#linux-扩展板) 后可运行无 MMU Linux 内核。500 kHz 双读口板已用 20 Hz 内核和原始根文件系统登录 Buildroot。原版 100 Hz 镜像仍卡在定时中断。[外设扩展](examples/ttl32/PERIPHERALS.md)可选配 32 路 GPIO、SPI 存储卡、I²C、PS/2 键盘和 VGA 子板。Rust 功能仿真也可独立运行。

## 从源码验证复位电路

使用 Git 和 Rust 1.88 或更高版本。本仓库的 `main` 是公开开发主线。首次构建会下载依赖，下面的示例无需访问私有器件库。Apple 芯片 Mac 可按[安装指南](INSTALL.md)使用公开预览包。

```sh
git clone https://github.com/xingxingRealzyx/circuitcraft.git
cd circuitcraft
cargo build --release --locked
target/release/circuitcraft check examples/orion-reset.cir
target/release/circuitcraft solve examples/orion-reset.cir > target/reset.json
```

在 `target/reset.json` 最后一项分析中查看 `voltages_v.RESET`，50 ms 末点约为 **3.27765 V**。这组数据用于验证理想 RC 电路，未包含芯片模型。

## 当前进展与后续计划

**0.6.0 · 公开预览**。可直接使用 Rust 库和 CLI，也可从 [PCBCraft 原理图](https://github.com/xingxingRealzyx/pcbcraft/blob/main/docs/circuit-simulation.md)运行。独立桌面应用随开发版源码提供。

已支持工作点、直流扫描、交流扫频、瞬态分析、[层级子电路](docs/subcircuits.md)和基础有源模型。正值 RLC 可做[单参数扫描、容差角点及带种子的蒙特卡洛](docs/study.md)。

**开发版仿真工具** 可通过 Rust 和 CLI 使用。macOS 上运行 `bash app/build.sh`，再执行 `open target/desktop/CircuitCraft.app` 即可打开[独立工作台](docs/desktop.md)。工作台内置 16 个示例，支持波形测量、信号频谱、工况比较及从 PCBCraft 原理图定位探针。下表还包含独立 CLI 工具，具体入口以对应文档为准。

| 任务 | 命令 | 样例与使用说明 |
| --- | --- | --- |
| 用实测或合成记录校准单个 R、L 或 C | `calibrate` | [CSV 导入、拟合与独立验证](docs/calibration.md) |
| 复核电流守恒、模型方程、时间步和矩阵一致性 | `verify` | [数值核验与覆盖范围](docs/verification.md) |
| 验证启动峰值、负载阶跃、纹波及稳态 | `periodic`、`solve` | [同步降压与闭环 PI 控制](docs/power.md) |
| 长瞬态只保存指定波形 | `check-trace`、`trace` | [探针请求](examples/power/trace.json)、[Gear 积分与诊断](docs/gear.md) |
| 分析电感饱和与绕组损耗 | `solve`、`trace` | [磁链、偏置与交流阻抗](docs/magnetics.md) |
| 检查偏置、器件容差、温漂和带内噪声 | `check-study`、`study` | [有源件实例](docs/active-study.md)和[温度扫描](docs/study.md) |
| 模拟运放、仪表放大器、迟滞比较器和 ADC 采样 | `solve`、`spectrum` | [内置模拟模型](docs/analog.md)、[采样前端](examples/analog/adc.json) |
| 分析频谱、THD+N、SINAD、ENOB 和双音互调 | `spectrum` | [频谱和采样记录](docs/spectrum.md) |
| 相关容差、分温度合格率及最坏组合 | `study` | [匹配电阻](examples/reliability/matched-divider.json)、[高温开关](examples/reliability/hot-switch.json) |
| 复测自有库开发板引脚、复位和反馈网络 | `check_development_board.py` | [离线输入、测试条件和范围](docs/board-regression.md) |
| 检查交流反馈裕度 | `stability` | [三极点开环扫频](docs/stability.md) |
| 联合求解模拟网络与同步逻辑 | `check-mixed`、`mixed` | [迟滞控制、分频和 ΣΔ](docs/mixed.md) |
| 复核层级模型与自有库 | `check`、`solve`、离线脚本 | [参数传递](docs/subcircuits.md)、[行为源](docs/behavior.md)、[器件审计](docs/library-coverage.md)、[输出电容](docs/output-network.md) |
| 批量复核电源模板 | `check_power_templates.py`、`check_power_vendors.py` | [无源支路和缺失模型](docs/power-templates.md)、[前三批 TI 芯片的完整瞬态与对照](docs/power-vendors.md) |
| 器件、组合工况与多路电源 | `check_power_devices.py`、`check_power_corners.py`、`check_power_tree.py` | [第四批电源验证](docs/power-devices.md)、[保护与回切](docs/power-protection.md)、[供电树](docs/power-tree.md) |
| 开关精度、损耗与选型 | `periodic`、`check_loop_response.py`、`check_power_optimizer.py` | [周期功率和第五批原件验证](docs/power-precision.md)、[TPS63000 多参数搜索](docs/power-optimizer.md) |
| 全库电源回归 | `check_power_catalog.py` | [116 个模板的工程与外围检查](docs/power-catalog.md)，与累计通过原厂对照的 18 个原模板分开统计 |

运行 `python3 -B tools/verify_advanced.py --bin target/release/circuitcraft` 可复验开发版示例。加入 `--matrix sparse` 可强制稀疏求解。原厂对照需有权使用的本机模型。可分别检查 [TPS62162](docs/vendor-startup.md)，以及[降压、升压、升降压、线性稳压、负载开关和电子保险丝电路](docs/power-vendors.md)的启动、减载与恢复。批量工具生成逐模板 CSV，支持复用旧波形并求解新增工况。前三批的十三款原厂模型使用独立候选绑定。TPS63000 原模板启动过冲超限，另加 47 pF 前馈能改善标称启动，组合工况仍有纹波超限。正式库版本保持不变。

**开发版源码**新增 [MOS 体二极管](docs/charge.md#mos-体二极管)的正反偏、交流和瞬态分析。与 ngspice 47 对照时，[自动选择](tests/ngspice-47.json)和[强制稀疏](tests/ngspice-47-sparse.json)分别通过 14 个样例的 49 项检查，每组覆盖 11,538 个采样点。

0.6.0 新增[噪声分析](docs/noise.md)。用 [20 Hz 至 22.05 kHz 前置放大器](examples/audio/preamp.cir)可查看输出频谱、输入等效频谱、带内有效值和各器件的贡献。两套后端分别通过[8 个噪声网表对照](docs/noise-reference.md)，每套覆盖 748 个频点和 26 项独立噪声源积分。

自 0.4.0 起支持[半导体电荷与开关瞬态](docs/charge.md)，包括 MOS 沟道电荷、交叠电容和漏结电容、二极管反向恢复以及双极型晶体管的电荷存储。已有网表省略新增参数时继续使用原模型。

自 0.5.0 起支持[复数稀疏求解](docs/matrix.md)。默认在 256 个未知量以内沿用稠密求解，开发版在 257 至 32,768 个未知量时自动使用稀疏 LU。可运行[256 级 RC 梯形网络](examples/sparse/rc-ladder.cir)验证切换。[规模与精度基准](docs/sparse-benchmark.md)含 8,192 个未知量的分压链和 90 × 90 电阻网格。

[Orion 复位示例](examples/orion-reset.cir)可核对理想 RC 波形，芯片启动和整板电源行为仍需对应器件模型及实测验证。

- **P2 开发版。** 增加[半导体模型与换向对照](docs/semiconductor-p2.md)、[模拟前端](docs/analog.md)、[频谱与信号质量](docs/spectrum.md)、[相关容差和最坏组合](docs/study.md)、[多核扫描与长瞬态](docs/power.md)、[稀疏消元优化](docs/matrix.md)及[开发板局部网络回归](docs/board-regression.md)。物理器件的实测校准仍待补充。
- **P3 开发版。** [稀疏矩阵与规模复测](docs/matrix.md)覆盖 32,768 个未知量。[混合仿真](docs/mixed.md)支持长时反馈、按探针和时间窗口记录以及逐拍周期检查。[macOS 工作台](docs/desktop.md)可独立运行，也可从新版 PCBCraft 打开只读波形并返回定位。
- **P4 内部验证。** [独立桌面包与兼容性](docs/desktop-delivery.md)支持协议发现、输入与结果核对、[离线示例复验](docs/preview-checks.md)和[安装回退](docs/preview-install.md)。macOS 已运行[本机压力测试](docs/stress.md)及 PCBCraft 双向联动。Windows x64 已交叉编译，原生安装、WebView2 和交互仍待实机验证。
- **P5 数值可信度。** [核验报告](docs/verification.md)可定位最差探针和样点，保留跳过原因，按输出摘要绑定求解结果。内测包增加示例数值复核，工程回归比较每项工况与角点。
- **P6 参数校准。** [测量导入与留出验证](docs/calibration.md)区分实测和合成数据，报告参数可辨识性、验证集退化及不确定度。已用解析解和外部求解器复验三类电路。
- **P7 工作台核验。** [数值核验面板](docs/desktop.md#数值核验)支持定位最差样点、查看缺项和返回原波形。亮暗主题、中英文和紧凑窗口共用当前求解结果。
- **P8 器件与行为源。** 新增 [BJT 正反向 Early 效应](docs/bjt-early.md)，并可在 [E/G 复合表达式](docs/behavior.md)中引用同作用域的独立电压源电流。
- **P9 内测验收。** [解压包回归](docs/qualification.md)覆盖数值失败、校准退化、双后端和可选 ngspice 对照。增加平滑开关边沿分步和[闭环控制核验](docs/power.md#闭环负载阶跃)。

## 更多命令行示例

以下命令从源码仓库根目录运行。

```sh
cargo build --release --locked
python3 examples/ttl32/hardware.py
target/release/circuitcraft rv32 examples/ttl32/smoke.json > target/ttl32.json
target/release/circuitcraft check examples/mos-stage.cir
target/release/circuitcraft solve examples/audio/preamp.cir > target/preamp.json
target/release/circuitcraft check examples/sparse/rc-ladder.cir
target/release/circuitcraft solve examples/sparse/rc-ladder.cir > target/ladder.json
target/release/circuitcraft solve examples/cmos-charge.cir > target/cmos-charge.json
target/release/circuitcraft solve examples/bjt-switch.cir > target/bjt-switch.json
target/release/circuitcraft solve examples/orion-reset.cir > target/reset.json
target/release/circuitcraft solve - < examples/diode.cir > target/diode.json
```

下面是一个可直接通过标准输入传入的分压电路。直流分析得到 out 为 1.65 V，电源支路电流为 −165 µA。

```spice
Resistor divider
V1 in 0 3.3
R1 in out 10k
R2 out 0 10k
.op
.end
```

`circuitcraft check <文件或 ->` 与 Rust 函数 `circuitcraft::check` 检查网表、层级、采样和矩阵规模，返回 `circuitcraft.check/1`，包含原文 SHA-256、展开后节点与元件数量、预计采样点总数、矩阵未知量数和选定的后端。实际求解时才可诊断奇异矩阵、非线性收敛和瞬态积分问题。

Rust 求解入口为 `circuitcraft::solve(&str) -> Result<Report, String>`。库和 CLI 使用同一条求解路径。需要固定后端时，使用 [`--matrix` 或 `solve_with_backend`](docs/matrix.md)。

## 参数研究

用 [分压器样例](examples/divider-study.json) 单独预检和运行。开发版可在工作点、直流、交流、瞬态和噪声分析上叠加单参数扫描、容差角点、带种子的相关蒙特卡洛、最坏组合网格或温度研究。每次保留完整标称波形、各组实际参数、测量值、合格判定和分位数。详见[输入与复现实验](docs/study.md)。

```sh
target/release/circuitcraft check-study examples/divider-study.json
target/release/circuitcraft study examples/divider-study.json > target/divider.json
```

## 输入

首行是标题，后面是元件、模型和至少一条分析指令，最后以 `.end` 结束。整行注释以 `*` 开头。节点 `0` 为地。标识符按 ASCII 忽略大小写，结果保留首次出现的写法。数值按 SI 单位输入，支持科学记数和 T、G、MEG、K、M、U、N、P、F 倍率。M 和 m 都表示千分之一，百万用 MEG。电容 1 µF 写作 `1u`。

| 示例 | 含义 |
|---|---|
| `R1 a b 10k`、`L1 a b 1m`、`C1 a b 1u` | 正值理想电阻、电感、电容 |
| `V1 a 0 DC 0 AC 1 90 PWL(0 0 100u 3.3)` | 独立源，交流幅度 1、相位 90°。分段线性激励的时间点严格递增，区间外保持端值 |
| `I1 0 a 1m` | 独立电流源，支持与电压源相同的 DC、AC、PWL、PULSE 和 SIN 字段 |
| `D1 a 0 demo` 和 `.model demo D(IS=1p N=1.5)` | Shockley 二极管，阳极在前，默认 IS 为 1e-14 A、N 为 1，默认 27 °C |
| `M1 d g s s ch W=2u L=1u` | NMOS 或 PMOS，衬底与源极相连 |
| `Q1 c b e tr` | NPN 或 PNP，顺序为集电极、基极、发射极 |
| `E1 out 0 plus minus 100k` | 理想电压控制电压源，可取负增益 |
| `A1 out plus minus hi lo op` | CircuitCraft 五端单极点运放，hi、lo 是供电节点 |
| `X1 in fb out gaincell` | 按位置连接的[子电路](docs/subcircuits.md)，支持前向引用、分层调用和局部模型 |
| `.param f=1k`、`V1 a 0 SIN(0 1 {f})` | [参数与层级作用域](docs/subcircuits.md) |
| `G1 a 0 p n 1m`、`H1 b 0 V1 100`、`F1 c 0 V1 2` | 跨导、跨阻和电流控制电流源。E/G 支持 [VALUE、TABLE 和 POLY(2)](docs/behavior.md) |
| `.temp 85`、`.ic V(out)=1` | 工作温度、瞬态初始电压。参见[电源和激励](docs/power.md)中的 PULSE、SW、VSWITCH、T 等 |
| `.op` | 直流工作点，电感短路，电容开路 |
| `.dc V1 0 3.3 0.1` | 对一只独立源做等步长直流扫描，可反向 |
| `.ac lin 51 1 100`、`.ac dec 10 1 1k` | 线性扫频的总点数或每十倍频程的点数。含非线性器件时先计算直流偏置，再线性化 |
| `.noise V(out) VIN dec 40 20 22050` | [噪声分析](docs/noise.md)，支持差分电压输出与独立电压源或电流源输入，包含频带终点 |
| `.tran 10u 50m` | 输出间隔和终止时间，单位为秒。从直流工作点开始，额外保留激励折点和终点 |

省略 DC 时取瞬态激励在零时刻的值，无波形则取零。未设置交流幅度的源在 `.ac` 中置零。`.noise` 独立计算所选源的单位传递函数。扫描独立运行，不修改其他分析的输入。只接受明确支持的器件与模型参数。开发版接受受限的静态参数和 E/G 行为表达式。外部文件、控制脚本及任意厂商扩展不在支持范围。遇到不支持的器件或指令会返回错误。

## 有源模型

这些基础模型采用 SI 单位，例子里的参数只用于验证算法。模型类型与引脚数量必须匹配。给出参数时写在括号内，不接受重复字段。

- [共源放大器](examples/mos-stage.cir)与 [CMOS 反相器](examples/cmos.cir)使用 `.model ch NMOS(LEVEL=1 VTO=1 KP=1m LAMBDA=0.02)` 的静态平方律子集。只支持 LEVEL=1。VTO 默认为 0 V，增强型 PMOS 使用负阈值。KP 默认 20 µA/V²，LAMBDA 默认 0，省略 TOX 和交叠电容时 W 和 L 各默认 1，沟道电流只取决于其比值。处理截止、线性、饱和和反向沟道。衬底与源极相接。选填 `NFACTOR` 可启用[包含弱反型的连续沟道模型](docs/semiconductor-p2.md)。若起始全截止导致初次矩阵奇异，仅用临时沟道电导求初猜，最终解必须满足原电路。
- [NMOS](examples/mos-body-n.cir) 与 [PMOS](examples/mos-body-p.cir) 的模型卡可用 `IS` 或 `JS` 启用[体二极管](docs/charge.md#mos-体二极管)。正向导通与反向漏电叠加在物理漏极电流上。省略两者时沿用旧网表行为。
- [MOS 栅极交叠电容](examples/mos-overlap.cir)支持 NMOS 和 PMOS 的 `CGSO`、`CGDO`、`CGBO`。单位为 F/m，取非负值，默认 0。任一项非零时，实例须显式给出正值 W 和 L，单位为米。衬底与源极相接，未引入侧向扩散，因此栅源间总交叠电容为 `CGSO × W + CGBO × L`，栅漏间为 `CGDO × W`。电容固定在物理端口上，沟道反向时接线不变。
- [CMOS 翻转](examples/cmos-charge.cir)使用显式 `TOX`、`W` 和 `L` 计算准静态长沟道反型电荷，采用 Ward–Dutton 线性分配。[漏结电容](examples/mos-junction.cir)使用 `CBD` 或 `CJ × AD`，支持 `PB`、`MJ` 和 `FC`。完整参数、极性与适用范围见[动态模型](docs/charge.md)。
- [二极管反向恢复](examples/diode-recovery.cir)支持 `CJO`、`VJ`、`M`、`FC` 和 `TT`，正向储存的电荷会影响反向电流。
- [NPN](examples/bjt-stage.cir) 和 [PNP](examples/pnp-stage.cir) 使用双结 Ebers–Moll 模型。默认 `.model tr NPN(IS=1e-16 BF=100 BR=1 NF=1 NR=1)`。包含正向和反向输运以及基极电流。[开关样例](examples/bjt-switch.cir)演示两个结的耗尽电容以及正反向渡越时间 `TF`、`TR`。可用 `IKF`、`IKR` 启用[双向高注入](docs/semiconductor-p2.md)。开发版支持 [VAF 与 VAR 的正反向 Early 效应](docs/bjt-early.md)。未计击穿。
- [单极点运放](examples/opamp.cir)使用本工具扩展 `.model op OPAMP(AOL=100k GBW=1meg ROUT=10)`，示例字段值也是默认参数。内部极点为 GBW/AOL Hz。开环极点电压按电源轨限幅，串联 ROUT Ω 后接到输出。限幅区小信号跟随对应电源。输入端和供电检测端无负载，未模拟电源消耗、压摆率、共模限制和真实过载恢复。不要据此估算功耗。可用[内置 CC_OP](docs/analog.md)模拟压摆率与输入失调。跨工具对照可用[受控源和 RC 等效电路](examples/feedback.cir)复核未限幅、零输出电阻的情形。
- `.ac` 使用实际直流偏置处的导数。直流分析中电荷支路电流为零。瞬态对端口电荷积分。每个启用的内部电荷支路占一个矩阵未知量。第一端电流包含相应位移电流，内部支路不单列。外接寄生网络时应核对是否重复计入。

## 输出约定

本节说明 `solve`。`verify` 另有[核验退出码](docs/verification.md#读报告)。

成功时标准输出是一个 UTF-8 JSON 对象。失败时进程返回非零状态，标准错误输出含 `error` 的 JSON 对象，分析失败不会返回部分波形。

- `format` 固定为 `circuitcraft.result/1`。同时记录 `version`、`title`、`temperature_c` 和原始输入字节的 `input_sha256`。
- `matrix.unknowns` 包含地、节点电压、额外支路电流和器件内部状态。`matrix.backend` 记录实际使用的 `dense` 或 `sparse`。
- `analyses` 按指令顺序保存。每项有 `kind`。`noise` 返回[频谱、积分和贡献列表](docs/noise.md#网表与输出)。其余分析用 `voltages_v` 和 `currents_a` 按节点名与元件名索引采样数组。省略恒为零的地电压。正电流流入第一端，即 M 的漏极、Q 的集电极、A 的输出端，双端器件从第一端流向第二端。内部支路用层级名标识。
- `op` 只含一个样本。`dc` 用 `source`、`unit` 和 `values` 描述横轴。`tran` 横轴为 `time_s`。`ac` 横轴为 `frequency_hz`，每个电压和电流样本为 `[实部, 虚部]`。

## 数值方法与边界

使用改进节点分析法，保留理想电压源、电容和电感的支路电流。每项分析先检查回流路径。两套复数求解器均使用行缩放、部分选主元和原方程残差检查。稀疏 LU 另按活动列的非零元数调整消元顺序，矩阵系数完全相同时复用分解。非线性器件使用牛顿迭代和结电压步进限制，检查增量与支路电流残差。工作点与直流扫描在常规迭代失败后可尝试并联小电导和独立源分步加载，最终必须撤销辅助量、恢复全部激励并满足原方程。奇异、数值溢出或迭代最终不收敛会返回诊断。

[开关瞬态](docs/gear.md)可在 `trace` 请求中选用 `"integration":"gear"`。该方法使用独立的工程精度设置、事件切分与变步长后向差分。报告给出内部步长、重试与误差统计。对开关电源可用[原厂模型对照工具](docs/vendor-startup.md)复核加密前后的启动、稳压、开关动作和阶跃响应。

默认瞬态采用两阶段 TR-BDF2。输出间隔规定报告的采样时间，内部可以自适应缩短积分步长。每次试算比较一个整步和两个半步得到的电容电压、电感电流和运放内部极点电压。差值超过绝对容差（电压 1e-10 V，电流 1e-13 A）与相对容差（1e-9）之和时，从上次接受的状态缩步重算。通过后采用两个半步的结果。含电感和电容时，在起点和 PWL 折点按最小电感、电容估计初始时间尺度，降低大步长掩盖快速振荡的风险。非平坦的 PWL 斜坡至少划分八个积分区间。直流初值与零时刻激励不同时，起步使用后向欧拉。瞬态牛顿迭代不收敛时，先用后向欧拉重试，再按需缩步最多八次。重试仍需通过整步与两个半步的误差检查。另对非线性电荷支路核对控制电压、平滑区的位移电流及 MOS 截止边界，见[步长与收敛](docs/charge.md#步长与收敛)。

输出仍保留指定采样点、激励折点和终点。内部误差检验不保证全程误差上界，稀疏输出也可能漏掉两个采样点之间的峰值。核对峰值时请加密输出复算。以 [Orion 复位](examples/orion-reset.cir) 为例，把输出间隔改为 50 ms 后仍会保留 100 µs 的上升沿终点和 50 ms 的终值，后者约为 3.27765 V。

输入上限为 2 MiB、开发版含地在内 32,768 个未知量，稀疏分解另受[填充和运算预算](docs/matrix.md)限制。[长瞬态记录](docs/power.md)可在 `trace` 中显式配置 `capture`，最多计算 1,000,000 个时间网格点。单次报告累计最多保存 100,000 个采样点、2,000,000 次内部瞬态试步（含拒绝的试步），按节点数含地与元件数合计最多 2,000,000 个采样值。超过预算或无法继续细分时间时返回错误。

PCBCraft 的 `pcb sheet simulate` 与桌面「原理图电路仿真」可把自有库标称 RLC 与已复核的独立 SPICE 子电路转换为网表，通过 `circuitcraft solve -` 或 `trace -` 读取探针结果。工程模式优先选用已审核模型，报告标明来源、模型等级与标称回退原因。局部试算会先列出未建模端点并要求确认。可选参数研究通过 `check-study` 和 `study` 接收网表、探针和试验条件。器件的原厂模型、端口映射、许可和版本由上游器件库维护。工程需求、模型适用性与验收结论由调用方管理。

## 验证

```sh
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
cargo build --release --locked
python3 tools/compare_ngspice.py --ngspice /path/to/ngspice
python3 tools/compare_ngspice.py --matrix sparse --ngspice /path/to/ngspice
python3 tools/compare_noise.py --ngspice /path/to/ngspice
python3 tools/benchmark_sparse.py --ngspice /path/to/ngspice
```

下表为开发版源码在本机自动选择稠密求解时的对照结果。对照和规模基准使用 Python 3.9+ 标准库和本机 ngspice。脚本在临时目录运行仓库固定样例，输出包含网表摘要的 JSON。仓库不分发第三方求解器或厂商模型。

| 样例 | 比较对象 | 对 ngspice 47 的最大绝对差 |
|---|---|---:|
| [Orion 复位](examples/orion-reset.cir) | 5,001 个瞬态采样点 | 6.86 µV |
| [Orion 复位](examples/orion-reset.cir) | 31 个交流频点 | 4.48 × 10⁻¹⁶ V |
| [通用二极管](examples/diode.cir) | 工作点及 34 个直流扫描点 | 0.281 µV 以内 |
| [串联 RLC](examples/rlc.cir) | 121 个交流频点 | 6.80 × 10⁻¹⁵ V |
| [共源放大级](examples/mos-stage.cir) | 工作点、直流、交流、瞬态 | 4.22 µV 以内 |
| [MOS 交叠电容](examples/mos-overlap.cir) | 工作点、41 个交流频点、401 个瞬态采样点 | 工作点 29.11 nV 以内，交流 20.00 nV 以内，瞬态 29.75 µV 以内 |
| [CMOS](examples/cmos.cir) | 工作点及 67 个直流扫描点 | 4.69 nV 以内 |
| [NPN](examples/bjt-stage.cir) 和 [PNP](examples/pnp-stage.cir) | 工作点、直流、交流及 PNP 瞬态 | 26.89 µV 以内 |
| [二极管反向恢复](examples/diode-recovery.cir) | 工作点、41 个交流频点、801 个瞬态采样点 | 1.652 µV 以内 |
| [MOS 漏结](examples/mos-junction.cir) | 工作点、41 个交流频点、601 个瞬态采样点 | 0.449 µV 以内 |
| [NMOS](examples/mos-body-n.cir) 和 [PMOS](examples/mos-body-p.cir) 体二极管 | 每例工作点、81 个直流点、41 个交流频点、501 个瞬态点，分别核对输出电压和漏极电流 | 0.313 µV 和 3.128 nA 以内 |
| [NPN 开关](examples/bjt-switch.cir) | 工作点、41 个交流频点、801 个瞬态采样点 | 交流 64.18 µV 以内，工作点和瞬态 3.626 µV 以内 |
| [反馈子电路](examples/feedback.cir) | 工作点、交流、瞬态 | 13.61 µV 以内 |

[对照结果](tests/ngspice-47.json)保留 41 项电压检查和 8 项电流检查的阈值和误差。瞬态将 ngspice 自适应采样线性插值到本工具时间轴上，交流比较复电压和复电流。五组动态结样例将参考端最大步长限为 5 ps。启用 TOX 的沟道电荷采用[独立积分与端口电流回归](tests/mos_channel.rs)，未计入 ngspice 对照表。扩展 A 运放用[解析与等效电路测试](tests/devices.rs)独立验证。另有[独立解析测试](tests/numerics.rs)覆盖分压、基尔霍夫电流定律、谐振、二极管偏置及小信号、RC 和 RL 响应、异常电路等。

交叠电容样例在栅极驱动端串入 10 kΩ 电阻，W = 10 µm、L = 2 µm。栅源、栅漏电容分别为 21 fF 和 10 fF。输出偏置为 2.9 V。驱动电压从 1.4 V 在 1 ns 内升至 1.6 V，此刻输出约为 2.698 V，4 ns 时约为 2.404 V。[交叠电容测试](tests/mos_overlap.rs)另用解析 RC 响应、恒斜率位移电流和独立电容支路核对算法。示例参数只用于数值验证，扫频范围不代表实际器件的适用带宽。

Orion 算例仅取原理图 R5 = 10 kΩ 和 C9 = 1 µF。假设按键断开，CHIP_PU 不加载，电源从 0 V 在 100 µs 内线性升至 3.3 V。10 ms 时 RESET 约为 2.07991 V。该电路时间常数为 10 ms，芯片实际启动时刻还取决于输入阈值、负载和上电条件。对照数据仅说明这些网表和工况下的数值一致性。

## 许可证

Copyright © 2026 CircuitCraft contributors

本项目自研代码采用 [GNU General Public License 第 3 版](LICENSE)，仅限此版本（SPDX `GPL-3.0-only`）。软件按现状提供，不附带任何担保。第三方依赖和素材保留各自的许可与署名，详见[第三方声明](THIRD_PARTY_NOTICES.md)。单独获取的器件库、厂商模型和外部数据集不在本项目的授权范围内。
