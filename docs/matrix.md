# 从网表规模选择求解器

CircuitCraft 0.5.0 默认根据子电路展开后的未知量数选择后端。先运行 `check` 即可知道实际规模和所选后端。工作点、直流扫描、交流扫频、瞬态和参数研究都支持这两套求解器。两者都在本地 CPU 上运行，无需外部求解库。

## 试跑 256 级 RC 梯形网络

[网表](../examples/sparse/rc-ladder.cir)每一级串联 10 Ω 电阻并接一个 1 nF 对地电容。两个半段级联成下一层，级间没有缓冲器。可从 CircuitCraft 仓库根目录运行以下命令。

```sh
cargo build --release --locked
target/release/circuitcraft check examples/sparse/rc-ladder.cir
target/release/circuitcraft solve examples/sparse/rc-ladder.cir > target/ladder.json
python3 - <<'PY'
import json
with open("target/ladder.json") as stream:
    report = json.load(stream)
op, dc, ac = report["analyses"]
print(report["matrix"])
print("DC", op["voltages_v"]["out"][0], "V")
for hz, xy in zip(ac["frequency_hz"], ac["voltages_v"]["out"]):
    print(f"{hz:10.1f} Hz  {abs(complex(*xy)):.7g} V")
PY
```

预检得到 513 个元件、258 个节点、23 个输出点。矩阵包含 258 个节点电压（含地）、256 个电容电流和一个电源电流，所以 `matrix` 为 `{"unknowns":515,"backend":"sparse"}`。地电压固定为零，在输出波形中省略。

运放内部状态和半导体电荷支路也会占用未知量。[MOS 阵列测试](../tests/mos_channel.rs)将 2,729 只晶体管并联在两个独立源上。三个节点电压、两个电源电流和每只管子三条电荷支路共计 8,192 个未知量。测试同时核对直流漏极电流和 1 MHz 下的复数栅极、漏极电流。

该网络直流末端电压跟随输入。交流激励为 1 V，100 Hz 时末端约为 0.965374 − 0.200870j V，1 kHz 时约为 0.074464 − 0.496670j V。[回归测试](../tests/sparse.rs)从末端向前逐级累加电容电流和电阻压降，归一化后核对全部 17 个频点的末端电压和电源电流。

## 固定后端复核

| `--matrix` 取值 | 行为 |
| --- | --- |
| `auto`（默认） | 最多 256 个未知量用稠密消元，257 至 8,192 个用稀疏 LU |
| `dense` | 固定使用稠密消元，超过 256 个未知量时报错 |
| `sparse` | 固定使用稀疏 LU，适合小网表交叉验证和大网表试算 |

`check`、`solve`、`check-study`、`study` 在子命令和输入路径之间接受该选项。路径写 `-` 从标准输入读取。报告的 `matrix.backend` 只会是 `dense` 或 `sparse`。选择后端不会改变输入摘要和采样轴。各后端消元顺序不同，末位数值可能有差异。

```sh
target/release/circuitcraft solve --matrix dense examples/rlc.cir > target/dense.json
target/release/circuitcraft solve --matrix sparse examples/rlc.cir > target/sparse.json
target/release/circuitcraft check-study --matrix sparse examples/divider-study.json
target/release/circuitcraft study --matrix sparse examples/divider-study.json > target/study.json
```

Rust 的 `check`、`solve`、`study::check` 与 `study::solve` 使用自动选择。对应的 `check_with_backend` 和 `solve_with_backend` 在输入后接受 `Backend::Auto`、`Backend::Dense` 或 `Backend::Sparse`。参数研究中的标称电路和各组使用相同后端，每组单独求解。

## 如何判断失败原因

预检检查语法、层级、未知量和采样预算。以下诊断还取决于实际求解。

