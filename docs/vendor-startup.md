# TPS62162 完整模型启动与负载阶跃对照

[独立复验脚本](../tools/check_tps62162_startup.py)从本机获授权的器件库读取 C40256 典型应用，核对符号与无源件标称值，再用 ngspice 47 运行 TI 原版 TPS62162 瞬态模型。结果只作 CircuitCraft 原生开发的对照。报告保留 `scope = external_reference_only` 及 `native_circuitcraft = NOT_TESTED`，不会改变器件审核、板级验收或生产状态。CircuitCraft 常规计算无需 ngspice。

## 本机复验

使用可信的本机 PCBCraft-Library 发布和 `craft-library` SDK。准备 TI 原版 SLVM430B 文件 `TPS62162_TRANS.lib` 及支持 PSpice 兼容模式的 ngspice 47。脚本只读取本机输入，不自动下载。未随仓库附带器件库、厂商模型或项目。将以下变量设为各文件和目录的实际路径。

```sh
out="$(mktemp -d)"
python3 -B tools/check_tps62162_startup.py \
  --library "$library_root" --sdk "$sdk" \
  --ti-model "$ti_model" --ngspice "$ngspice" \
  --result "$out/startup.json"
```

脚本校验模板的状态、版本及库指纹。用 SDK 逐件核对型号、引脚、焊盘、连接和无源标称值。核对 VIN、EN、AGND、PGND、ETPAD、PG、FB、VOS、SW 端口顺序，其中 ETPAD 对应封装 EP。只允许与既定拓扑相符的连接。求解网表仅由固定指令和白名单标记生成，绝不插入料号、用户路径或自由文本。SLVM430B 文件的 SHA-256 必须等于 `3b45f99c732bd4f46f6ef279a404f931ff6f47d860fc4aa79257f1b8eb1d3a82`。

ngspice 启动参数为 `-n -D ngbehavior=psa -b`，采用隔离工作目录和临时用户目录，900 秒超时。结束后清理临时模型与二进制波形。求解中断、警告、探针顺序不符、波形残缺或输入摘要变化都会中止。只有数据完整时才写报告，数值判据不通过则保留失败结果并返回非零状态。输出路径须在器件库外，已有文件不会覆盖。

无需器件库、模型和外部求解器即可运行[合成数据单测](../tests/test_vendor_startup.py)。

```sh
python3 -B -m unittest discover -s tests -p test_vendor_startup.py
```

## 工况与判据

- 5 V 输入在 100 µs 内线性升起。EN 与 VIN 连接，FB 接地，VOS 采样输出。使用 10 µF 输入电容、22 µF 输出电容、2.2 µH 电感和 100 kΩ PG 上拉。外接无源件均用标称理想模型。
- 11 Ω 电阻在 3.3 V 时吸收 300 mA。在 500 至 502 µs 向输出线性注入 150 mA，用于减载。620 至 622 µs 撤去注入，恢复原负载。负载随电压变化，报告给出实际均值。Gear 积分，`reltol=0.001`，最大步长 10 ns，仿真至 800 µs。
- 输出首次到达 2.97 V 应在 100 至 450 µs 之间，全程峰值与阶跃期间最低值须位于 3.3 V ±5% 对应边界内。三个稳态窗口各要求电压在 ±3% 内，PG 高于 3 V，SW 高于 4 V、低于 1 V 且至少 5 次上升穿越 2.5 V。满载两段平均负载须高于 280 mA，减载段低于 170 mA。
- 采用时间加权的梯形积分，在窗口边界线性截断。电流平衡残差为平均电感电流减去平均负载电流及输出电容净充电电流 `22 µF × ΔV / Δt`，绝对值须小于 2 mA。平均负载包括 11 Ω 支路和 PG 上拉电流，再扣除减载注入量。所有判据均为本回归的检查值。

## R30、应用修订 1 的一次实跑

运行取得 2,827,530 个自适应时间点。输出在 248.385 µs 到达额定值的 90%，电感峰值电流约 0.895 A。减载后最高 3.303528 V，恢复负载后最低 3.295065 V。完整波形用于计算，报告中的 `preview` 每隔约 5 µs 留一个点，仅适合快速看趋势。

| 统计窗口 | 平均负载 | 平均电压 | 峰峰纹波 | 电流平衡残差 |
| --- | ---: | ---: | ---: | ---: |
| 450–500 µs | 299.956 mA | 3.299515 V | 1.151 mV | 2.97 µA |
| 570–620 µs | 149.924 mA | 3.299162 V | 1.076 mV | 2.91 µA |
| 750–800 µs | 299.940 mA | 3.299336 V | 1.136 mV | 2.97 µA |

本次外部对照通过。参考接线未覆盖板级寄生、输入电源阻抗、电感直流电阻、电容 ESR 与直流偏置、温漂和实物负载。SW 阈值穿越数用于检查开关动作，振铃可能造成重复计数。纹波及瞬态极值仍需用更细时间步、非理想模型与实物测量核验。

## 原生同工况复验

[原生脚本](../tools/check_tps62162_native.py)先执行同一套器件、端口、BOM、默认工况及原厂库指纹校验。随后内嵌本地模型，使用 CircuitCraft 原生 `trace` 计算，不执行外部指令。积分算法、误差控制和时间网格均独立。完整模式按每 10 ns 保存 VIN、VOUT、SW、PG 和 L1 五路探针，原生矩阵为 660 个未知量。输出网格上的极值与 ngspice 自适应内部极值应分别解读。

```sh
python3 -B tools/check_tps62162_native.py --library "$library_root" --sdk "$sdk" \
  --ti-model "$ti_model" --bin target/release/circuitcraft > "$out/early.json"
python3 -B tools/check_tps62162_native.py --library "$library_root" --sdk "$sdk" \
  --ti-model "$ti_model" --bin target/release/circuitcraft --ramp > "$out/ramp.json"
python3 -B tools/check_tps62162_native.py --library "$library_root" --sdk "$sdk" \
  --ti-model "$ti_model" --bin target/release/circuitcraft --full --check-only > "$out/preflight.json"
python3 -B tools/check_tps62162_native.py --library "$library_root" --sdk "$sdk" \
  --ti-model "$ti_model" --bin target/release/circuitcraft --full > "$out/native.json"
```

默认只计算输入缓升的首个 1 µs，电压源从 0 V 升至 50 mV。用 `--ramp` 可复验前 60 µs，输入升至 3 V。两种模式实跑均返回 `RAMP_ONLY`，分别核验了 11 和 6,001 个采样时刻及输入斜率，未覆盖完整启动或负载阶跃。完整模式的 `PREFLIGHT_ONLY` 表示已核对 80,001 个时间点的计算计划。只有完整求解且通过上文工况检查的报告才可标注 `PASS`。超时、积分错误、超限分别记录为 `TIMEOUT`、`SOLVER_ERROR`、`FAIL` 并以非零状态结束。

本次原生完整工况返回 `SOLVER_ERROR`。约 68.109 µs 时牛顿迭代仍未收敛，继续缩步已无法在当前浮点时间与下一时刻之间表示半步。没有得到完整的 800 µs 原生波形。完整启动、稳压与负载阶跃的原厂模型数据仍只来自外部对照。

[通用 PI 控制器示例](power.md)用同一标称外围和激励运行 800 µs，可验证 CircuitCraft 的原生闭环仿真。控制律并非厂商模型，不应使用该结果对特定芯片签核。
