# P9 内测验收

目标是从解压后的桌面包复现数值检查，并将程序回归、设计指标、数值覆盖和硬件实测分别记录。当前命令只读取可信的本地包和本地参考程序，不下载文件，不发布版本。

## 从实际程序复验

先按[构建说明](desktop-delivery.md)生成 ZIP，核对 SHA-256，解压后保留完整目录。用 Python 3.10 或更新版本在包对应的原生系统上运行。输出目录必须为包外的新路径，失败后也会保留已生成的证据。

```sh
package="$PWD/target/unpacked/CircuitCraft-0.6.0-preview.9-macos-arm64"
python3 -B tools/qualify_preview.py --root "$package" --out target/native
python3 -B tools/qualify_preview.py --root "$package" --out target/reference --ngspice /path/to/ngspice
```

```powershell
$package = (Resolve-Path '.\target\unpacked\CircuitCraft-0.6.0-preview.9-windows-x86_64').Path
python -B tools/qualify_preview.py --root $package --out target/native
```

[工作流](../.github/workflows/desktop-preview.yml)在 macOS 和 Windows 上分别构建、解压、演练安装回退并运行第一组检查。Windows 原生检查需要 WebView2，交叉构建包的 `native_checks=false` 只反映构建时的状态。后续原生测试另外写报告，不能修改包内清单。

## 报告的含义

- `summary.json` 包含包版本、平台、清单摘要、实际执行的求解器摘要、各项结果和单项报告的 SHA-256。入口、结束各检查一次完整清单，Windows 运行隐藏窗口自测。清单用于检查一致性，分发来源仍需独立确认。
- `status=pass` 表示本次请求的回归全部符合预期。不提供 ngspice 时，`external_reference=not_run`。指定该参数后必须完成全部独立对照，任何一项失败都会使总命令失败并标出阶段。内置参考和合成校准一律 `hardware_verified=false`。
- [随包检查](preview-checks.md)复算 16 个示例，保留降压启动超限和两份容差研究中的失败工况。六个可直接核验的网表中，复位、比较器和采样保持应完整通过，其余三个保留覆盖缺口。不同结果需要重新检查模型和判据。
- 高共模、微小差分信号反例必须报告 KCL 超差，数值核验返回 2。[校准](calibration.md)的三份 JSON 和一份 CSV 转换结果应恢复已知参数，修改留出集后必须报告退化且拟合值不变。
- 稠密、稀疏各复算 13 个高级示例。信号链检查长记录窄脉冲、ADC、双音互调、温漂、相关容差和 288 次串并行瞬态的一致性。

## 工作台和网表回归

使用 Node.js 20 或更新版本在源码根目录执行。先设置上文的 `package`。Windows 可将 `$env:CIRCUITCRAFT_TEST_PREVIEW` 设为解压目录，再分别执行两条 Node.js 命令。

```sh
node --test tests/desktop/plots.cjs
CIRCUITCRAFT_TEST_PREVIEW="$package" node tests/desktop/netlists.cjs > target/desktop-netlists.json
```

[网表检查](../tests/desktop/netlists.cjs)使用解压包里的求解器和源码中的工作台解析逻辑，逐一绑定输入、结果摘要、矩阵、坐标和计数。[基线](../tests/desktop/netlists.json)逐个记录最少已检次数、最多跳过次数和允许的缺项原因。出现新网表、遗漏网表、误差超限、覆盖率下降或新的缺项原因会返回非零退出码。复核后才能修改基线。耗时较长的闭环样例单独运行。

本次 macOS 对照的 40 个短样例中，14 个完整通过，26 个存在未核验项。19 个缺乏独立的非线性器件方程检查，其余缺项涉及内部支路、交流偏置和矩阵规模等，单个网表可能同时有多项原因。工作台能正确读取部分核验报告，工程师仍应核对所需器件和工作区间。

## 参考程序与额外工程检查

macOS 本机的 preview.9 解压包与 ngspice 47 完成下列独立对照。统计按单个后端列出，双音使用自动选择的后端。改变样例集合后需复核样本与阈值。

| 对照 | 本次覆盖 |
| --- | --- |
| 模拟电路 | 14 个网表，49 项电压和电流，11,538 个样本 |
| 半导体 | 6 个网表，42 项，12,722 个样本 |
| 噪声 | 8 个电路，748 个频点，26 个噪声贡献 |
| 双音 | 2 个基波和 6 个互调分量 |
| 合成参数校准 | 12 kΩ、2 mH、1.2 µF，两个后端最大相对误差 2.64 × 10⁻⁷ 以内 |

复核时按网表、分析类型、探针和单位逐项核对。两个后端的噪声源分别检查，双音频点必须完整。重复的检查不能抵消缺失的探针。

下列项目需要更长运行时间、私有输入或其他软件，分别保存结果，不计入上述解压包通过数。

1. [闭环负载阶跃](power.md#闭环负载阶跃)分别报告输出指标与 800 µs 全程加密结果。本次工作指标通过，4,044,499 次检查未见超差，2,954 个电容积分区间精度不足，总结果为 HOLD。
2. [规模测试](matrix.md)覆盖 32,768 个未知量和越界拒绝。[混合仿真](mixed.md)和[宿主压力测试](stress.md)另行记录数字时序、取消、超时和资源回收。
3. [电源模板](power-catalog.md)对 116 份模板做 348 次计算，其中 113 份为工程模型，3 份仅有外围接口。该批没有执行原厂模型。
4. [ESP32-P4-C6-UNO](board-regression.md)使用本地冻结输入。自动和稀疏两套电路结果分别复核。整板验收单独保留天线证据、热目标和缺少实测的限制。

软件已实现的检查可以逐项复现。仍需实际板卡测量才能判断器件及整机误差，跨平台发布还需 Windows 原生运行和分发签名核验。项目没有定义将这些证据折算为产品完成度百分比的规则。