- **浮空网络**。按分析类型检查回流路径。电流源和受控源的检测端不能为浮空节点提供电压参考。纯线性交流分析允许电容构成回路。瞬态初值和需要偏置的交流分析须有直流解。
- **奇异或病态**。检查错误中列出的节点或支路、并联理想电压源、直流下的电感回路与元件数量级。通过回路检查仍可能线性相关。求解失败时返回错误，整次请求不会输出部分波形。
- **稀疏分解超限**。消元会在原本为零的位置产生非零系数，称为填充。每次分解把原始非零系数与后续新增填充合计限制在 524,288 项，已消掉的条目仍计数。消元更新预算为 32,000,000 次。拓扑连接紧密的电路可能提前触发限制。减少输出频点可降低总耗时和报告大小，单次分解超限则需检查连接关系或缩小电路范围。
- **采样超限**。所有分析合计至多 100,000 点，按展开后节点数（含地）与元件数之和乘总点数计，至多 2,000,000 个采样值。参数研究还受[整批限制](study.md)约束。

## 数值检查

稀疏矩阵保留原方程编号。每轮优先消去剩余非零元较少的列，在该列按行缩放后的幅值选主元。求解器仅在同一次请求的同一组电路中保留最近一次分解。线性直流扫描可以只改变右端项，复用分解。系数发生任何变化都会重新分解，包括频率、非线性导数或积分步长变化引起的系数差异。

[Gear](gear.md) 的实数稀疏路径保留同一请求内的填充位置和消元次序。每轮核对贡献项位置，按新的数值重新缩放、分解、回代。位置变化、无效主元或残差超限时退回常规稀疏选主元。不会沿用旧导数或修改电路绕过失败。

每次回代后，用行缩放过的原始方程逐行验算。每行残差的模须不大于 `1e-12 + 1e-10 × (|bᵢ| + Σⱼ |Aᵢⱼ xⱼ|)`。该检查衡量代回方程后的误差。强病态电路仍需通过独立计算、模型或实测核对关键探针。实际用时、峰值内存与 ngspice 对照见[规模与精度基准](sparse-benchmark.md)。

## 高连接度网络复测

复数 LU 组装时保留有序系数表。分解时改用按列排序的双端队列保存活动行，在复用的缓冲区中归并主元行和目标行。遇到公共电源轨这类长行和短主元行时，先二分定位可原地更新的项，发生填充或精确相消时再归并其余项。转置索引中的列计数在每个主元消去前后成批更新。行列选择、浮点运算次序、填充和更新次数上限、原方程残差复核保持不变。

[交错测试工具](../tools/compare_sparse_speed.py)适合同版本、同报告格式的两次构建。将对照可执行文件保存到独立位置，以 `baseline` 指定其路径。每个电路各预热一次，再交换先后次序，记录独立 CLI 进程从启动至写完报告的时间。每次运行都比对报告全文的 SHA-256。另用常规基准核对 KCL、解析值、ngspice 结果和峰值内存。

```sh
cargo build --release --locked
python3 -B tools/compare_sparse_speed.py --baseline "$baseline" --repeat 15
python3 -B tools/benchmark_sparse.py --repeat 3 --ngspice "$ngspice"
```

本地 macOS arm64 构建 `364332bb5cf9` 与 `3ac73287ab3e` 的稀疏 CLI 实跑中位数如下。不同机器和负载下应重新测量。

| 电路 | 优化前 ms | 优化后 ms |
| --- | ---: | ---: |
| 90 × 90 电源网格 | 199.339 | 144.389 |
| 32 × 32 电源网格 | 23.731 | 21.893 |
| 8,192 未知量分压链 | 41.954 | 25.252 |
| 510 级交流 RC | 24.569 | 15.380 |
| 电流源供电、8,189 支路共轨 | 45.740 | 44.038 |

五个电路的报告分别逐字节相同。90 × 90 网格的最大 KCL 误差约 1.92 × 10⁻¹³ A，中心点与 ngspice 47 最大差约 2.29 × 10⁻¹³ V。该网格独立基准中的峰值 RSS 从 43.016 MiB 增至 46.344 MiB。另做 9 轮相同交错测试时，该网格中位耗时由 200.617 ms 降到 142.291 ms，小网络的耗时差异接近零。短任务受进程启动和系统负载影响较大。
