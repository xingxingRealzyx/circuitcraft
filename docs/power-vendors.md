# 电源应用的原厂模型对照

[批量工具](../tools/check_power_vendors.py)先运行[电源模板支路检查](power-templates.md)，再对选定模板执行完整瞬态。每个新工况使用同一个原厂文件和同一套外围电路，分别求解两次 CircuitCraft Gear。首批三个工况各运行一次 ngspice 47，第二批五个工况另用 ngspice 47 KLU 计算两种最大步长并检查收敛性。可另行复算 [TPS62162 的历史波形](vendor-startup.md)。这些结果只覆盖指定的宏模型和工况，未对照实板。

## 离线输入

需要 Python 3.9+、开发版 CircuitCraft、带候选索引的自有库 R30/M26 及对应 SDK。外部对照使用支持 PSpice 兼容模式的 ngspice 47。第二批要求 KLU，并核对求解器日志确认实际启用。CircuitCraft 的原生求解无需 ngspice。脚本不下载文件，模型使用者须另行取得原件并遵守适用条款。

| 参数 | 原厂未加密瞬态模型 | 原始文件名 | 试验接法 |
| --- | --- | --- | --- |
| `--case buck` | [TPS62160DSGR · SLVM428](https://www.ti.com/lit/zip/SLVM428) | `TPS62160_TRANS.lib` | 5 V 转 1.6 V，FB 接等值分压，VOS 接输出，PG 上拉 |
| `--case ldo` | [TLV75533PDBVR · SBVM831](https://www.ti.com/lit/zip/SBVM831) | `TLV75533P_TRANS.lib` | 4.3 V 转 3.3 V，独立 EN，模型的 NC 引出到独立悬空节点 |
| `--case switch` | [TPS22919DCKR · SLVMCW8](https://www.ti.com/lit/zip/SLVMCW8) | `TPS22919_TRANS.lib` | 3.3 V 输入，独立 ON，QOD 接输出，物理 NC 脚没有模型端口 |
| `--case ldo18` | [TLV75518PDBVR · SBVM840](https://www.ti.com/lit/zip/SBVM840) | `TLV75518P_TRANS.lib` | 4.3 V 转 1.8 V，独立 EN |
| `--case ldo28` | [TLV75528PDBVR · SBVM828](https://www.ti.com/lit/zip/SBVM828) | `TLV75528P_TRANS.lib` | 4.3 V 转 2.8 V，独立 EN |
| `--case always` | [TPS70933DBVR · SBVM571A](https://www.ti.com/lit/zip/SBVM571A) | `TPS70933_TRANS.lib` | 5 V 转 3.3 V，EN 与 NC 分别悬空，常开 |
| `--case slew` | [TPS22918DBVR · SLVMBI6A](https://www.ti.com/lit/zip/SLVMBI6A) | `TPS22918_TRANS.lib` | 3.3 V 输入，CT 悬空，QOD 接输出 |
| `--case bias` | [TPS22965DSGR · SLVM831B](https://www.ti.com/lit/zip/SLVM831B) | `TPS22965_TRANS.lib` | 3.3 V 输入，5 V 偏置，CT 悬空，两个输入脚相连、两个输出脚相连，裸露焊盘接地 |

`--vendor-dir` 指向包含表中原件的目录或库工具生成的临时目录。保留换行和文件字节。工具核对独立固定的原件摘要、子电路入口和端口顺序，再解码行尾和注释。按 CP1252 解码注释。候选条目只用于这组测试，正式 SDK 仍拒绝按已审核模型导出它们。

[工况定义](../tools/power_cases.py)用 SDK 核对主芯片与全部外围的型号、器件版本、引脚和焊盘映射、标称参数、模板端口、接线和默认工况。元件、模型文件名和网表语句来自固定试验定义，脚本不会执行模板中的命令或表达式。每批使用同一份可信的只读库快照。原生请求通过标准输入传递，外部求解在隔离的临时目录进行。

## 运行与复验

在 CircuitCraft 根目录运行。先设置 `vendor_dir` 为库外的原件目录，`ngspice` 为可执行文件路径。下例中的临时目录需要能保存约 320 MiB 波形。

```sh
cargo build --release --locked
library=../pcbcraft-library
cargo build --release --locked --manifest-path "$library/sdk/Cargo.toml"
work=$(mktemp -d)
cp "$library/sdk/target/release/craft-library" "$work/craft-library"
cp target/release/circuitcraft "$work/circuitcraft"
sdk="$work/craft-library"
run_power_checks() {
  python3 -B tools/check_power_vendors.py --bin "$work/circuitcraft" \
    --library "$library" --sdk "$sdk" --vendor-dir "$vendor_dir" "$@"
}

run_power_checks --check-only --out "$work/check"
run_power_checks --ngspice "$ngspice" --jobs 3 --out "$work/run"
run_power_checks --replay "$work/run" --out "$work/replay"
```

- 每次指定新的库外、仓库外输出目录。新求解未指定 `--case` 时运行表中八个工况，也可重复传入不同的 `--case`。例如只用 `--case ldo` 复核线性稳压器。各应用顺次执行，`--jobs` 控制同一工况内同时运行的求解数，范围 1 至 3，默认 1。降压瞬态可能需要数分钟。每次原生求解的默认超时为 7,200 秒，可用 `--timeout` 调整。
- `--check-only` 只检查库、激励、端口和两组原生计算计划，状态为 `PREFLIGHT_ONLY`。此时完整电路通过数为零。缺原件返回 `MISSING_MODEL`，错误绑定或损坏文件返回 `ERROR`，超时返回 `TIMEOUT`。任一选中工况出错或不符合判据，批次以非零状态结束。库快照不一致会中止审计。
- 仅有一批原件时，按表中工况逐一传入 `--case`。使用 ZIP 时，先在器件库运行 `python3 -B tools/stage_ti_p1.py --batch all --vendor-dir "$vendor_dir" --out "$work/private"`，将 `vendor_dir` 改为该输出目录。只准备一批可用 `--batch first` 或 `--batch second`。
- 增量求解示例为 `run_power_checks --ngspice "$ngspice" --reuse "$first_run" --jobs 3 --out "$work/combined"`。每个 `--reuse` 接受一份带报告的原始运行目录。对于已记录的工况，核对求解器、输入、绑定与波形摘要，重新测量后复制所需文件。仅对未记录的工况求解。重复来源、损坏记录和版本不符都报错。不要同时重编所用的可执行文件。新目录可以独立复验。
- `--replay` 默认复算原报告声明的候选工况，兼容首批三款。可用 `--case` 选择子集。复验要求与求解时相同的 CircuitCraft 二进制、库、候选绑定和原厂文件。它重跑支路试验和预检，校验原生输入及波形摘要，读取两份原生 JSON 和外部二进制原始输出，按当前判据重新积分。原厂完整瞬态不会再次求解。只使用来源可信的本机记录，同目录的摘要不能证明来源。
- 如要合并既有 TPS62162 验收，在完整运行或复验命令中同时传入 `--tps62162-model "$ti_lib"` 和 `--tps62162-evidence "$archive"`。后者包含 `nominal/solved.json`、`fine/solved.json`、`engineering/solved.json` 及 `ngspice.json`。按[原有判据](vendor-startup.md#同工况自动对照)复算三组原生波形，外部数据使用该次摘要。只有对应模板、修订与库指纹一致且完整通过才单独计数。
- 终端输出批次状态和计数。私有的 `branches.json` 保留无源覆盖与正式库模型缺口，`report.json` 包含选定工况的测量值、各组对照及去重后的完整电路数量。总状态 `PASS` 表示选定工况通过，未选的模板仍计入 `full_circuit_pending`。完整运行目录的 `identity.json`、`native.json`、`fine.json`、`reference.raw` 用于复验。第二批还需 `reference_fine.raw`。保留整套文件在本机，不把报告、原件或波形纳入源码仓库。

`templates.csv` 每个电源应用一行。分别查看支路结果 `isolated_passives`、正式主芯片模型状态 `released_main_model` 与完整电路结果 `full_circuit`。未选择为 `NOT_SELECTED`。只有完整电路列的 `PASS` 计入通过数。来源列 `source` 分别标明新求解、增量复用、回放和独立的 TPS62162 存档。CSV 含自有库料号，按本机私有报告处理。

## 激励与测量

全部试验使用 27 °C 和标称无源件。VIN 在 100 µs 内线性升至目标值。输出用电阻负载，减载时以独立源注入目标电流的一半，恢复时撤销，两次转换各用 2 µs。接有 EN 或 ON 激励的工况，其控制信号在 150 µs 开始升至 3.3 V，上下沿各用 2 µs。关断时保持输出负载。TPS22965 的 5 V 偏置和 VIN 同步上升，逐点核对两路电压。TPS70933 不外加使能脉冲。

| 工况 | 目标电流 | 减载 / 恢复 / 关断 / 截止（µs） | 三段稳态窗（µs） | 采样 / 加密内部步长上限 |
| --- | ---: | --- | --- | --- |
| buck | 300 mA | 360 / 460 / 持续使能 / 600 | 320–360、420–460、560–600 | 10 / 5 ns |
| ldo | 50 mA | 900 / 1200 / 1500 / 2500 | 800–900、1100–1200、1400–1500 | 100 / 50 ns |
| switch | 100 mA | 4300 / 4800 / 5500 / 6000 | 4200–4300、4700–4800、5400–5500 | 100 / 50 ns |
| ldo18、ldo28 | 50 mA | 900 / 1200 / 1500 / 2500 | 800–900、1100–1200、1400–1500 | 100 / 50 ns |
| always | 50 mA | 1500 / 2000 / 常开 / 2500 | 1400–1500、1900–2000、2400–2500 | 100 / 50 ns |
| slew、bias | 100、200 mA | 1000 / 1400 / 1800 / 2300 | 900–1000、1300–1400、1700–1800 | 100 / 50 ns |

[测量工具](../tools/power_metrics.py)在原生输出或外部自适应时间轴上按窗口边界插值和梯形积分。启动时间从仿真零点起算，取输出首次达到目标值 90% 的时刻。降压另查开关活动、PG 和 FB。有独立使能激励的工况检查使能前的输出和关断后末点。电流取降压电感电流或其余电路的 VIN 供电电流。TPS22965 的测量不含 VBIAS 支路。

- 单次试验要求在首个稳态窗之前启动，窗口均压偏差不超过 3%，所有窗口极值在目标值的 ±5% 以内，减载和恢复期间最低输出不低于目标的 95%，全程最高输出不超过 105%。窗口电流允许偏差取 2 mA 与目标电流 5% 中较大者。有控制激励的工况在使能前输出绝对值须低于 10 mV，末点绝对值低于 50 mV。
- 首批标称对参考、加密对参考、加密对标称均须通过。第二批对照采用相同的 Gear 方法与 0.001 相对容差，外部步长上限分别为 10 ns 和 5 ns。四条波形的六组两两比较均须通过。稳态均压最大差限 10 mV，平均电流最大差限 3 mA，启动时间相对差限 5%，启动及阶跃极值差和关断末点差限 20 mV。另将外部 VOUT 线性插值到每个原生输出时刻，同一时刻的最大绝对差和均方根差分别不得超过额定值的 1% 和 0.1%。不按开关边沿对齐或平移波形。电流峰值差单列观察。
- 这些阈值用于软件回归。逐点差与两条曲线各自的极值之差度量不同。进一步判断限流、饱和、温升或实际启动余量还需偏压特性、布局寄生、温度角点和测量数据。

## 本机开发版结果

| 工况 | 原生输出点 | ngspice 47 点 | 原生 / 参考启动时间（µs） | 首窗原生均压 | 输出全程 RMS 差 | 最大逐点差 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| TPS62160 | 60,001 | 2,044,813 | 159.296 / 159.324 | 1.599996 V | 0.930 mV | 9.719 mV |
| TLV75533P | 25,001 | 26,134 | 177.514 / 177.383 | 3.312497 V | 1.454 mV | 26.934 mV |
| TPS22919 | 60,001 | 60,537 | 3384.845 / 3384.692 | 3.283392 V | 0.387 mV | 9.555 mV |
| TLV75518P | 25,001 | 250,811 | 175.751 / 175.737 | 1.806862 V | 0.415 mV | 13.077 mV |
| TLV75528P | 25,001 | 250,770 | 176.712 / 176.720 | 2.810619 V | 0.126 mV | 3.175 mV |
| TPS70933 | 25,001 | 250,372 | 183.632 / 183.643 | 3.299501 V | 0.191 mV | 1.392 mV |
| TPS22918 | 23,001 | 230,954 | 278.115 / 278.106 | 3.294638 V | 0.228 mV | 1.804 mV |
| TPS22965 | 23,001 | 230,386 | 405.997 / 405.981 | 3.296442 V | 0.078 mV | 0.296 mV |

表中采用原生标称运行对第一条 ngspice 参考。第二批首轮使用默认线性求解器、最大步长 100 ns。两个 TLV755P 的瞬时偏差超限，TPS22918 外部求解在约 548 µs 中断。切换到 KLU 并加密外部采样后，五款均通过六组对照，保留原有阈值、激励和原厂文件。仅限表中工况。两个外部步长的结果见报告中的 `reference_fine_vs_reference`。

TLV75533P 在使能上升沿 150.5 µs 的逐点差最大，两条曲线的全程输出峰值分别为 3.415739 V 和 3.414277 V。TPS22919 的最终输出约 −2.01 mV，参考也出现该负偏移。仅说明两种求解器对该宏模型的一致程度。

公开测试使用[合成波形和绑定](../tests/test_power_vendors.py)，包括单点掉压、门控误差、端口交换、采样缺失、原厂文件不匹配和存档篡改。运行命令为 `python3 -B -m unittest discover -s tests -p 'test_power*.py'`。
