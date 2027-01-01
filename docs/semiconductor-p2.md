# 半导体模型与换向验证

有三个可独立开启的模型选项。既有网表省略它们时保留原有方程。示例均使用合成参数，方便分别观察微弱漏极电流、二极管换向和双极型晶体管增益下降。

| 器件 | 模型卡参数 | 含义 |
|---|---|---|
| NMOS、PMOS | `NFACTOR` | 指定 1 至 10 的斜率因子，启用连续反型模型。省略时使用原有平方律和硬截止 |
| NMOS、PMOS | `N`、`TT` | 体二极管理想因子大于 0，默认 1。扩散渡越时间单位为秒，默认 0，正值时须有有效的正饱和电流 |
| NPN、PNP | `IKF`、`IKR` | 正向和反向高注入拐点电流，单位为安培。省略或置 0 时关闭对应项 |

## 直接运行

```sh
cargo build --release --locked
target/release/circuitcraft solve examples/semiconductors/mos-weak.cir
target/release/circuitcraft solve examples/semiconductors/mos-recovery.cir
target/release/circuitcraft solve examples/semiconductors/bjt-injection.cir
target/release/circuitcraft solve examples/semiconductors/bjt-reverse.cir
```

四个例子都含工作点、直流扫描、交流小信号和瞬态分析。电流方向取流入物理漏极或集电极，瞬态包括相应端口的位移电流。`.temp` 控制热电压和已有的结电流温度律。斜率因子、两个高注入拐点电流和渡越时间保持模型卡值，未自动拟合迁移率、阈值和电流增益温漂。

## MOS 从弱反型到强反型

[栅压扫描](../examples/semiconductors/mos-weak.cir)使用 `NFACTOR=1.5`。27 °C 时，深弱反型饱和区内栅压每增约 89.33 mV，漏极电流约增至十倍。跨导与电流的比值趋近 `1/(nU)`。这里 `U=kT/q`，`n=NFACTOR`。

