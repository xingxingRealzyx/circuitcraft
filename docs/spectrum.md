# 瞬态频谱和谐波失真

用 `spectrum` 检查整流、放大或开关波形中的频率分量。输入可用含一条瞬态指令的网表，也可直接给出等间隔电压或电流采样。命令行与 Rust 的 `circuitcraft::spectrum::solve` 和 `solve_with_backend` 接收同一份 JSON。结果格式为 `circuitcraft.spectrum/1`。

## 从半波整流器开始

[整流样例](../examples/spectrum/rectifier.json)对幅值 1 V、1 kHz 的正弦源串联一只二极管和 1 kΩ 电阻，观察负载电压。运行以下命令可比较半波整流和[三音基准](../examples/spectrum/tones.json)。

```sh
cargo build --release --locked
target/release/circuitcraft spectrum --matrix sparse examples/spectrum/rectifier.json > target/rectifier-spectrum.json
target/release/circuitcraft spectrum - < examples/spectrum/tones.json > target/tones-spectrum.json
python3 - <<'PY'
import json
from pathlib import Path
for name in ("rectifier", "tones"):
    r = json.loads(Path(f"target/{name}-spectrum.json").read_bytes())
    h = r["harmonics"]
    print(name, r["samples"], r["bin_hz"], "Hz/bin")
    print("DC", h["dc"], "V", "THD", h["thd_percent"], "%")
    for k, order in enumerate(h["orders"], 1):
        print(k, order["frequency_hz"], "Hz", order["peak"], "V peak")
    print("residual", h["residual_rms"], "V RMS", r["warnings"])
PY
```

| 指标 | 整流样例 | 三音基准 |
| --- | ---: | ---: |
| 采样数 | 400 | 16 |
| 频率间隔 | 500 Hz | 1 kHz |
| 直流分量 | 0.108667 V | 0.5 V |
| 1 kHz 峰值 | 0.192895 V | 1 V |
| 2 kHz 峰值 | 0.131444 V | 0.03 V |
| 3 kHz 峰值 | 0.061034 V | 0.04 V |
| 最高拟合阶数 | 10 | 3 |
| THD | 75.90143% | 5% |

三音样例使用同相余弦，二、三次谐波的峰值平方和开根号等于 0.05 V。整流样例的残差约 2.52 mV RMS，超过基波峰值的 1%，输出保留高阶分量未完全拟合的提示。[独立测试](../tests/spectrum.rs)用二分法求解 27 °C 下的 Shockley 方程和电阻负载线，再对各样点做直接离散傅里叶变换。对比稠密与稀疏瞬态路径时，各阶峰值误差要求低于 1 nV，THD 误差低于 0.000001 个百分点。这只核验理想模型下的数值一致性。

## 取样和探针

- `source.kind = "transient"` 要求 `netlist` 只包含一条分析指令 `.tran step stop`。`probe = "voltage"` 时 `target` 填非地节点，可用 `reference` 指定另一节点，默认对地。`probe = "current"` 时 `target` 填器件名，电流以流入第一端为正。探针名称按 ASCII 忽略大小写，输出保留原写法。
- `start_s` 默认 0，`stop_s` 默认瞬态结束时间，均须落在输出网格上。采样区间左闭右开，整数个周期的两个端点只保留第一个。起点前的电路照常积分。求解器仍计算额外激励折点，频谱只选取规则网格上的原始采样，排除的区间内折点数记在 `source.extra_breakpoints`。窄脉冲需要缩小输出步长再核对。
- 瞬态可设正整数 `source.stride`，默认 1。从 `start_s` 起，每隔指定数量的规则输出间隔取一个样点，最后一个落在 `stop_s` 之前的有效点也保留。抽取后至少保留 8 个样点，`sample_rate_hz` 反映抽取后的采样率。抽取不添加数字低通。可用[采样保持前端](../examples/analog/adc.json)检查开关相位、保持电容和抗混叠条件。
- `source.kind = "samples"` 时指定 `probe`、以 V 或 A 表示的 `values`，再选填正值 `sample_rate_hz` 或等长秒数组 `time_s`，两者只能有一个。显式样本全部使用，周期末尾不要重复首样点。时间戳须严格递增，相对均匀网格的偏差不得超过步长的 10⁻⁷。不会自动插值、补零或丢弃末点。
- 输入上限为 6 MiB，FFT 接收 8 至 100,000 个采样。电路仍遵守网表大小、输出数量与瞬态积分预算。瞬态频谱沿用 [trace 的求解流程](power.md)，只存所选探针的波形。`--matrix auto|dense|sparse` 选定瞬态求解器。显式采样不运行电路求解。报告记录请求摘要，瞬态来源另记网表摘要、温度、探针和矩阵信息。

