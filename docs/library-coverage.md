# 器件库与求解器的离线联测

[验证脚本](../tools/check_library_passives.py)读取已授权的 PCBCraft-Library 分件发布，区分已审核的 SPICE 描述和本机可用的模型正文，逐个核对标称 RLC，计算独立交流阻抗，并检查正式应用模板中的模型缺口。脚本只读库文件，不同步仓库，不导入外部模型。

## 运行

需要 Python 3.9 以上版本、已安装的库 SDK 命令行工具 `craft-library` 和本地 `circuitcraft`。下面假设两份源码仓库相邻，均已缓存构建依赖。若已有二进制，可直接填入对应路径并跳过构建。报告中包含私有料号、模型状态和所使用的模板编号，应存放在源代码目录外。

```sh
work=$(mktemp -d)
cargo build --locked --offline --release --target-dir "$work/build"
cargo build --locked --offline --release --target-dir "$work/build" \
  --manifest-path ../pcbcraft-library/sdk/Cargo.toml
python3 -B tools/check_library_passives.py \
  --library ../pcbcraft-library \
  --sdk "$work/build/release/craft-library" \
  --bin "$work/build/release/circuitcraft" \
  --out "$work/coverage.json"
```

指定 `--out` 时，终端只输出统计，成功后写出完整的 `circuitcraft.library-coverage/1` 报告。省略该选项会把完整 JSON 输出到标准输出。结果路径须位于已有目录，重新运行会替换该路径的旧报告。若计算失败，请检查退出码，不要沿用旧结果。

## SPICE 文件就绪状态

M25 等没有已审核 SPICE 模型的旧发布可继续使用原 SDK。存在已审核模型时，需使用支持 `spice` 的 SDK。脚本依据 `models/spice-files.json` 区分库内分发和本机另行提供的文件。若要验证原厂模型，请用器件库的装配工具在仓库外生成含授权原件的独立快照，运行时把 `--library` 指向该目录。不要将原件放入版本库或回传到报告中。

| 报告字段 | 含义 |
| --- | --- |
| `reviewed_spice_parts` | 已审核的 SPICE 描述数，包含本机缺少正文的条目。 |
| `spice_files.ready` | 正文通过文件摘要和 SDK 校验的条目数。 |
| `spice_files.missing_external` | 分发清单明确要求另行取得、本机尚无正文的条目数。 |
| `spice_files.items` | 按料号记录分发方式、来源等级、描述与正文摘要、状态及验证字节数。 |

脚本检查 `spice/<sha256>.cir`，要求非空、大小不超过 2 MiB 且摘要匹配，并调用 `craft-library spice ROOT ID` 核对库指纹、索引条目、模型内容、来源等级及字节数。只有明确列为外部提供的文件可以缺失，此时仍通过 `craft-library model ROOT ID spice` 核对描述，记录 `missing_external`，验证字节数留空。有已审核 SPICE 条目时必须分别列出内部与外部文件集合，二者互斥且完整。旧测试快照缺少任一集合时须重新装配。

缺失库内正文、任一来源的文件损坏或使用符号链接、清单不一致、SDK 校验失败均会终止本次检查。结束时再次核对清单和各项状态。来源等级说明数据依据，`ready` 只证明文件可用，实际电路的求解收敛与精度需单独验证。

## 检查范围

1. 使用 SDK 的 `check` 验证目录、单件和模型索引。独立核对目录文件摘要、库指纹、模型索引绑定、应用索引对应的库指纹，以及模板编号、修订、审核状态和每项 BOM 选件的料号与 MPN。结束时复核版本及应用索引摘要。使用可信本地快照，避免在执行期间更新库。
2. 对每个两端 RLC，由 SDK 的 `netlist` 产生元件行，与独立读取的符号类型、单位、SI 前缀和数值对照。对零欧跳线单独核对 SDK 标称结果，要求 SDK 明确拒绝生成零电阻。实际使用时须审查并合并相应节点。
3. 把所有正值 RLC 放进一份彼此隔离的交流测试网表，每个器件各由独立的 1 A 小信号电流源激励。以 10 Hz 至 10 MHz 共 31 个频点复核复阻抗，分别使用 `R`、`jωL`、`1/(jωC)` 作为独立参考。校验幅度和相位对应的复数值，允许相对误差为 10⁻⁸。
4. 在无待选料的模板中查找 `VOUT` 到 `FB` 再到 `GND` 的串联分压支路。仅处理两臂各至少一个正值电阻且中间节点没有其他电阻支路的路径，沿路径合并零欧跳线。隔离其他器件，以 1 V 理想电源驱动并在无负载工况下求直流工作点，与上下臂总阻值计算的分压比对照。该实验不覆盖真实反馈输入电流、补偿、电源闭环或输出负载。
5. 逐一核对模板、备选料与跳线。优先使用标称 RLC，额外的工程模型在 `nominal_spice_alternatives` 列出，本实验不将其代入标称测试。对于缺少标称模型的位号，分别列出无已审核描述的 `missing_models`、缺少外部正文的 `missing_external_spice` 和正文就绪但未经本工具求解的 `spice_not_validated`。若同一模板有多个问题，模板状态按以上顺序取首项，各列表保留全部问题。

本工具只求解无源试验，`applications.full_circuit_verified` 始终为零。使用有源模型验证完整电路时，仍需核对引脚映射、工况和验收参考，单独保留[原厂模型启动试验](vendor-startup.md)等求解结果。

`impedance` 与 `isolated_dividers` 各记录求解器版本、稀疏矩阵规模和测试网表摘要。模板中存在模型缺口会写入 `applications`，不会让已完成的无源试验失效。调用方应分别读取无源数值结果和应用覆盖状态。标称 RLC 验证只涵盖理想元件的数学模型，器件误差、额定值、寄生参数、直流偏压和温漂均须另行核实。

公开的[合成回归](../tests/test_library_passives.py)无需访问私有库。可运行 `python3 -B -m unittest discover -s tests -p test_library_passives.py` 检查文件缺失与损坏、SDK 返回值不一致、旧版兼容、单位、引脚、极性、载入版本、备选件、反馈链与复数误差的处理。

[输出电容子网](output-network.md)另做储能与电荷平衡验证。[闭环示例](power.md)允许以同一发布目录核对标称外围和激励，控制器为示例级模型。