采用[连续反型电流的正反向分解思路](https://analog-electronics.tudelft.nl/webbook/SED/_build/html/ModelingActiveDevices/ActiveDevices_MOS_transistors.html)。用 `s` 表示 NMOS 的 +1 或 PMOS 的 −1，衬底接物理源极。物理源端和漏端同时参与计算，近零漏源电压处用指数差、对数差求电流，减少直接相减的舍入损失。

```text
u = s (Vgs − VTO)        v = s Vds          β = KP W/L
a = u/n                   b = a − v
F(x) = 2U ln(1 + exp(x/(2U)))
Id = s n β/2 [F(a)² − F(b)²] (1 + λ |v|)
```

显式给定 `NFACTOR` 会改变整个栅压范围的曲线。正向强反型饱和区略去沟道长度调制后，电流幅值趋近 `βu²/(2n)`。迁移原有模型时应联合校准 `KP`、`VTO` 和 `NFACTOR`。若给出 `TOX` 和实例 `W/L` 几何参数，两个端点用 `n F(x) F′(x)` 近似归一化反型电荷，再按[沟道电荷分配](charge.md)求各端口电荷和导数。交流与瞬态共用这些电荷，三端位移电流之和为零。

以上是长沟道准静态近似，未实现完整 EKV 或 BSIM，未拟合短沟道效应与栅漏电。两端均处弱反型时，[噪声分析](noise.md)给出 `mos_weak_inversion_noise_approximation`，此时仍采用强反型饱和区的沟道热噪声近似。

## MOS 体二极管反向恢复

[换向示例](../examples/semiconductors/mos-recovery.cir)的栅源短接，`VTO=2` 保证本例正反向沟道均截止。100 Ω 驱动电阻上游在 20 至 24 ns 由 −1 V 翻转到 +1 V。只改 `TT` 就能观察储荷对换向的影响。

| 参数 | 工作点漏极电流 | 24 ns 漏压 | 24 ns 漏极电流 |
|---|---:|---:|---:|
| `TT=0`，保留 `CBD=5p` | −3.403 mA | 0.7973 V | +2.027 mA |
| `TT=8n`，保留 `CBD=5p` | −3.403 mA | 0.1307 V | +8.693 mA |

体二极管使用[物理漏结的面积与极性](charge.md#mos-体二极管)。在结耗尽电荷之外加入 `Qdiff = TT If`，其中 `If` 为正偏方向的理想结电流。对应的增量电容为 `TT dIf/dVf`。`TT` 是储荷参数，不能直接等同于数据手册的 `trr`。本模型未计高注入寿命变化、雪崩、体电阻与自热。比较换向尖峰时请检查步长收敛。Gear 验证在 20 至 25 ns 窗口把内部最大步长细化到 2 ps，并取相对容差 `1e-5`，避免用 200 ps 输出网格估算边沿精度。

## BJT 高注入与基区储荷

[正向例子](../examples/semiconductors/bjt-injection.cir)中 `BF=120 IKF=10m`。工作点集电极电流 11.783 mA，基极电流 0.21389 mA，实际增益约 55.09。[反向例子](../examples/semiconductors/bjt-reverse.cir)交换外接激励方向，`IKR=5m`，集电极电流 −2.905 mA。

以下采用 NPN 极性，PNP 同时翻转结电压与端口电流。令 `f` 和 `r` 为 BE、BC 理想结电流。禁用的高注入项在求和时直接省略。

```text
qb = 1/2 + sqrt(1/4 + f/IKF + r/IKR)
Ic = (f − r)/qb − r/BR       Ib = f/BF + r/BR
Qbe,diff = TF f/qb           Qbc,diff = TR r
```

基区储荷对两端偏压都有依赖，交流导数和瞬态迭代均保留交叉项。两结原有耗尽电荷另计。若参数与偏置使根号内非正，求解会报错。这里采用简化的 Gummel–Poon 高注入项，参数和基区电荷可对照 [ngspice 手册](https://ngspice.sourceforge.io/docs/ngspice-46-manual.pdf#page=143)及其 [BJT 实现](https://github.com/ngspice/ngspice/blob/master/src/spicelib/devices/bjt/bjtload.c#L562-L706)。以上两例关闭了 [Early 效应](bjt-early.md)。模型未计偏压相关渡越时间、准饱和及自热。

## 对照与适用边界

```sh
cargo test --release --locked --test semiconductor_p2
python3 -B tools/check_semiconductor.py --matrix auto --ngspice ngspice
python3 -B tools/check_semiconductor.py --matrix sparse --ngspice ngspice
```

[解析测试](../tests/semiconductor_p2.rs)检查两种极性、温度、沟道换向、交流导数、电荷守恒、体二极管面积与两种瞬态积分器。[外部对照脚本](../tools/check_semiconductor.py)仅运行哈希匹配的固定示例，输出参考网表哈希、各信号误差与通过状态。下表单列本页四例，新增的两例见 [Early 效应对照](bjt-early.md)。ngspice 47 的瞬态参考最大步长为 2 ps。自动选择的稠密后端和显式稀疏后端各在本页四例中完成 26 项、7,826 个采样值的比较。

| 算例 | ngspice 参考 | 最大电压绝对差 | 最大电流绝对差 |
|---|---|---:|---:|
| 正向 BJT | 同一 NPN 卡，四种分析 | 2.534 µV 以内 | 115.15 nA 以内 |
| 反向 BJT | 同一 NPN 卡，四种分析 | 0.153 µV 以内 | 11.99 nA 以内 |
| MOS 换向 | 沟道截止时的等效离散二极管，四种分析 | 2.310 µV 以内 | 23.10 nA 以内 |
| MOS 弱反型 | 行为源独立计算上式，仅工作点和直流扫描 | 未比较 | 7.12 × 10⁻¹⁹ A 以内 |

前三行门限为 5 µV 和 200 nA，最后一行门限为 10⁻¹⁶ A。行为源验证公式的数值实现，弱反型电荷只做解析与守恒检查。以上结果未覆盖特定工艺、实测器件或厂商模型的参数准确度。
