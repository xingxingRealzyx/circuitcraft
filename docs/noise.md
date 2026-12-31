# 噪声分析

CircuitCraft 0.6.0 可估算指定频带内的输出噪声、输入等效噪声，并找出对输出噪声贡献最大的器件。频谱使用单边幅度谱密度，积分结果为带内有效值。0.6.0 的工作温度为 27 °C。开发版支持 [温度和带内有效值研究](study.md)，电阻、开关偏置电导与 MOS 沟道热噪声使用指定温度。二极管 RS 的热噪声记在该管的 `series_thermal` 项。

## 从音频前置放大器开始

[示例](../examples/audio/preamp.cir)为同相放大器，信号源串联 2 kΩ，反馈电阻 RF 和接地电阻 RG 均为 10 kΩ。运放输入电压白噪声为 4 nV/√Hz，转角频率为 100 Hz，两个输入端各有 0.8 pA/√Hz 的独立电流噪声。参数为演示值。

在仓库根目录运行以下命令，一次对比两组反馈电阻。改动只用于传给求解器的网表副本。

```sh
cargo build --release --locked
target/release/circuitcraft check examples/audio/preamp.cir
python3 - <<'PY'
import json, pathlib, subprocess
original = pathlib.Path("examples/audio/preamp.cir").read_text()
for r in ["10k", "1k"]:
    deck = original.replace("RF out minus 10k", "RF out minus " + r)
    deck = deck.replace("RG minus 0 10k", "RG minus 0 " + r)
    raw = subprocess.check_output(["target/release/circuitcraft", "solve", "-"],
                                  input=deck, text=True)
    bias, noise = json.loads(raw)["analyses"]
    print(r, "bias", bias["voltages_v"]["out"][0], "V")
    print("output", noise["output_rms_v"] * 1e6, "µV RMS")
    print("input", noise["input_rms"] * 1e6, "µV RMS")
    for source in noise["contributions"][:3]:
        share = (source["output_rms_v"] / noise["output_rms_v"]) ** 2
        print(source["element"], source["mechanism"], f"{share:.1%}")
PY
```

| 反馈网络 | 输出直流电压 | 输出噪声 | 输入等效噪声 | 最大单项贡献 |
| --- | ---: | ---: | ---: | --- |
| RF = RG = 10 kΩ | 1.99996 V | 3.64889 µV RMS | 1.82449 µV RMS | RF、RG 各 27.4% |
| RF = RG = 1 kΩ | 1.99996 V | 2.31212 µV RMS | 1.15609 µV RMS | RS 约 54.6% |

两组的标称闭环增益均约为 2。20 Hz 至 22.05 kHz 内，降低反馈电阻后，输出噪声有效值下降约 36.6%。此时反馈网络的直流电流从约 100 µA 升至 1 mA。实际选型还要核对输出驱动能力、功耗、偏置电流和带宽。这个例子使用理想化的单极点运放，未验证具体产品。

## 网表与输出

```spice
.noise V(out) VIN dec 40 20 22050
.noise V(a,b) VIN lin 101 10 10k
.noise V(out) IIN dec 20 1 100k
```

- 输出为单端或差分电压。两个节点必须不同，默认参考地为 `0`。支持展开后的层级名。
- 第二个参数指定独立电压源或独立电流源。直流偏置保留。信号增益按该源的单位小信号计算，所有源的 AC 幅值和相位均不影响噪声。电压输入增益单位为 V/V，电流输入为 V/A。
- `lin` 给总点数，`dec` 给每十倍频程的点数。频率必须为正，终点不低于起点。噪声分析会补齐不足一个对数步长的末段，确保积分覆盖指定带宽。起止频率相同可做单点密度检查。受[采样与矩阵预算](matrix.md)约束。
- 可与工作点、直流、交流和瞬态指令同用。当前 `study` 与 `check-study` 不接受噪声指令。PCBCraft 原理图面板通过电压源激励，使用一个对地电压探针。

Rust 入口返回 `AnalysisResult::Noise`。CLI 在 `analyses` 中返回 `kind=noise`。读取时先按 `kind` 分支，噪声结果没有全电路的电压、电流波形。

| 字段 | 含义 |
| --- | --- |
| `output`、`reference`、`source`、`input_unit` | 输出两端、输入源及输入量纲 V 或 A |
| `frequency_hz`、`gain` | 频率与输入到输出的增益幅值 |
| `output_v_per_sqrt_hz`、`input_per_sqrt_hz` | 输出 V/√Hz，输入 V/√Hz 或 A/√Hz |
| `output_rms_v`、`input_rms` | 带内有效值，输出为 V，输入为 V 或 A |
| `contributions` | 逐项列出器件 `element`、物理机制 `mechanism` 和输出有效值 `output_rms_v`，从大到小排列 |
| `warnings` | 模型及频带的限制提示，可能同时出现多项 |

