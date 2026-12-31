# 模拟前端与 ADC 采样链

在网表标题之后写一行 `.use analog`，便能在该网表的任意层级使用以下子电路。导入指令只接受内置名称，只能在顶层出现一次。模型由[同一份可读网表](../src/subckt/analog.cir)展开，不读取外部文件。实例参数使用标准的[子电路覆盖语法](subcircuits.md)。原有 `A` 元件仍保持原有行为。

```spice
Unity gain buffer
.use analog
Vhi hi 0 3.3
Vin in 0 DC 0.5 AC 1
Xbuf in out out hi 0 CC_OP sr=1meg gbw=5meg vos=1m
Rload out 0 10k
.op
.ac dec 20 10 100meg
.end
```

| 调用及引脚次序 | 默认参数 | 适用问题 |
|---|---|---|
| `X1 p n out hi lo CC_OP` | `aol=100k gbw=5meg sr=5meg vos=0 rout=10 head=20m rin=1g` | 有限开环增益、闭环带宽、偏置、负载、压摆与限幅 |
| `X2 p n out hi lo CC_CMP` | `vos=0 hyst=10m span=100u tp=100n rout=20` | 上下门限、短时反转、输出延迟 |
| `X3 p n ref out hi lo CC_INA` | `rf=10k rg=2k rd=10k mismatch=0 vos=0 gbw=10meg sr=10meg` | 差动增益、参考端偏置和电阻失配引起的共模转换 |
| `X4 src clk hold ref CC_TRACK` | `ron=80 roff=1t ch=20p leak=1t von=2 voff=1` | 采集时间、驱动阻抗、保持电容和漏电 |

电压用 V，电阻用 Ω，电容用 F，时间用 s，频率用 Hz，压摆率用 V/s。`sr=1meg` 即 1 V/µs。`p` 为同相端，`n` 为反相端，`hi` 和 `lo` 接高、低电源。`aol` 是线性增益，`mismatch` 是相对偏差。`vos`、`von`、`voff` 可为负，`hyst` 和 `head` 可为零，`mismatch` 须大于 −1，其他参数为正。采样开关要求 `ron < roff`、`von > voff`。

## 复算四个模拟电路

```sh
cargo build --release --locked
for circuit in driver comparator acquisition instrumentation
do
  target/release/circuitcraft solve "examples/analog/$circuit.cir" > "target/$circuit.json"
done
cargo test --release --test analog
```

- [电压跟随器](../examples/analog/driver.cir)的跨导级使用 `V(p,n)+vos`，极点频率为 `gbw/aol`。跨导电流受 `sr × C` 限制，极点另有泄放电阻，斜率会随工作点改变。输出串联 `rout` 前按两侧 `head` 限幅。示例中输出从约 0.501 V 升至 2.501 V，最大上升斜率约 0.999 V/µs。内部极点有防饱和反馈，供电不足以留出余量时，限制在两电源中点附近。为使全零初始迭代保留反馈斜率，限幅区间半宽最小为 1 pV。
- [比较器](../examples/analog/comparator.cir)用归一化内部电压 `s` 产生正反馈。驱动值为 `clip(0.5+(V(p,n)−vos+hyst×(s−0.5))/span,0,1)`。`tp` 是完全翻转激励下由初态到半幅的时间，实际延迟还取决于输入斜率。`hyst` 大于 `span` 时可形成明显迟滞。初始输入应在门限区外，避免工作点多解。示例中 1.49–1.51 V 的小反转没有触发翻转，两个半幅交点约在 5.6 和 19.3 µs。
- [仪表放大器](../examples/analog/instrumentation.cir)用三只运放闭环求解。理想输出为 `V(ref)+(1+2rf/rg)×V(p,n)`。`mismatch` 改变参考臂电阻 `rd×(1+mismatch)`，`vos` 加到第一级正侧。示例设定增益 11，100 Hz 小信号增益约 10.999。10 mV 差模输入、1.65 V 参考时输出约 1.760 V。
- [采样保持](../examples/analog/acquisition.cir)以 `V(clk,ref)` 控制电压开关。电容和漏电电阻均接 `ref`，开关关闭时有限的 `roff` 也参与工作点求解。保持电容的初始电压由直流偏置决定。两路输入由 0.5 V 跃升到 2.5 V，开关导通约 1 µs。在 3.1 µs 处，两路保持电压分别约为 2.500 V 和 1.128 V，差异来自 1 kΩ 与 100 kΩ 的驱动电阻。

## 采样链与自动验收

[完整输入](../examples/analog/adc.json)把 1.25 kHz 正弦信号送入跟随器，经 100 Ω 与 1 nF 驱动采样开关和 20 pF 保持电容。预热后每个时钟周期在保持阶段取一点，64 kS/s、256 点、5 个整周期。以 0–3.3 V 的 12 位理想量化器计算，示例全带 SINAD 约 73.15 dB，THD+N 约 0.0220%。记录的频率间隔为 250 Hz，指定 20 Hz 至 20 kHz 时第一个可积分频点是 250 Hz。短记录的量化误差依赖相位，满量程折算的 ENOB 可略高于 12 位。

```sh
target/release/circuitcraft spectrum examples/analog/adc.json > target/adc.json
python3 -B tools/verify_signal_chain.py --matrix auto
python3 -B tools/verify_signal_chain.py --matrix sparse
```

[验收脚本](../tools/verify_signal_chain.py)还检查[双音互调](spectrum.md)、[长瞬态窗口](power.md)、[多温度相关容差与并行一致性](study.md)。可用 `--out` 指定新目录保留原始报告，`--ngspice /path/to/ngspice` 可另用 ngspice 47 求解固定双音电路，并以独立的离散傅里叶计算复核两个载波与六个互调分量。高温开关案例保持 4.8 V 下限不变，将标称导通电阻从 30 mΩ 改为 27 mΩ，最差输出由 4.79715 V 提高到 4.80243 V。对比只改变仿真假设。

这些宏模型用于设计探索。它们没有完整模拟电源电流、输入共模范围、PSRR、输入失调漂移、真实过载恢复、器件噪声、时钟抖动及开关注入。激励参考和供电应由外部电路明确驱动。物理器件签核需要校准后的具体器件模型和实测数据。
