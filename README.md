# CircuitCraft

独立的 Rust 电路求解库与命令行工具。0.3.0 面向小型电路，读取一组明确支持的 SPICE 语法，返回每个节点的电压和每个元件的支路电流。求解在本地完成。运行时无需 ngspice、PCBCraft 或 EMCraft。

## 当前进展与后续计划

**0.3.0 · 内测**（2026-12-18）。按[套件规划](https://github.com/xingxingRealzyx/pcbcraft-site#套件进展与发布计划)估计，面向正式版的功能完成度约 **55%**。可直接使用 Rust 库和 CLI，也可从 [PCBCraft 原理图](https://github.com/xingxingRealzyx/pcbcraft/blob/main/docs/circuit-simulation.md)运行，尚无独立图形工作台。

已支持工作点、直流扫描、交流扫频、瞬态分析、[层级子电路](docs/subcircuits.md)和基础有源模型。正值 RLC 可做[单参数扫描、容差角点及带种子的蒙特卡洛](docs/study.md)。[ngspice 47 对照记录](tests/ngspice-47.json)中 8 个样例的 21 项检查均通过，覆盖 6,270 个采样点。

当前使用稠密矩阵，含地在内最多 256 个未知量。公共库 R6 暂无已审核的厂商 SPICE 模型。[Orion 复位示例](examples/orion-reset.cir)可核对理想 RC 波形，芯片启动和整板电源行为仍需对应器件模型及实测验证。

- **P2 验证真实器件。** 优先用获准使用的器件模型验证子电路解析、引脚映射和波形，逐项扩展厂商 SPICE 语法，补充 MOS、BJT 动态寄生参数。
- **P3 扩大求解规模。** 引入稀疏矩阵求解，扩展噪声分析、有源器件参数研究、温漂与相关容差，评估独立图形工作台。
- **P4 验证分发流程。** 检查独立 CLI 与 PCBCraft 随附求解器的版本兼容性、跨平台安装和升级回退。

## 快速运行

使用 Rust 1.88 或更高版本，首次构建需要下载 Cargo.lock 锁定的依赖。

```sh
cargo build --release --locked
target/release/circuitcraft check examples/mos-stage.cir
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

`circuitcraft check <文件或 ->` 与 Rust 函数 `circuitcraft::check` 检查网表、层级、采样和矩阵规模，返回 `circuitcraft.check/1`，包含原文 SHA-256、展开后节点与元件数量、预计采样点总数。实际求解时才可诊断奇异矩阵、非线性收敛和瞬态积分问题。

Rust 求解入口为 `circuitcraft::solve(&str) -> Result<Report, String>`。库和 CLI 使用同一条求解路径。

## 参数研究

用 [分压器样例](examples/divider-study.json) 单独预检和运行。可在工作点、直流、交流和瞬态分析上叠加单参数扫描、容差角点或带种子的蒙特卡洛。每次保留完整标称波形、各组实际参数、测量值、合格判定和分位数。详见[输入与复现实验](docs/study.md)。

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
| `I1 0 a 1m` | 独立电流源，支持与电压源相同的 DC、AC 和 PWL 字段 |
| `D1 a 0 demo` 和 `.model demo D(IS=1p N=1.5)` | Shockley 二极管，阳极在前，默认 IS 为 1e-14 A、N 为 1，固定 27 °C |
| `M1 d g s s ch W=2u L=1u` | NMOS 或 PMOS，衬底与源极相连 |
| `Q1 c b e tr` | NPN 或 PNP，顺序为集电极、基极、发射极 |
| `E1 out 0 plus minus 100k` | 理想电压控制电压源，可取负增益 |
| `A1 out plus minus hi lo op` | CircuitCraft 五端单极点运放，hi、lo 是供电节点 |
| `X1 in fb out gaincell` | 按位置连接的[子电路](docs/subcircuits.md)，支持前向引用、分层调用和局部模型 |
| `.op` | 直流工作点，电感短路，电容开路 |
| `.dc V1 0 3.3 0.1` | 对一只独立源做等步长直流扫描，可反向 |
| `.ac lin 51 1 100`、`.ac dec 10 1 1k` | 线性扫频的总点数或每十倍频程的点数。含非线性器件时先计算直流偏置，再线性化 |
| `.tran 10u 50m` | 输出间隔和终止时间，单位为秒。从直流工作点开始，额外保留激励折点和终点 |

省略 DC 时取 PWL 首值，无 PWL 则取零。未设置交流幅度的源在小信号分析中置零。扫描独立运行，不修改其他分析的输入。只接受明确支持的器件与模型参数。行为表达式、参数传递、任意厂商语法、外部文件和控制脚本暂不可用。遇到不支持的器件或指令会返回错误。

## 有源模型

这些基础模型采用 SI 单位，例子里的参数只用于验证算法。模型类型与引脚数量必须匹配。给出参数时写在括号内，不接受重复字段。

- [共源放大器](examples/mos-stage.cir)与 [CMOS 反相器](examples/cmos.cir)使用 `.model ch NMOS(LEVEL=1 VTO=1 KP=1m LAMBDA=0.02)` 的静态平方律子集。只支持 LEVEL=1。VTO 默认为 0 V，增强型 PMOS 使用负阈值。KP 默认 20 µA/V²，LAMBDA 默认 0，W 和 L 各默认 1，计算只取 W/L。处理截止、线性、饱和和反向沟道。没有衬底效应、体二极管、亚阈值或寄生电容。若起始全截止导致初次矩阵奇异，仅用临时沟道电导求初猜，最终解必须满足原电路。
- [NPN](examples/bjt-stage.cir) 和 [PNP](examples/pnp-stage.cir) 使用双结 Ebers–Moll 模型。默认 `.model tr NPN(IS=1e-16 BF=100 BR=1 NF=1 NR=1)`。包含正向和反向输运以及基极电流。未计 Early 效应、存储时间、击穿和结电容。
- [单极点运放](examples/opamp.cir)使用本工具扩展 `.model op OPAMP(AOL=100k GBW=1meg ROUT=10)`，示例字段值也是默认参数。内部极点为 GBW/AOL Hz。开环极点电压按电源轨限幅，串联 ROUT Ω 后接到输出。限幅区小信号跟随对应电源。输入端和供电检测端无负载，未模拟电源消耗、压摆率、共模限制和真实过载恢复。不要据此估算功耗。跨工具对照可用[受控源和 RC 等效电路](examples/feedback.cir)复核未限幅、零输出电阻的情形。
- `.ac` 使用实际直流偏置处的导数。静态半导体模型自身没有频率滚降，高频响应需额外可靠的动态模型或外接寄生网络。

## 输出约定

成功时标准输出是一个 UTF-8 JSON 对象。失败时进程返回非零状态，标准错误输出含 `error` 的 JSON 对象，分析失败不会返回部分波形。

- `format` 固定为 `circuitcraft.result/1`。同时记录 `version`、`title`、`temperature_c` 和原始输入字节的 `input_sha256`。
- `analyses` 按指令顺序保存。每项有 `kind`、`voltages_v` 和 `currents_a`，后二者按节点名与元件名索引采样数组。省略恒为零的地电压。正电流流入第一端，即 M 的漏极、Q 的集电极、A 的输出端，双端器件从第一端流向第二端。内部支路用层级名标识。
- `op` 只含一个样本。`dc` 用 `source`、`unit` 和 `values` 描述横轴。`tran` 横轴为 `time_s`。`ac` 横轴为 `frequency_hz`，每个电压和电流样本为 `[实部, 虚部]`。

## 数值方法与边界

使用改进节点分析法，保留理想电压源、电容和电感的支路电流。线性系统采用稠密复数矩阵、行缩放与部分选主元，回代后检查残差。非线性器件使用牛顿迭代和结电压步进限制，检查增量与支路电流残差。奇异、数值溢出或 100 步内未收敛会返回诊断。

瞬态采用两阶段 TR-BDF2。输出间隔规定报告的采样时间，内部可以自适应缩短积分步长。每次试算比较一个整步和两个半步得到的电容电压、电感电流和运放内部极点电压。差值超过绝对容差（电压 1e-10 V，电流 1e-13 A）与相对容差（1e-9）之和时，从上次接受的状态缩步重算。通过后采用两个半步的结果。含电感和电容时，在起点和 PWL 折点按最小电感、电容估计初始时间尺度，降低大步长掩盖快速振荡的风险。非平坦的 PWL 斜坡至少划分八个积分区间。直流初值与零时刻激励不同时，起步使用后向欧拉。

输出仍保留指定采样点、激励折点和终点。内部误差检验不保证全程误差上界，稀疏输出也可能漏掉两个采样点之间的峰值。核对峰值时请加密输出复算。以 [Orion 复位](examples/orion-reset.cir) 为例，把输出间隔改为 50 ms 后仍会保留 100 µs 的上升沿终点和 50 ms 的终值，后者约为 3.27765 V。

原型限制为输入 2 MiB、含地在内 256 个未知量，单次报告累计最多 100,000 个采样点、1,000,000 次内部瞬态试步（含拒绝的试步），按节点数含地与元件数合计最多 2,000,000 个采样值。超过预算或无法继续细分时间时返回错误。

PCBCraft 的 `pcb sheet simulate` 与桌面「原理图电路仿真」可把自有库标称 RLC 与已复核的独立 SPICE 子电路转换为网表，通过 `circuitcraft solve -` 读取探针结果。局部试算会先列出未建模端点并要求确认。可选参数研究通过 `check-study` 和 `study` 接收网表、探针和试验条件。器件的原厂模型、端口映射、许可和版本由上游器件库维护。工程需求、模型适用性与验收结论由调用方管理。

## 验证

```sh
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
cargo build --release --locked
python3 tools/compare_ngspice.py --ngspice /path/to/ngspice
```

下表为 0.3.0 在本机重新运行的对照结果。最后一项命令可用于独立复核当前版本，使用 Python 3.9+ 标准库和本机 ngspice。脚本在临时目录运行仓库固定样例，输出包含网表摘要的 JSON。仓库不分发第三方求解器或厂商模型。

| 样例 | 比较对象 | 对 ngspice 47 的最大电压绝对差 |
|---|---|---:|
| [Orion 复位](examples/orion-reset.cir) | 5,001 个瞬态采样点 | 6.86 µV |
| [Orion 复位](examples/orion-reset.cir) | 31 个交流频点 | 4.48 × 10⁻¹⁶ V |
| [通用二极管](examples/diode.cir) | 工作点及 34 个直流扫描点 | 0.281 µV 以内 |
| [串联 RLC](examples/rlc.cir) | 121 个交流频点 | 6.80 × 10⁻¹⁵ V |
| [共源放大级](examples/mos-stage.cir) | 工作点、直流、交流、瞬态 | 4.22 µV 以内 |
| [CMOS](examples/cmos.cir) | 工作点及 67 个直流扫描点 | 4.69 nV 以内 |
| [NPN](examples/bjt-stage.cir) 和 [PNP](examples/pnp-stage.cir) | 工作点、直流、交流及 PNP 瞬态 | 26.89 µV 以内 |
| [反馈子电路](examples/feedback.cir) | 工作点、交流、瞬态 | 13.61 µV 以内 |

[对照结果](tests/ngspice-47.json)保留 21 项检查、6,270 个采样点的阈值和误差。瞬态将 ngspice 自适应采样线性插值到本工具时间轴上，交流比较复电压。扩展 A 运放用[解析与等效电路测试](tests/devices.rs)独立验证。另有[独立解析测试](tests/numerics.rs)覆盖分压、基尔霍夫电流定律、谐振、二极管偏置及小信号、RC 和 RL 响应、异常电路等。

Orion 算例仅取原理图 R5 = 10 kΩ 和 C9 = 1 µF。假设按键断开，CHIP_PU 不加载，电源从 0 V 在 100 µs 内线性升至 3.3 V。10 ms 时 RESET 约为 2.07991 V。该电路时间常数为 10 ms，芯片实际启动时刻还取决于输入阈值、负载和上电条件。对照数据仅说明这些网表和工况下的数值一致性。
