# 电源应用的原厂模型对照

[批量工具](../tools/check_power_vendors.py)先运行[电源模板支路检查](power-templates.md)，再对选定模板执行完整瞬态。每个新工况使用同一个原厂文件和同一套外围电路，分别求解两次 CircuitCraft Gear 和一次 ngspice 47。可另行复算 [TPS62162 的历史波形](vendor-startup.md)。这些结果只覆盖指定的宏模型和工况，未对照实板。

## 离线输入

需要 Python 3.9+、开发版 CircuitCraft、带候选索引的自有库 R30/M26 及对应 SDK。完整外部对照还需要启用 PSpice 兼容模式的 ngspice 47。CircuitCraft 的原生求解无需 ngspice。脚本不下载文件，模型使用者须另行取得原件并遵守适用条款。

| 参数 | 原厂未加密瞬态模型 | 原始文件名 | 试验接法 |
| --- | --- | --- | --- |
| `--case buck` | [TPS62160DSGR · SLVM428](https://www.ti.com/lit/zip/SLVM428) | `TPS62160_TRANS.lib` | 5 V 转 1.6 V，FB 接等值分压，VOS 接输出，PG 上拉 |
| `--case ldo` | [TLV75533PDBVR · SBVM831](https://www.ti.com/lit/zip/SBVM831) | `TLV75533P_TRANS.lib` | 4.3 V 转 3.3 V，独立 EN，模型的 NC 引出到独立悬空节点 |
| `--case switch` | [TPS22919DCKR · SLVMCW8](https://www.ti.com/lit/zip/SLVMCW8) | `TPS22919_TRANS.lib` | 3.3 V 输入，独立 ON，QOD 接输出，物理 NC 脚没有模型端口 |

`--vendor-dir` 指向包含表中原件的目录或库工具生成的临时目录。保留换行和文件字节。工具核对独立固定的原件摘要、子电路入口和端口顺序，再解码行尾和注释。仅 TPS22919 的注释用到 CP1252 标点。候选条目只用于这组测试，正式 SDK 仍拒绝按已审核模型导出它们。

[工况定义](../tools/power_cases.py)用 SDK 核对主芯片与全部外围的型号、器件版本、引脚和焊盘映射、标称参数、模板端口、接线和默认工况。元件、模型文件名和网表语句来自固定试验定义，脚本不会执行模板中的命令或表达式。每批使用同一份可信的只读库快照。原生请求通过标准输入传递，外部求解在隔离的临时目录进行。

## 运行与复验

在 CircuitCraft 根目录运行。先设置 `vendor_dir` 为库外的原件目录，`ngspice` 为可执行文件路径。下例中的临时目录需要能保存约 150 MiB 波形。

```sh
cargo build --release --locked
library=../pcbcraft-library
cargo build --release --locked --manifest-path "$library/sdk/Cargo.toml"
sdk="$library/sdk/target/release/craft-library"
work=$(mktemp -d)
run_power_checks() {
  python3 -B tools/check_power_vendors.py --bin target/release/circuitcraft \
    --library "$library" --sdk "$sdk" --vendor-dir "$vendor_dir" "$@"
}

run_power_checks --check-only --out "$work/check"
run_power_checks --ngspice "$ngspice" --jobs 3 --out "$work/run"
run_power_checks --replay "$work/run" --out "$work/replay"
```

- 每次指定新的库外、仓库外输出目录。未指定 `--case` 时运行三种工况，也可重复传入不同的 `--case`。例如只用 `--case ldo` 复核线性稳压器。各应用顺次执行，`--jobs` 控制同一工况内同时运行的求解数，范围 1 至 3，默认 1。降压瞬态可能需要数分钟。每次原生求解的默认超时为 7,200 秒，可用 `--timeout` 调整。
- `--check-only` 只检查库、激励、端口和两组原生计算计划，状态为 `PREFLIGHT_ONLY`。此时完整电路通过数为零。缺原件返回 `MISSING_MODEL`，错误绑定或损坏文件返回 `ERROR`，超时返回 `TIMEOUT`。任一选中工况出错或不符合判据，批次以非零状态结束。库快照不一致会中止审计。
- `--replay` 要求与求解时相同的 CircuitCraft 二进制、库、候选绑定和原厂文件。它重跑支路试验和预检，校验原生输入及波形摘要，读取两份原生 JSON 和外部二进制原始输出，按当前判据重新积分。原厂完整瞬态不会再次求解。只使用来源可信的本机记录，同目录的摘要不能证明来源。
- 如要合并既有 TPS62162 验收，在完整运行或复验命令中同时传入 `--tps62162-model "$ti_lib"` 和 `--tps62162-evidence "$archive"`。后者包含 `nominal/solved.json`、`fine/solved.json`、`engineering/solved.json` 及 `ngspice.json`。按[原有判据](vendor-startup.md#同工况自动对照)复算三组原生波形，外部数据使用该次摘要。只有对应模板、修订与库指纹一致且完整通过才单独计数。
- 终端输出批次状态和计数。私有的 `branches.json` 保留无源覆盖与正式库模型缺口，`report.json` 包含选定工况的测量值、三组对照及去重后的完整电路数量。总状态 `PASS` 表示选定工况通过，未选的模板仍计入 `full_circuit_pending`。完整运行目录的 `identity.json`、`native.json`、`fine.json`、`reference.raw` 用于复验。保留整套文件在本机，不把报告、原件或波形纳入源码仓库。

## 激励与测量

全部试验使用 27 °C 和标称无源件。VIN 在 100 µs 内线性升至目标值。输出用电阻负载，减载时以独立源注入目标电流的一半，恢复时撤销，两次转换各用 2 µs。LDO 和负载开关的使能信号在 150 µs 开始升至 3.3 V，上下沿各用 2 µs。关断时保持输出负载。负载开关的启动较慢，需给它足够时间后再减载。

| 工况 | 目标电流 | 减载 / 恢复 / 关断 / 截止（µs） | 三段稳态窗（µs） | 采样 / 加密内部步长上限 |
| --- | ---: | --- | --- | --- |
| buck | 300 mA | 360 / 460 / 持续使能 / 600 | 320–360、420–460、560–600 | 10 / 5 ns |
| ldo | 50 mA | 900 / 1200 / 1500 / 2500 | 800–900、1100–1200、1400–1500 | 100 / 50 ns |
| switch | 100 mA | 4300 / 4800 / 5500 / 6000 | 4200–4300、4700–4800、5400–5500 | 100 / 50 ns |

[测量工具](../tools/power_metrics.py)在原生输出或外部自适应时间轴上按窗口边界插值和梯形积分。启动时间从仿真零点起算，取输出首次达到目标值 90% 的时刻。降压另查开关活动、PG 和 FB。其余两种检查使能前的输出和关断后末点。电流取降压电感电流或其余两种电路的输入供电电流，包含输入电容和芯片自身的电流。

- 单次试验要求在首个稳态窗之前启动，窗口均压偏差不超过 3%，所有窗口极值在目标值的 ±5% 以内，减载和恢复期间最低输出不低于目标的 95%，全程最高输出不超过 105%。窗口电流允许偏差取 2 mA 与目标电流 5% 中较大者。LDO 和开关使能前输出绝对值须低于 10 mV，末点绝对值低于 50 mV。
- 标称对参考、加密对参考、加密对标称都要通过。稳态均压最大差限 10 mV，平均电流最大差限 3 mA，启动时间相对差限 5%，启动及阶跃极值差和关断末点差限 20 mV。另将外部 VOUT 线性插值到每个原生输出时刻，同一时刻的最大绝对差和均方根差分别不得超过额定值的 1% 和 0.1%。不按开关边沿对齐或平移波形。电流峰值差单列观察。
- 这些阈值用于软件回归。逐点差与两条曲线各自的极值之差度量不同。进一步判断限流、饱和、温升或实际启动余量还需偏压特性、布局寄生、温度角点和测量数据。

## 本机开发版结果

| 工况 | 原生输出点 | ngspice 47 点 | 原生 / 参考启动时间（µs） | 首窗原生均压 | 输出全程 RMS 差 | 最大逐点差 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| TPS62160 | 60,001 | 2,044,813 | 159.296 / 159.324 | 1.599996 V | 0.930 mV | 9.719 mV |
| TLV75533P | 25,001 | 26,134 | 177.514 / 177.383 | 3.312497 V | 1.454 mV | 26.934 mV |
| TPS22919 | 60,001 | 60,537 | 3384.845 / 3384.692 | 3.283392 V | 0.387 mV | 9.555 mV |

三项都通过。表中采用原生标称运行对 ngspice。TLV75533P 在使能上升沿 150.5 µs 的逐点差最大，两条曲线的全程输出峰值分别为 3.415739 V 和 3.414277 V。TPS22919 的最终输出约 −2.01 mV，参考也出现该负偏移。仅说明两种求解器对该宏模型的一致程度。

公开测试使用[合成波形和绑定](../tests/test_power_vendors.py)，包括单点掉压、门控误差、端口交换、采样缺失、原厂文件不匹配和存档篡改。运行命令为 `python3 -B -m unittest discover -s tests -p 'test_power_vendors.py'`。
