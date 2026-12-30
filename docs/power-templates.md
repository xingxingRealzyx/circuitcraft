# 电源模板的无源支路与模型缺口

[批量检查脚本](../tools/check_power_templates.py)从已审核应用索引中筛选电源模板，逐份求解隔离的接地电容组，并复用[无源件检查](library-coverage.md)中已验证的反馈分压比。报告分别统计可复现的无源试验、主芯片模型状态和全部 BOM 的缺口。**本脚本不驱动主芯片，`full_circuit_verified` 始终为 0。**

要验证完整电源电路，请用[原厂模型批量对照](power-vendors.md)。完整对照会重跑本页的支路检查，另行统计通过的完整应用。

## 离线运行

使用 Python 3.9 或更高版本、本地构建的 CircuitCraft 和与库匹配的 `craft-library`。使用有权访问的只读快照，运行过程中保持快照不变。构建方法与 [SDK 联测](library-coverage.md)相同。

```sh
work=$(mktemp -d)
python3 -B tools/check_power_templates.py \
  --library ../pcbcraft-library \
  --sdk ../pcbcraft-library/sdk/target/release/craft-library \
  --bin target/release/circuitcraft \
  --out "$work/power-templates.json"

python3 -B -m unittest discover -s tests -p 'test_power_templates.py'
```

标准输出仅含统计。完整 JSON 含库内料号、位号、模型状态和模板标识，请保存在两个仓库外。输出目录须已存在。脚本拒绝符号链接目标，通过临时文件替换目标并设置权限为 `0600`。任何摘要变化、SDK 失败、元件极性无法确认、求解错误或数值超差都会终止检查。请核对退出码，避免沿用旧报告。若没有可验证的电源支路，脚本会保存跳过记录并返回非零状态。模型缺口本身不影响无源试验的退出码。

在 Python 中把 `tools` 加入模块搜索路径，再调用 `check_power_templates.audit(root, sdk, tool)`。三个参数依次为库根目录、SDK 和求解器路径。函数直接返回 JSON 可序列化的字典，不写报告。

## 输入与筛选

- 复用 `check_library_passives.audit` 核对库和模型指纹、目录摘要、审核状态、模板修订、全部位号与候选料，以及 RLC 的 SDK 网表与标称值。SPICE 正文的就绪状态按分发清单和 SDK 回执确认，报告不包含正文。结束时复核目录、应用索引、库指纹与 SPICE 文件状态。
- 从 `release/applications.json` 读取主料 `part_id`，关联 `release/catalog.json` 的 `summary.category`。仅当类别前两段为 `集成电路/电源管理` 时纳入，按第三级汇总，忽略后续封装层级。缺少第三级时归入 `uncategorized`。其他模板单列为 `excluded`。不解析标题、说明文档或料号前缀。
- 按模板接线收集直接连接 `GND` 与同一非空网络的两端电容，网络名区分大小写。标记该网络是否在模板的 `ports` 中，保留内部节点和每个电容的位号、料号、引脚方向与法拉值。SDK 的 `inspect` 回执须与快照和标称值相符。有极性电容要求正极连接被测网络。
- 若某位号的待选料中含有电容，则该网络整组列入 `banks_pending_selection`。其他独立组仍可验证。不会自动选择料号、跨跳线合并电容组或纳入跨网络的补偿电容。无待选料的模板还复用 `VOUT → FB → GND` 串联分压支路的空载直流检查，只有该试验允许在链内合并零欧连接。

## 独立交流试验

每份有合格电容组的模板生成一份稀疏求解网表，组间只共享参考地。节点与元件使用生成的编号，不把模板字符串拼入网表。以下合成例子中两只无极性电容的 1 脚方向相反。

```spice
Isolated grounded capacitors
I0 0 B0 AC 1
C0_0 B0 0 1u
C0_1 0 B0 3u
.ac dec 5 10 10meg
.end
```

每组独立注入 1 A 交流小信号，检查 10 Hz 至 10 MHz 共 31 个频点的复数结果。总电容为各支路标称值之和。每个频点的参考阻抗为 `1 / (j 2π f C总)`，按从网络流向地的方向，各支路电流为 `C支路 / C总` 安。上例的原始支路电流分别是 0.25 A 和 −0.75 A。复阻抗和各支路电流的相对误差上限均为 10⁻⁸，激励误差与节点电流残差上限为 10⁻⁸ A。激励只用于归一化复阻抗，不能据此推断允许纹波电流。

电容试验断开其余所有器件，忽略寄生参数、偏压降容、公差和温度。结果不能验证电源路径、芯片引脚功能、额定值、启动、负载瞬态或闭环稳定性。另可运行[输出电容的负载阶跃试验](output-network.md)。

## 读取报告

`circuitcraft.power-templates/1` 的 `pin`、`catalog_sha256` 和 `applications_sha256` 共同标识本次输入。有关模型正文的库级信息见 `spice_files`。以下字段只统计电源模板，另以 `total_templates` 和 `non_power_templates` 给出全库及排除数量。

| 字段 | 统计口径 |
| --- | --- |
| `power_templates`、`items` | 入选数量及逐模板结果，含修订、主料、MPN 和类别。 |
| `by_category`、`by_main_part` | 按类别统计支路和模型覆盖，按主料列出关联模板编号和缺口计数。同一主料允许有多个模板。 |
| `isolated_templates_verified` | 至少一组电容或一条分压链通过验证的模板数，每份只计一次。无两类试验的模板带 `skipped`。 |
| `isolated_banks_verified`、`port_banks`、`capacitor_placements` | 成功求解的电容组数、其中端口组数和全部组内电容位号数。 |
| `impedance_checks`、`ac_stimulus` | 电容组数乘以频点数，以及实际使用的电流、频率序列和误差限值。 |
| `items[].ac`、`items[].banks` | 求解器版本、网表摘要、矩阵信息和各组的数值结果。`impedance_ohm` 按频率顺序记录复阻抗的实部和虚部。 |
| `isolated_dividers_verified`、`divider_solve`、`items[].divider` | 电源分压链通过数、共用的库级分压求解回执和逐模板参考值与实测值。 |
| `main_model_status_counts`、`status_counts` | 前者只看主料，后者按无源件审计的优先级为整份模板归类。 |
| `gap_counts`、`gaps_by_part` | 前者按问题统计受影响的模板数，类别可重叠。后者按缺模型、缺外部正文、正文未验证三种状态汇总关联料号、出现次数和去重模板编号，含待选项。 |

`missing_models` 表示缺少可用标称值及已审核的 SPICE 描述，`missing_external_spice` 表示缺少另行提供的授权正文，`spice_not_validated` 表示正文已可读取但本脚本未验证其行为。已采用标称值的器件另有 SPICE 描述时列在 `nominal_spice_alternatives`。所有待选位号与零欧跳线分别见 `selection_required` 和 `jumper_refs`。

[公开测试](../tests/test_power_templates.py)使用合成目录和复数波形，覆盖多模板关联、重复位号计数、候选料、极性、错误相位、支路分流、版本漂移和报告目录限制。运行测试无需私有库。
