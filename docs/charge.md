# 半导体电荷与开关瞬态

0.4.0 支持在二极管、双极型晶体管和 MOS 模型中加入储存电荷。同一套电荷函数给出工作点附近的交流导数与大信号瞬态电流。直流工作点和直流扫描中的电荷支路电流为零。原网表不填新增参数时不启用这些支路。

## 从三组波形看区别

![二极管反向恢复、NPN 退出饱和、CMOS 反相器翻转](charge-response.png)

图中每对曲线使用相同的网表、激励和输出时间轴。实线为仓库样例，虚线只关闭表中所列参数。下表是圆点位置的仿真读数。示例采用合成参数，实物响应需另行测量。

| 样例 | 对照组改动 | 时刻 | 原样例 V(out) | 对照组 V(out) |
| --- | --- | ---: | ---: | ---: |
| [二极管反向恢复](../examples/diode-recovery.cir) | TT 从 8 ns 设为 0 | 24 ns | 0.501 V | −0.059 V |
| [NPN 退出饱和](../examples/bjt-switch.cir) | TR 从 5 ns 设为 0 | 120 ns | 0.390 V | 0.884 V |
| [CMOS 反相器翻转](../examples/cmos-charge.cir) | 两个管子都删除 TOX，保留交叠和结电容 | 1.8 ns | 1.901 V | 0.285 V |

二极管示例在 24 ns 已经反向驱动，阳极电压仍为正，端口电流约为 −3.19 mA。NPN 示例中基极驱动于 110 ns 降至 0，反向渡越时间会影响集电极恢复。CMOS 示例中，输出第一次向下越过 1.65 V 的时间由约 1.692 ns 推迟到 1.815 ns。交点用相邻 20 ps 采样点线性插值。

从仓库根目录运行以下命令。可将示例复制到新路径，按表中改动复算。对比时使用 `kind=tran` 对应的 `time_s`、`voltages_v.out` 和 `currents_a`。

```sh
cargo build --release --locked
for example in diode-recovery bjt-switch cmos-charge mos-junction
do
  target/release/circuitcraft check "examples/$example.cir"
  target/release/circuitcraft solve "examples/$example.cir" > "target/$example.json"
done
```

## 模型参数

参数采用 SI 单位。表内为本求解器支持的子集及默认值。所有模型中的 `FC` 默认为 0.5。分级系数与 FC 取值均为 0 ≤ x < 1，结势必须为正，电容和渡越时间不能为负。

| 器件或支路 | 零偏置电容 F | 结势 V | 分级系数 | 渡越时间 s |
| --- | --- | --- | --- | --- |
| 二极管阳极到阴极 | CJO = 0 | VJ = 1 | M = 0.5 | TT = 0 |
| BJT 基极到发射极 | CJE = 0 | VJE = 0.75 | MJE = 0.33 | TF = 0 |
| BJT 基极到集电极 | CJC = 0 | VJC = 0.75 | MJC = 0.33 | TR = 0 |
| MOS 衬底与漏极之间 | CBD = 0 | PB = 0.8 | MJ = 0.5 | TT = 0 |

MOS 的 `CBD` 直接设定电容，显式零值也优先。省略时使用模型 `CJ`（F/m²）乘实例 `AD`（m²），两者默认 0。例子中 `CJ=1m AD=4p` 对应 4 fF，前者写在模型卡，后者写在实例行。衬底须与物理源极同网。源极和衬底间没有独立电压差，漏结电容始终连在物理漏极上。体二极管的导通和漏结电容可独立启用。

结电压 v 统一按正偏为正。低于 FC × Vj 时，耗尽电容为 C₀ × (1 − v/Vj)⁻ᵐ，电荷取该函数从 0 到 v 的积分。高于分界点时，用分界点处电容的切线继续积分。电荷、电容和电容的一阶导数连续。扩散电荷取渡越时间乘指数输运电流，BJT 两个结分别使用正向和反向输运电流，不再除以 BF 或 BR。器件翻转时正确映射端口极性。渡越时间是模型参数，开关延迟还取决于驱动和外部电路。

