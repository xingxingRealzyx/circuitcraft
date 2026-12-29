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
- `source.kind = "samples"` 时指定 `probe`、以 V 或 A 表示的 `values`，再选填正值 `sample_rate_hz` 或等长秒数组 `time_s`，两者只能有一个。显式样本全部使用，周期末尾不要重复首样点。时间戳须严格递增，相对均匀网格的偏差不得超过步长的 10⁻⁷。不会自动插值、补零或丢弃末点。
- 输入上限为 6 MiB，FFT 接收 8 至 100,000 个采样。电路仍遵守网表大小、输出数量与瞬态积分预算。瞬态频谱沿用 [trace 的求解流程](power.md)，只存所选探针的波形。`--matrix auto|dense|sparse` 选定瞬态求解器。显式采样不运行电路求解。报告记录请求摘要，瞬态来源另记网表摘要、温度、探针和矩阵信息。

## 幅值与相位

矩形窗为默认值 `window = "rectangular"`。周期 Hann 窗用 `"hann"`，相干增益分别为 1 和 0.5。FFT 使用基 2 蝶形，其他长度用 Bluestein 卷积计算相同点数的 DFT。频率间隔 `bin_hz` 是采样率除以实际取样数。

`bins` 从直流起列出单边谱。峰值为变换模除以点数和相干增益，除直流和偶数长度的奈奎斯特点外再乘二。`phase_deg` 以记录首样点为时间原点，按余弦相位给出。小于或等于最大时域绝对值 10⁻¹² 的分量相位为 `null`。带符号的 `mean` 和含直流的 `rms` 使用原始样本。窗函数作用于完整输入，强直流偏置经 Hann 加窗会向相邻频点扩散。窗增益只补偿中心频点幅值，非整周期、邻近频率和混叠仍会引入误差。

## 谐波与 THD

省略 `harmonics` 时仅计算 FFT。指定 `fundamental_hz` 和 `max_order` 时，按原始时域样本联合最小二乘拟合直流与每阶的正弦、余弦，使用等权系数，不依赖 FFT 峰值选点和窗函数。给出的基频必须来自已知激励或已确认的测量值。至少记录一个基波周期，最高阶次 H 取 2 至 32，样本数至少 2H + 2，最高谐波与奈奎斯特频率的距离需大于 0.05 个频率间隔。

`orders[0]` 为基波，各项给出频率、峰值和相位。`thd_percent` 等于二至 H 次谐波峰值的平方和开根号，除以基波峰值后乘 100%。基波低于数值分辨率时返回错误。`residual_rms` 是减去拟合信号后剩余波形的有效值，不计入 THD，不能直接解释为电路噪声。`coherent` 按给定基频在记录内是否包含整数个周期判断，不能确认输入已达稳态。非整数周期、最高谐波每周期少于四个样点、较大的拟合残差均保留提示。建议在相同区间加密采样，再延长稳态区间核对结果。
