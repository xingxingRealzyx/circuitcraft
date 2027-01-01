# CircuitCraft 独立工作台

## 首次运行

[内测版构建与验证](desktop-delivery.md)提供 Windows x64 构建步骤和两平台安装脚本。下文以 macOS 的操作为例。

在 macOS 上安装 Rust 1.88 或更新版本，以及带有 Swift、macOS SDK 的 Xcode 命令行工具。首次构建需要获取 Cargo 依赖。应用的最低部署目标为 macOS 13，构建脚本按本机架构生成应用并作本地签名。当前已在 Apple 芯片 Mac 上验证。工作台没有加入 0.6.0 的 CLI 预览包。

```sh
bash app/build.sh
open target/desktop/CircuitCraft.app
```

启动后会自动计算 [Orion RC 复位](../examples/orion-reset.cir)。打开自己的文件时先显示输入，按 ⌘↩ 运行。网表用 `solve`，JSON 请求按内容选择模式，也可手动调整。用 ⌘⇧S 另存输入。修改文本、求解模式或矩阵后，旧结果失效。「固定对比」保存的单条曲线会留在本次会话中。

本地 WebKit 页面使用非持久存储。输入通过标准输入交给包内求解器，计算时可取消。常规模式仅保存语言和主题偏好，支持中文、英文、浅色、深色及跟随系统。应用不启动网络服务。文件上限 6 MiB，`solve` 和 `verify` 网表上限 2 MiB，常规求解限时 300 秒，多次复算的数值核验限时 1500 秒，单个报告上限均为 96 MiB。求解器另有[矩阵与采样预算](matrix.md)。

## 求解器兼容性

工作台在每次计算前发起最长 5 秒的协议检查。结果区显示本地求解器版本和协议。若程序与网表摘要不一致，或结果版本、格式不匹配，工作台会拒绝展示该报告。请恢复整套应用再重试。资源限制与取消见[压力测试说明](stress.md)。

## 数值核验

用 `solve` 运行 `.cir` 网表后，点「数值核验」。工作台用当前矩阵设置重新运行本地 `verify`，核对网表、求解器版本、主结果摘要和分析采样轴。核验期间仍可查看波形。点「取消」只停止核验，关闭右栏恢复测量。编辑输入、切换矩阵或重算后需重新核验。

右栏顶部汇总本次运行的检查、跳过与超差次数。切换分析页查看该页的检查项，展开可见最坏点、误差和限值或跳过原因。样点编号从 1 开始。点「用游标 A 定位」跳到对应信号和样点。没有直接对应曲线时只定位采样点，整段统计量不提供逐点定位。

- **通过** 表示本次列出的数值检查均在容差内，器件模型精度仍需另行验证。
- **部分覆盖** 表示检查有缺项，如无法取得器件内部电流。**未核验** 表示该项没有可用的检查结果。
- **存在超差** 表示至少一次检查超过容差。**核验失败** 表示任务执行出错或报告与当前结果不匹配。

导出仍使用求解结果和当前曲线。需要完整核验 JSON 时，可用 `circuitcraft verify --matrix auto input.cir`，矩阵选项与工作台保持一致。

## 波形测量

1. 在右侧搜索信号名，列表每页 64 条。点名称激活，勾选框控制同屏曲线。最多同时显示 12 条同单位信号，选择不同单位会切换纵轴。对比、频谱分析和原理图定位作用于激活的信号。
2. 拖动 A、B 游标，或在右栏按标示的单位输入位置。滚轮缩放，Shift 拖动平移，聚焦波形后方向键逐点移动，Shift 加方向键每次移动十点。游标吸附到实际样点。Δ 取 B 减 A，扫描降序也保留符号。交流幅值和相位从同一组复数计算。纵轴在大偏置下若出现重复刻度，会标明偏置并用 Δ 表示差值。悬停读数可查看原始数值。
3. 视图最值和样本 RMS 使用当前可见范围的已保存样本，RMS 按样本数量等权计算。网格最值、翻转次数和周期比较则来自求解器在抽取前的统计。密集曲线按屏幕列保留首尾点和极值。完整逻辑信号显示阶梯，丢弃了中间时钟沿的记录只画实际保存的点。
4. 对时间轴上的电压或电流，框定至少 8 个等间隔样点，点「A–B 频谱分析」。两端均计入，窗口为 Hann。非均匀采样请另选范围或调整原始记录。返回波形时保留游标及视图。频谱默认隐藏直流，分贝以 1 V 或 1 A 峰值为基准，零幅值在对数模式留空。去直流只隐藏零频点，不改变原始样本或质量指标。
5. 「固定对比」最多保留三次结果中的各一条曲线。重算后选择相同信号，分析类型、单位和横轴样本必须一致。参数研究还校验扫描定义、种子和温度等信息，允许更改并行度或验收界限。没有对不同坐标强行插值。工况页用游标选定行，显示温度、器件参数、是否通过和余量。红色超限标记按当前运行的界限着色。
6. CSV 导出所选曲线和匹配的对比曲线，保留整条记录的原始横轴和当前显示单位，含工况参数或时钟编号。分贝显示、相位和隐藏直流会反映在 CSV 中。JSON 保存当前报告原文，适合复查原始复数及所有探针。区间频谱打开时导出的是频谱报告。