参数名称可对照 ngspice 的[二极管](https://nmg.gitlab.io/ngspice-manual/diodes/diodemodel_d/junctioncapacitanceparameters.html)、[BJT](https://nmg.gitlab.io/ngspice-manual/bjts/bjtmodels_npn_pnp/gummel-poonbjtparameters_incl_modelextensions.html)和 [MOS](https://nmg.gitlab.io/ngspice-manual/mosfets/mosfetmodels_nmos_pmos/ngspicelevel1,2,3and6parameters.html)手册。开发版支持[可选的 BJT 高注入与基区储荷](semiconductor-p2.md)，未覆盖偏压相关渡越时间等其他效应。

## MOS 体二极管

开发版源码在 LEVEL=1 的 NMOS 和 PMOS 中支持体二极管。可运行 `target/release/circuitcraft solve examples/mos-body-n.cir` 查看正向钳位，以及驱动翻转后结电容充放电时的漏极电流。

| 项目 | 设定 |
|---|---|
| 沿用旧网表 | 模型卡省略 `IS` 和 `JS` 时关闭体二极管导通，保留原有沟道电流和电荷模型 |
| 集中参数 | 模型卡 `IS` 为饱和电流，单位 A。`IS=0` 关闭该项 |
| 面积参数 | 模型卡 `JS` 为电流密度，单位 A/m²。实例 `AD`、`AS` 为漏极、源极面积，单位 m²，默认 0。三个参数都为正时，漏结饱和电流取 `JS × AD`，优先于 `IS` |
| 面积参数不完整 | 已写 `JS` 且三项中有零值时退回 `IS`，省略 `IS` 则取 10⁻¹⁴ A。四个参数均须非负 |

面积选择与 [ngspice MOS1](https://github.com/ngspice/ngspice/blob/master/src/spicelib/devices/mos1/mos1load.c) 一致。衬底须接物理源极，所以源结两端等电位，`AS` 只参与面积模型选择。沟道反向时，体二极管仍接在原来的物理端口上。

取 σ 为 NMOS 的 +1 或 PMOS 的 −1，正偏电压为 `vf = σ(Vs − Vd)`。设饱和电流为 Is，温度默认为 27 °C，热电压为 VT。以下取默认的 `N=1`，指定其他值时将式中的 VT 换成 N·VT。流入漏极的体二极管电流为 `−σ Is [exp(vf/VT) − 1]`，小信号电导为 `Is exp(vf/VT)/VT`。报告中的漏极电流还包含沟道和对应的位移电流。迭代限幅只作用于求解过程，最终方程没有额外的并联漏电电导。反偏时保留完整指数式，与参考求解器的微小漏电近似可能有差异。

[NMOS](../examples/mos-body-n.cir) 使用 `IS=2p CBD=20p`。[PMOS](../examples/mos-body-p.cir) 使用 `JS=5m CJ=0.05` 和 `AD=400p AS=300p`，对应同样的 2 pA 和 20 pF。两例栅源短接，通过 100 Ω 将漏极分别拉向低于和高于源极 1 V 的电位。工作点 Vds 分别为 −0.556598 V、+0.556598 V，漏极电流分别为 −4.43402 mA、+4.43402 mA。

[解析测试](../tests/mos_body.rs)覆盖正反偏、反向沟道与体二极管同时导通、交流导纳、瞬态位移电流、启动收敛和噪声传递。[ngspice 47 对照](../tests/ngspice-47.json)以独立的零伏串联电源测漏极电流，两例共 2,496 个电压和电流采样值，最大绝对差分别为 0.313 µV 以内和 3.128 nA 以内。开发版用 `TT` 启用[体二极管的扩散储荷与反向恢复](semiconductor-p2.md)，未计击穿、串联电阻和自热。示例不用于评估功率器件的续流额定值或开关损耗。

## MOS 沟道和交叠电容

在 LEVEL=1 模型卡上显式给出正值 `TOX`（氧化层厚度，m）启用沟道反型电荷，实例行必须同时给出正值 `W` 和 `L`。面积电容 C = 3.9 ε₀ WL / TOX，静态跨导系数仍由 KP 和 W/L 决定。固定交叠电容由 CGSO、CGDO、CGBO 给出，可与沟道和结电容同时使用。外接寄生元件前先确认是否重复建模。

反型电荷采用 [Ward–Dutton 的电荷分配方法](https://docenti.ing.unipi.it/~a008309/mat_stud/PSM/Archive/2020/Optional_Material/articles/Dutton_Ward_JSSC_1978_charge_oriented_cap_model.pdf)。以 NMOS 极性表示，a 和 b 分别为物理源、漏两端的非负栅过驱动电压。归一化沟道坐标 x 从源极 0 指向漏极 1。沿沟道取 u(x) = √((1 − x)a² + xb²)，栅电荷为 C ∫u dx，漏电荷为 −C ∫xu dx，源电荷取两者和的相反数。PMOS 同时反向电压和电荷。计算使用闭式积分及解析偏导。

均匀沟道的两端各承担一半反型电荷。正向饱和时，栅电荷对 Vgs 的导数为 2C/3，漏电荷对 Vgs 的导数为 −4C/15。栅电荷对 Vds 的导数此时为零，因此不能用单个对称栅漏电容取代。两端均截止时取零电荷，恰在截止点的小信号导数取截止侧。本节默认模型适用于准静态长沟道强反型。开发版可用 `NFACTOR` 开启[连续反型模型](semiconductor-p2.md)。两者均未计栅下耗尽电荷、短沟道效应及沟道长度调制对电荷的影响。

## 步长与收敛

交流分析在工作点计算电荷对各端电压的偏导。瞬态直接将电荷变化代入 TR-BDF2，保留前一时刻的位移电流，并用偏导构造牛顿迭代。每条启用的内部电荷支路计入[矩阵规模](matrix.md)。自 0.5.0 起，超过 256 个未知量自动转入稀疏求解，最多 8,192 个。报告中的 D、Q、M 电流分别流入阳极、集电极、物理漏极，已包含相应位移电流。

整步与两次半步都要比较控制电压。理想电压源能强制两次端电压完全相同，因此平滑区还比较非线性位移电流，采用 1e-10 A 绝对容差、1e-5 相对容差和电荷差分舍入修正。初始理想跳变和穿越 MOS 截止边界时保留状态量检查。若报告点前的最后半步跨过截止边界且终点已离开阈值，求解器会细分重算。PWL 转折点记录进入该点时的响应。理想跳变的冲击电流不能用单个有限采样值表征。

[结电荷测试](../tests/dynamic_junctions.rs)覆盖反向恢复、恒流抽取、互补极性、理想电压斜坡与稀疏采样 LC 振荡。[沟道测试](../tests/mos_channel.rs)覆盖源漏互换、饱和区偏导、阈值穿越、电流守恒和 41 点共源级复电压与复电流。[沟道实现中的数值积分测试](../src/solver/channel.rs)独立核对闭式解。启用 TOX 后的沟道分配未计入 [ngspice 对照统计](../tests/ngspice-47.json)。这些测试只验证指定模型和工况。