## 幅值与相位

矩形窗为默认值 `window = "rectangular"`。周期 Hann 窗用 `"hann"`，相干增益分别为 1 和 0.5。FFT 使用基 2 蝶形，其他长度用 Bluestein 卷积计算相同点数的 DFT。频率间隔 `bin_hz` 是采样率除以实际取样数。

`bins` 从直流起列出单边谱。峰值为变换模除以点数和相干增益，除直流和偶数长度的奈奎斯特点外再乘二。`phase_deg` 以记录首样点为时间原点，按余弦相位给出。小于或等于最大时域绝对值 10⁻¹² 的分量相位为 `null`。带符号的 `mean` 和含直流的 `rms` 使用原始样本。窗函数作用于完整输入，强直流偏置经 Hann 加窗会向相邻频点扩散。窗增益只补偿中心频点幅值，非整周期、邻近频率和混叠仍会引入误差。

## 谐波与 THD

省略 `harmonics`、`quality` 与 `intermodulation` 时仅计算 FFT。指定 `fundamental_hz` 和 `max_order` 时，按原始时域样本联合最小二乘拟合直流与每阶的正弦、余弦，使用等权系数，不依赖 FFT 峰值选点和窗函数。给出的基频必须来自已知激励或已确认的测量值。至少记录一个基波周期，最高阶次 H 取 2 至 32，样本数至少 2H + 2，最高谐波与奈奎斯特频率的距离需大于 0.05 个频率间隔。

`orders[0]` 为基波，各项给出频率、峰值和相位。`thd_percent` 等于二至 H 次谐波峰值的平方和开根号，除以基波峰值后乘 100%。基波低于数值分辨率时返回错误。`residual_rms` 是减去拟合信号后剩余波形的有效值，不计入 THD，不能直接解释为电路噪声。`coherent` 按给定基频在记录内是否包含整数个周期判断，不能确认输入已达稳态。非整数周期、最高谐波每周期少于四个样点、较大的拟合残差均保留提示。建议在相同区间加密采样，再延长稳态区间核对结果。

## THD+N、SINAD 和 ENOB

[理想量化示例](../examples/spectrum/adc-quality.json)取 4,096 点，采样率 125 kS/s，正弦源在记录内完成 31 周期。顶层 `quality` 可与 `harmonics` 同时指定，二者必须使用同一基频。两种测量均独立于显示用的 FFT 窗。

```sh
target/release/circuitcraft spectrum examples/spectrum/adc-quality.json > target/adc-spectrum.json
target/release/circuitcraft spectrum examples/spectrum/two-tone.json > target/imd-spectrum.json
cargo test --locked --offline --test signal_quality --test spectrum
```

| `quality` 字段 | 用途 |
| --- | --- |
| `fundamental_hz` | 必填，已知正弦频率，至少一个周期，每周期多于四点 |
| `full_scale_peak` | 可选，正的满量程峰值，等于输入跨度的一半，与探针同单位 |
| `midscale` | 量程中心，默认 0。0 至 3.3 V 时中心和满量程峰值均填 1.65 V |
| `quantizer_bits` | 可选，2 至 24 位。与 `midscale` 一样需要先指定量程 |
| `band_hz` | 可选，包含基频的非负区间，如 `[20,20000]`，上限不超过奈奎斯特频率 |