## 工作台覆盖范围

| 入口 | 适合验证的例子 |
| --- | --- |
| `solve` | [复位电路](../examples/orion-reset.cir)的工作点、交流和瞬态，直流扫描及[噪声谱](../examples/audio/preamp.cir) |
| `trace` | [长瞬态](../examples/analog/long-trace.json)保留窗口和抽取前极值 |
| `spectrum` | [ADC 质量](../examples/spectrum/adc-quality.json)与[双音互调](../examples/spectrum/two-tone.json) |
| `study` | [多温最坏工况](../examples/reliability/hot-switch.json)与[相关容差](../examples/reliability/matched-divider.json) |
| `mixed` | [迟滞控制](../examples/mixed/settling.json)末 20 ms 的电压、电流、逻辑和逐拍比较 |
| `periodic`、`stability` | [降压电源末周期](../examples/power/buck.json)和[环路裕度](../examples/stability/three-pole.json) |

迟滞示例按 8 拍周期比较 193 次。改为 7 拍后可以观察首次失配和偏差超限。判定只针对所选时窗、探针及采样相位。降压示例有意保留超限结果。TTL32、功能级数字仿真、外部模型批量验证等仍使用命令行。

## 与 PCBCraft 联动

需要带「在 CircuitCraft 打开」的 PCBCraft 开发版。两款应用可分开使用。可将支持联动的两个应用放在同一目录。开发时也可以在启动 PCBCraft 的终端中指定绝对路径。假定两个源码仓库相邻，从 CircuitCraft 根目录开始，PCBCraft 已安装前端依赖。

```sh
export CIRCUITCRAFT_APP_BIN="$PWD/target/desktop/CircuitCraft.app/Contents/MacOS/CircuitCraft"
export CIRCUITCRAFT_BIN="$PWD/target/desktop/CircuitCraft.app/Contents/Helpers/circuitcraft"
cd ../pcbcraft/crates/pcb-app
../../frontend/node_modules/.bin/tauri dev --features desktop
```

从 PCBCraft 原理图完成工作点、直流、交流或瞬态后打开只读快照。参数研究仅传标称波形，噪声谱仍在原工作台查看。选择电压或电流并点「定位原理图」，窗口关闭，PCBCraft 按原探针选中网络引脚或器件。直接关闭窗口不改变选区。修改原理图、切换工况或重新仿真后，旧窗口不能定位到新的结果。

通过 `--pcb-bridge` 和标准输入传递单个 `circuitcraft.probes/1` 快照，上限 24 MiB。包含文档标识、修订、指纹、显示偏好和探针数据，不传网表、模型或完整原理图。每个探针与横轴等长，交流点为实部和虚部对。最多回复一行原始探针名及类别。接收方再次核对当前文档和结果。联动不回写原理图或库文件。

## 复验

```sh
node --test tests/desktop/plots.cjs
python3 -B tests/desktop/run.py --out target/desktop-shots
codesign --verify --strict --deep target/desktop/CircuitCraft.app
```

图形测试要求登录 macOS 桌面，会构建带测试驱动的 `target/desktop-test/CircuitCraft.app`，独立偏好域和隐藏窗口只用于自动化。测试覆盖内置示例、波形操作、32,768 个未知量、周期通过与失配、切换语言主题、取消与重算、四类跨进程回复及无效快照。正常构建不会编入测试驱动。界面变更先修改[设计稿](design/README.md)并核对渲染，再改动实现并核对实际截图。
