# 输出电容子网的负载阶跃回归

`tools/check_library_output.py` 用已审核稳压器模板中的标称电容，测量失去上游供电后 200 ns 内的理想保持电压。**控制器、功率级、反馈、输入去耦和其他负载全部断开**。结果只衡量直接并联在 VOUT 与 GND 之间的电容储能。报告中的 `full_circuit_verified` 固定为 0。

该测试不含 ESR、ESL、直流偏压降容、公差、PCB 寄生或芯片控制行为。不能据此判断实际负载瞬态、闭环稳定性、纹波、器件耐压或量产可行性。

## 离线执行

准备同一版本自有库的本地发布目录和可信的 `craft-library` SDK，以及本地构建的 CircuitCraft。指定的报告目录需要提前创建。报告含私有器件与模板标识，请保存在两个仓库之外。脚本仅向标准输出打印汇总。

```sh
python3 -B tools/check_library_output.py \
  --library ../pcbcraft-library \
  --sdk /path/to/craft-library \
  --bin target/release/circuitcraft \
  --out /tmp/library-output.json

python3 -B -m unittest discover -s tests -p 'test_library_output.py'
```

脚本复用 [无源件审计](../tools/check_library_passives.py)，执行 SDK 版本锁定、目录摘要和模板绑定验证、标称 RLC 网表核查、阻抗及分压回归。随后用同一 SDK 的 `inspect` 读取符号、引脚映射和 SI 数值，运行结束再核对版本和摘要。版本漂移、身份不一致、求解失败、波形异常或超出误差范围都会使运行失败。没有合格子网时保留跳过报告并返回非零状态。单元测试只使用合成样例，无需私有库。

## 映射规则

模板需已审核、无选件、主芯片唯一、有 VIN、VOUT、GND 端口。三个输入 `vin`、`vout`、`iout` 的默认值需为正、有限且在声明范围内，单位分别为 V、V、A。主芯片类别和实际引脚必须与拓扑相符。仅把反馈脚接到 VOUT 不能证明该脚是功率输出。

| 主芯片类别 | 实际功率路径要求 |
| --- | --- |
| 降压 | VIN 接输入，SW 至 VOUT 之间一只电感，输入高于输出 |
| 升压 | VIN 至 SW 之间一只电感，芯片输出接 VOUT 或外置整流二极管阳极接 SW、阴极接 VOUT，输入低于输出。允许芯片无独立输入脚 |
| 升降压 | 芯片接 VIN 和 VOUT，SW1 至 SW2 之间一只电感。单独滤波的 VINA 支路不能代替 VIN |
| 线性稳压 | 芯片直接接 VIN 和 VOUT，无电感，输入高于输出 |

按实际两端网络筛选电容，极性器件要求正端接 VOUT。保留每只电容的引脚方向，逐支路建模。缺少输出电容、端点错误、拓扑无法确认或测试窗内预计完全放电时跳过该模板。报告的 `items[].skipped` 记录首个原因，`skips` 分类汇总。只有实际完成验证的模板计入 `isolated_banks_verified` 和 `families`，`capacitor_placements` 按安装位置统计。

## 波形与验算

用 `.ic` 将电容预充到模板默认输出电压 V₀。以 PWL 电流源从输出向地抽取电流，前 20 ns 空载，随后 20 ns 线性升至默认负载电流 I，之后恒流至 200 ns。CircuitCraft 原生稀疏求解器按 10 ns 间隔返回含首尾的 21 个采样点。

令 u = max(t − 20 ns, 0)，τ = 20 ns。上升段的解析电荷为 Q = Iu²/(2τ)，后续为 Q = I(u − τ/2)。末端累计放电量为 I × 170 ns。每个采样点均检查以下量。

- 负载电流波形和逐支路电流分配，按电容方向核查节点电流守恒。
- 梯形积分得到的实际负载电荷、解析电荷和 C总 × (V₀ − V实测)。
- 实测电压与解析保持电压 V₀ − Q/C总。

最大绝对误差分别以峰值负载电流、末端解析电荷、末端解析压降为基准，限值为对应基准的 10⁻⁷。每个通过项记录模板修订、器件标识、仿真网表摘要、求解器版本、末端电压、压降和最大误差。

## English summary

Run the offline command above against a pinned private library. Only reviewed, fixed regulator templates with verified power paths and direct VOUT-to-ground capacitors qualify. CircuitCraft simulates the isolated nominal capacitors under a ramped load and checks all 21 samples against closed-form charge, voltage and branch-current predictions. The controller and all other branches are disconnected. The result does not establish regulator transient performance or stability. Keep the detailed JSON outside both repositories.