设拟合的基波峰值为 A。程序联合最小二乘拟合直流与基波的正弦、余弦。`signal_rms` 为 A/√2，`noise_distortion_rms` 是仅减去直流与基波后的残差有效值，仍含谐波与杂散。二者按残差除以信号得到比值 r。`thdn_percent` 为 100r，`thdn_db` 为 20 log₁₀ r，`sinad_db` 与该分贝值互为相反数。全带 ENOB 按 log₂(满量程峰值 / (√3 × 残差有效值)) 计算。未指定量程时用 A 作为满量程峰值，结果只对应当前激励的等效位数。计算依据见 [TI MSPM0 ADC 噪声分析第 4 页](https://www.ti.com/lit/an/slaaeo8a/slaaeo8a.pdf#page=4)与 [ADI 的动态参数说明](https://www.analog.com/en/resources/technical-articles/defining-and-testing-dynamic-parameters-in-highspeed-adcs-part-1.html)。

指定量化位数后，先按输入跨度除以 2 的位数次幂得到 `lsb`，均匀分箱，超量程时饱和，以箱中心值重建。FFT、谐波和质量测量使用相同记录。已有实测数据应省略量化位数，避免再次量化。仅指定量程时保持原始波形。`overrange_samples` 在量化前统计范围以外的点，发生越界时 ENOB 为空。未指定量程时越界计数为空。已截幅的实测数据仍需自行检查饱和码。基波不可辨认时返回错误。残差低于数值分辨率时不给出 THD+N、SINAD 和 ENOB，避免将舍入误差换算为有效位数。

指定 `band_hz` 还会生成 `in_band`。在整周期记录中，对未加窗的残差做 DFT，按 Parseval 等式累加闭区间内频点的功率。跳过直流，偶数长度记录的奈奎斯特点仅计一次。频带必须覆盖基频和至少一个其他非直流频点。`first_bin_hz` 与 `last_bin_hz` 是实际积分边界。此操作仅统计频点，带外非相干分量仍可能泄漏进来。全带指标不受该选项影响。

示例以 12 位量化，得到约 232.23 µV 全带残差、0.021895% THD+N、73.193 dB SINAD、12.002 等效位。指定 20 Hz 至 20 kHz 后，实际频点为 30.52 Hz 至 19,989.01 Hz，带内 THD+N 为 0.01276%，SINAD 为 77.885 dB。有限记录的量化误差可能使等效位数略高于理想标称值。该实验未加入真实器件的时钟抖动、热噪声、非线性码宽或参考噪声。非整周期仍可查看全带拟合结果，须评估频率偏差、记录长度和残差。任何抽样都无法仅靠已有样本辨别全部混叠，建议提高采样率重复试验。

## 双音互调

[双音示例](../examples/spectrum/two-tone.json)用 900 Hz 与 1,100 Hz、各 0.5 V 峰值的正弦驱动三次多项式放大器。顶层 `intermodulation` 只接受 `lower_hz` 和 `upper_hz`，要求 0 < f₁ < f₂，使用独立于单音质量与谐波分析的记录。两个载波、各自二三次谐波和以下 6 个互调分量与直流一起拟合。至少取 26 点，各频率及直流需相隔至少一个频点，最高三次谐波必须低于奈奎斯特频率超过 0.05 个频点。重合、近邻、缺失载波和已知目标混叠会被拒绝。有关互调频率和谐波混叠见 [ADI MT-012](https://www.analog.com/media/en/training-seminars/tutorials/mt-012.pdf)。

| 分量 | 频率 Hz | 峰值 V |
| --- | --- | ---: |
| 两个载波 | 900、1,100 | 0.505625 |
| 二阶差频与和频 | 200、2,000 | 0.012500 |
| 三阶差频的绝对值 | 700、1,300 | 0.001875 |
| 三阶和频 | 2,900、3,100 | 0.001875 |

`products` 中各项 `dbc` 以较强载波为基准，`worst_close_in_im3_dbc` 取两个三阶差频产物中的较大值。`imd2_percent`、`imd3_percent` 和 `imd_percent` 分别用对应互调分量的峰值平方和开根号，除以两个载波峰值平方和的平方根，再乘 100%。纯谐波单独参与拟合，不计入互调。没有可辨识产物时，对应比值字段为空。该例总互调 2.5272%，近端三阶 −48.6165 dBc。不同频率选择、参考电平和合并方法得到的互调指标不可直接横向对比。

[解析回归](../tests/signal_quality.rs)以多项式展开的载波、互调分量及相位无关的幅值为参考，并检查非整周期、不同幅度和欠采样。另以 ngspice 47 运行相同双音电路，将 `.tran` 改为 `.tran 10u 10m 0 100n`，执行 `run`、`linearize v(out)`、`set numdgt=15`、`wrdata out.dat v(out)`。保留前 1,000 点去掉重复末点，用直接 DFT 计算每个频率的峰值 2|Σ xₖ exp(−j2πftₖ)|/1,000。八个频率中峰值差最大约 31.1 nV，六个互调分量中最大约 4.9 nV。
