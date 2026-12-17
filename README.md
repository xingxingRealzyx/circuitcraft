# CircuitCraft

独立的 Rust 电路求解库与命令行工具。0.1.0 面向小型电路，读取一组明确支持的 SPICE 语法，返回每个节点的电压和每个元件的支路电流。求解在本地完成。运行时无需 ngspice、PCBCraft 或 EMCraft。

## 快速运行

使用 Rust 1.88 或更高版本，首次构建需要下载 Cargo.lock 锁定的依赖。

```sh
cargo build --release --locked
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

Rust 调用入口为 `circuitcraft::solve(&str) -> Result<Report, String>`。库和 CLI 使用同一条求解路径。

## 输入

首行是标题，后面是元件、模型和至少一条分析指令，最后以 `.end` 结束。整行注释以 `*` 开头。节点 `0` 为地。标识符按 ASCII 忽略大小写，结果保留首次出现的写法。数值按 SI 单位输入，支持科学记数和 T、G、MEG、K、M、U、N、P、F 倍率。M 和 m 都表示千分之一，百万用 MEG。电容 1 µF 写作 `1u`。

| 示例 | 含义 |
|---|---|
| `R1 a b 10k`、`L1 a b 1m`、`C1 a b 1u` | 正值理想电阻、电感、电容 |
| `V1 a 0 DC 0 AC 1 90 PWL(0 0 100u 3.3)` | 独立源，交流幅度 1、相位 90°。分段线性激励的时间点严格递增，区间外保持端值 |
| `I1 0 a 1m` | 独立电流源，支持与电压源相同的 DC、AC 和 PWL 字段 |
| `D1 a 0 demo` 和 `.model demo D(IS=1p N=1.5)` | Shockley 二极管，阳极在前，默认 IS 为 1e-14 A、N 为 1，固定 27 °C |
| `.op` | 直流工作点，电感短路，电容开路 |
| `.dc V1 0 3.3 0.1` | 对一只独立源做等步长直流扫描，可反向 |
| `.ac lin 51 1 100`、`.ac dec 10 1 1k` | 线性扫频的总点数或每十倍频程的点数。含二极管时先计算直流偏置，再线性化 |
| `.tran 10u 50m` | 输出间隔和终止时间，单位为秒。从直流工作点开始，额外保留激励折点和终点 |

省略 DC 时取 PWL 首值，无 PWL 则取零。未设置交流幅度的源在小信号分析中置零。扫描独立运行，不修改其他分析的输入。暂不解析子电路、行为表达式、MOSFET、BJT、厂商宏模型、外部文件和控制脚本。遇到不支持的器件或指令会返回错误。

## 输出约定

成功时标准输出是一个 UTF-8 JSON 对象。失败时进程返回非零状态，标准错误输出含 `error` 的 JSON 对象，分析失败不会返回部分波形。

- `format` 固定为 `circuitcraft.result/1`。同时记录 `version`、`title`、`temperature_c` 和原始输入字节的 `input_sha256`。
- `analyses` 按指令顺序保存。每项有 `kind`、`voltages_v` 和 `currents_a`，后二者按节点名与元件名索引采样数组。省略恒为零的地电压。电流正方向为网表第一端到第二端。
- `op` 只含一个样本。`dc` 用 `source`、`unit` 和 `values` 描述横轴。`tran` 横轴为 `time_s`。`ac` 横轴为 `frequency_hz`，每个电压和电流样本为 `[实部, 虚部]`。

## 数值方法与边界

使用改进节点分析法，保留理想电压源、电容和电感的支路电流。线性系统采用稠密复数矩阵、行缩放与部分选主元，回代后检查残差。二极管使用阻尼牛顿法，检查增量与支路电流残差。奇异、数值溢出或 100 步内未收敛会返回诊断。

瞬态采用两阶段 TR-BDF2，对非平坦的 PWL 斜坡至少划分八个积分区间。直流初值和零时刻的 PWL 值不同时，第一步使用后向欧拉。当前没有自适应截断误差控制。快速响应应减小步长复算，并比较峰值和波形。原型限制为输入 2 MiB、含地在内 256 个未知量，单次报告累计最多 100,000 个采样点，按节点数含地与元件数合计最多 2,000,000 个采样值。

独立求解器只接收电路和激励。当前还没有 PCBCraft 原理图直接调用入口。器件的原厂模型、端口映射、许可和版本由上游器件库维护。工程需求、模型适用性与验收结论由调用方管理。

## 验证

```sh
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
cargo build --release --locked
python3 tools/compare_ngspice.py --ngspice /path/to/ngspice
```

最后一项是可选的独立复核，使用 Python 3.9+ 标准库和本机 ngspice。脚本在临时目录运行仓库固定样例，输出包含网表摘要的 JSON。仓库不分发第三方求解器或厂商模型。

| 样例 | 比较对象 | 对 ngspice 47 的最大电压绝对差 |
|---|---|---:|
| [Orion 复位](examples/orion-reset.cir) | 5,001 个瞬态采样点 | 6.97 µV |
| [Orion 复位](examples/orion-reset.cir) | 31 个交流频点 | 4.48 × 10⁻¹⁶ V |
| [通用二极管](examples/diode.cir) | 工作点及 34 个直流扫描点 | 0.281 µV 以内 |
| [串联 RLC](examples/rlc.cir) | 121 个交流频点 | 6.80 × 10⁻¹⁵ V |

[对照结果](tests/ngspice-47.json)保留五项检查的样本数、阈值和误差。瞬态将 ngspice 自适应采样线性插值到本工具时间轴上，交流比较复电压。另有[独立解析测试](tests/numerics.rs)覆盖分压、基尔霍夫电流定律、谐振、二极管偏置及小信号、RC 和 RL 响应、异常电路等。

Orion 算例仅取原理图 R5 = 10 kΩ 和 C9 = 1 µF。假设按键断开，CHIP_PU 不加载，电源从 0 V 在 100 µs 内线性升至 3.3 V。10 ms 时 RESET 约为 2.07991 V。该电路时间常数为 10 ms，芯片实际启动时刻还取决于输入阈值、负载和上电条件。对照数据仅说明这些网表和工况下的数值一致性。