## 噪声源与参数

下表中的 S 为单边功率谱密度。电流噪声源单位 A²/Hz，电压噪声源单位 V²/Hz。T 使用开尔文，q 为元电荷，k 为玻尔兹曼常数，f 为赫兹。所有列出的源均按独立源处理。

| 模型 | 噪声机制与功率谱密度 |
| --- | --- |
| R | `thermal` 为 4kT/R |
| D | `shot` 为 2q·abs(Id)，`flicker` 为 KF·abs(Id)^AF / f |
| NPN、PNP | `collector_shot` 与 `base_shot` 分别为 2q·abs(Ic)、2q·abs(Ib)。`flicker` 注入基极与发射极之间，为 KF·abs(Ib)^AF / f |
| NMOS、PMOS | `channel_thermal` 为 4kT·(2/3)·abs(gm)。`flicker` 见下表 |
| OPAMP | 输入电压源 `voltage_white` 为 EN²，`voltage_flicker` 为 EN²·FCORNER/f。两个输入端的 `plus_current` 与 `minus_current` 分别为 IN² |

启用 [MOS 体二极管](charge.md#mos-体二极管)后，直流偏置及小信号传递函数包含体二极管贡献。沟道热噪声和闪烁噪声仍使用沟道跨导与沟道电流。当前未另计体二极管散粒噪声，正向导通时可能低估总噪声。

D、Q、M 的 KF 默认 0，AF 默认 1。MOS 的 KF 大于零时必须给出 TOX、W 与 L。Cox 是单位面积栅氧电容，按 3.9ε₀/TOX 计算。L 采用给定沟道长度，未计侧向扩散。不同 NLEV 对 KF 和 AF 的定义不同，导入模型时须核对来源。

| MOS 参数 | 闪烁噪声电流功率谱密度 |
| --- | --- |
| NLEV=0 | KF·abs(Id)^AF / (f·L²·Cox) |
| NLEV=1 | KF·abs(Id)^AF / (f·W·L·Cox) |
| NLEV=2（默认） | KF·gm² / (f^AF·W·L·Cox) |

上述约定可对照 ngspice 的[二极管](https://github.com/ngspice/ngspice/blob/master/src/spicelib/devices/dio/dionoise.c)、[双极型晶体管](https://github.com/ngspice/ngspice/blob/master/src/spicelib/devices/bjt/bjtnoise.c)和 [MOS1](https://github.com/ngspice/ngspice/blob/master/src/spicelib/devices/mos1/mos1noi.c) 噪声实现。OPAMP 为本工具扩展，EN 用 V/√Hz，IN 用 A/√Hz，FCORNER 用 Hz，默认均为 0。FCORNER 为正时 EN 必须为正。运放输出电阻参数仅控制传递特性，不单独加入热噪声。理想电源、受控源、电容和电感没有自身噪声。此版本未计器件间相关噪声、供电纹波、周期时变混频和外界干扰。

## 数值方法与结果边界

每个频点共用交流分析的线性化矩阵 A，包括选定偏置下的半导体小信号和电荷导数。对输出选择向量 c 解一次 Aᵀy = c。若某源的注入向量为 b，则其传递函数为 yᵀb，输出功率谱为源功率谱乘传递函数幅值的平方。差分探针在求模前相减，因此共模项可抵消。

按源、按频段积分功率谱。每个正值区间用通过两端的幂律函数解析积分，含零的区间使用线性梯形。输入等效积分先用各频点自身的信号增益平方折算。总有效值为各项积分之和开方。贡献占比用各项有效值平方除以总有效值平方。窄带谐振和陷波可能落在采样间隔内，关键频段应加密复算并观察积分是否稳定。

- `zero_gain` 表示某个采样点的增益幅值不超过 1e−15。该点的输入等效密度和整段输入有效值均为 `null`，保留输出结果及其他点的输入密度。
- `single_point` 表示积分带宽为零。此时读取频谱密度，有效值为 0，输入等效量仍受增益限制。
- `opamp_noise_unspecified` 表示有运放同时缺少有效的 EN 与 IN。部分参数省略时也应核实实际器件数据。`opamp_saturated` 表示偏置使运放限幅。
- `mos_weak_inversion_noise_approximation` 表示 [连续反型 MOS](semiconductor-p2.md) 两端均处弱反型，沟道热噪声仍沿用强反型饱和区近似。
- `mos_triode_approximation` 表示存在工作在线性区的 MOS，所用饱和区热噪声近似可能低估噪声。

[独立解析测试](../tests/noise.rs)覆盖音频放大器、差分抵消、偏置、动态电荷、频率端点与 8,192 和 32,768 个未知量的电阻链。[ngspice 47 对照](noise-reference.md)列出逐频点及积分误差，并解释变增益电路的输入积分差异。
