# 数值核验

用 `verify` 对同一网表交叉计算，区分求解成功、数值误差、覆盖不足和电路指标超限。适用于工作点、直流扫描、交流、瞬态和噪声。Rust 入口为 `circuitcraft::verify::verify(text, backend)`。命令行与 `solve` 使用同样的 2 MiB 网表上限，支持标准输入和 `--matrix auto|dense|sparse`。

```sh
cargo build --release --locked
target/release/circuitcraft solve examples/orion-reset.cir > target/reset.json
target/release/circuitcraft verify examples/orion-reset.cir > target/reset-audit.json
target/release/circuitcraft verify --matrix sparse examples/audio/preamp.cir
```

## 读报告

`--capabilities` 的 `commands.verify` 声明 `circuitcraft.verification/1`。`input_sha256` 摘要覆盖网表的原始 UTF-8 字节。`result_sha256` 对应相同后端的 `solve` 输出去掉行末换行的原始字节，重新排版 JSON 会改变摘要。`matrix` 是实际使用的矩阵。备选后端写入 `comparison_backend`。同一网表的其它版本和重采样结果不能复用这份报告。

| 退出码 | 状态 | 判读方式 |
|---|---|---|
| 0 | `pass` | 对报告中可用且要求核对的项目全部完成检查，在数值容差内 |
| 0 | `partial`、`not_checked` | 有缺口或全部无法检查。按 `reasons`、`diagnostics` 和 `skipped` 查看原因。要求完整覆盖时只接受 `pass` |
| 2 | `fail` | 至少一个数值违反容差。标准输出保留报告以定位问题 |
| 1 | 无报告 | 输入、预检或主要求解失败。在标准错误流查看 JSON 诊断 |

`analyses` 按输入顺序排列。每个检查分别统计真正比较的 `checked`、跳过的 `skipped`、超限的 `violations`。计数的单位取决于比较对象，例如节点样本、支路样本或积分区间。`worst` 选误差与允许值之比最大的点，`max_absolute_error` 另记绝对误差峰值。`index` 和 `sample` 从零开始，`at` 和 `axis_unit` 给出实际横坐标及单位。工作点没有横坐标。区间检查标在右端点。非有限数值无法形成有效比值时该字段为 `null`，必须同时检查状态。

## 证据与误差

每项判据为 `绝对误差 ≤ 绝对容差 + 相对容差 × 参考尺度`。容差是本工具的数值回归条件，不能代替设计指标和实测不确定度。

| 检查 | 绝对容差 | 相对容差 | 方法 |
|---|---|---|---|
| `kcl` | 10 pA | 1e-7 | 从公开的支路电流重新加总各非地节点，按电流模长之和归一化 |
| `constitutive_voltage/current` | 100 pV、1 pA | 1e-8 | 用元件参数、两端电压、受控量或电源波形复算。交流保留实部和虚部 |
| `backend_voltage/current` | 10 nV、100 pA | 1e-6 | 稠密与稀疏求解比较所有公开探针。坐标和名称必须一致，尺度取较大模长 |
| `refinement_voltage/current` | 1 µV、10 nA | 1e-4 | 固定原始时刻，在每个区间中点再设边界，将积分误差估计乘以 8 后重新控制步长 |
| `refined_charge/flux` | 1e-16 C、1e-15 Wb | 5e-4 | 加密轨迹的已接受子步用 Simpson 积分，比较 ∫i dt 与 CΔv、∫v dt 与 LΔi。按积分绝对变化归一化 |
| 噪声 | 见逐项字段 | 1e-6 或 1e-8 | 复核两套后端的增益和输入输出密度、输入等效值乘增益，以及各独立贡献的均方根合成 |

矩阵组装保留实部和虚部相加时丢失的小量。KCL 独立累计，以减少大电流抵消时各后端一起误判的风险。超过绝对容差却落在支路电流舍入量级内的残差记为覆盖不足。扫频及扫描拒绝不可分辨的重复坐标，瞬态拒绝无法分开的同源 PWL 断点。

## 哪些情况仍需复核

- 两种矩阵共享网表解释与器件模型。超过 256 个未知量不强行分配稠密矩阵，报告 `dense_limit`。备选求解或步长复验失败时保留主分析和原因。
- 部分器件有私有节点、多个端口或非线性内部状态。只有公开数据足够的行才能核对。晶体管、行为源或运放若缺独立方程验证会列出缺项，公开波形仍可与另一后端比较。
- 线性储能才使用上述积分。初值跳变首区间、积分精度不足、端电压舍入误差过大时记为跳过。正弦激励以实际输出轴检查，包含求解器插入的极值点。相邻点跨越至少半个周期标注 `possible_aliasing`。此项不能排除非线性产生的高次谐波、窄脉冲或所有漏峰。
- 零增益缺少输入等效噪声。单频没有带宽，空噪声源、未指定运放噪声、饱和或近似模型也会留下缺口。零输出不能直接证明器件无噪声。
- 模型是否匹配料号、芯片工作条件、布板寄生和器件温漂需要独立证据。`pass` 的含义限于上述数值判据。

## 重现

`cargo test --release --locked --test verify --test cancellation` 会检查相消、极端共模、相位、瞬态断点与噪声等边界。1 GV 共模叠加 1 mV 的例子故意超出可靠精度，检查器应返回 2。`cargo test --release --locked --lib verify::` 还会向波形注入已知误差。安装版的 [16 个示例](preview-checks.md) 和 [Rev A 无源网络](board-regression.md) 分别做解析复算与工程回归。

以下外部对照需要另外安装 ngspice。使用同一可信的可执行文件运行各组，记录工具版本和报告。

```sh
python3 -B tools/compare_ngspice.py --circuitcraft target/release/circuitcraft --ngspice "$NGSPICE" --matrix dense
python3 -B tools/compare_ngspice.py --circuitcraft target/release/circuitcraft --ngspice "$NGSPICE" --matrix sparse
python3 -B tools/compare_noise.py --circuitcraft target/release/circuitcraft --ngspice "$NGSPICE"
python3 -B tools/verify_signal_chain.py --bin target/release/circuitcraft --ngspice "$NGSPICE" --matrix auto
```

## 开关与行为源

直流和瞬态检查从已导出的节点电压和支路电流重建开关电阻及 E/G 输出。平滑开关按两个阈值间的三次权重插值对数电阻，开关控制极性允许反向。行为源按网表表达式访问实际探针，IF 只读取选中分支。标量运算和 TABLE 的语义与解析器共用，不使用求解器的牛顿迭代向量、支路槽位或导数。该检查能发现输出与方程不一致的问题，共用的解析错误还需独立参考或解析解复核。交流小信号缺少偏置，私有探针不可见时也会保留缺项。

主解和交叉后端各有 200 万次 TR-BDF2 试步。加密轨迹对每个输出区间二分，误差要求再加严八倍，共有 400 万次试步。失败重试计入额度，切换到另一段瞬态不会重置额度。参数研究和校准仍各自共享 400 万次试步。工作台的核验可以单独取消。
