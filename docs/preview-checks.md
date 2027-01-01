# 离线检查桌面预览包

[检查脚本](../tools/check_preview.py)只需 Python 3.10 或更高版本的标准库。它会执行所选预览包中的程序，适用于来源可信的本地构建和已验证的发行包。传入解包后根目录的绝对路径。无需源码、Cargo 缓存、安装记录或分发清单。带有 `verify` 能力的版本会对 6 份网表执行附加求解。

## 运行

在 macOS 上，根目录下应有 `CircuitCraft.app`。从源码构建后可以直接检查桌面构建目录。

```sh
python3 -B tools/check_preview.py --root "$PWD/target/desktop"
```

在 Windows x64 上，根目录下应有 `CircuitCraft.exe`、`bin/circuitcraft.exe`、`probes.json` 和 `examples`。在原生系统中运行以下 PowerShell 命令，把 `$package` 设为实际解包目录。

```powershell
$package = (Resolve-Path '.\CircuitCraft').Path
python -B tools/check_preview.py --root $package --out '.\preview-checks.json'
```

成功时退出码为 0，默认将 `circuitcraft.preview-checks/1` JSON 写入标准输出。`--out` 接受新报告路径或已存在的目录，目录模式写入 `preview-checks.json`。已有文件不会被覆盖。错误写入标准错误流，出现首个失败时终止。建议将报告放在发行包外。

## 核对内容

1. macOS 检查应用标识、入口程序、界面资源和 `Info.plist` 版本。Windows 检查两个程序的 x64 PE 标头并调用桌面程序的 `--version`。两端均核对探针协议 `circuitcraft.probes/1` 及 24 MiB 传输上限。不会启动图形界面。
2. 使用包内求解器读取 `--version` 和 `--capabilities`，核对产品、版本、各命令协议、分析类型、矩阵模式与规模限制。通过一个小型分压链逐节点核对两种显式后端，再验证 257 个未知量自动进入稀疏后端。
3. 分别验证显式稠密后端越界、能力查询多余参数、无效矩阵模式、浮空网络和缺网表请求。每种情况都要求非零错误退出、标准输出为空、标准错误流包含对应 JSON 诊断。
4. 将 16 个示例的原始字节送入包内求解器，核对 SHA-256、实际报告协议和版本。`trace` 读取嵌入的 `check`，`study` 读取标称解中的版本及顶层输入摘要。支持预检的命令还验证矩阵、样点数量或工况数。额外检查数据轴、波形长度、数字时钟和非有限数值。
5. 重新计算关键电压、增益、噪声合成、复位、频谱、时钟、稳态功率相关量与规格标志。两份参数研究独立生成三温度下的 3,072 和 375 条参数记录，校验全温结果、最差工况和分位数。
6. 若 `verification_supported` 为真，核对 [核验报告](verification.md) 与 `solve` 的原始输入和输出摘要、检查数量、最差样本、跳过原因与退出码。当前复位、比较器和采样保持样例完整通过。驱动、仪表放大器及前置放大器保留缺项。旧版缺少该命令时会标记为不支持。
7. 同时提供 `calibrate` 和 `calibration/` 时，额外复算三份 RLC 校准请求和两份 CSV 转换得到的 RC 请求。将验证集改回标称参数，确认退出码 2、状态 `validation_regression`，并核对拟合值没有改变。这五项单独报告。老包 `calibration_supported=false` 时保留兼容检查，[新包验收](qualification.md)则要求这些检查齐全。

| 分析 | 示例数 | 报告中 `count` 的含义 |
| --- | ---: | --- |
| `solve` | 6 | 各分析采样点之和，工作点计 1 |
| `trace` | 2 | 输出的时间点数 |
| `spectrum` | 2 | 频率格点数 |
| `study` | 2 | 参数组合运行数 |
| `mixed` | 2 | 模拟时间点数 |
| `stability` | 1 | 扫频点数 |
| `periodic` | 1 | 末周期样点数 |

本机对 macOS arm64 版本 `0.6.0` 的包内求解器 `fef93b53f658` 实测，16 个示例与 5 组拒绝检查均通过。`passed` 计入完成计算和数据一致性检查的示例。`buck.json` 的结果仍为 `out_of_spec`，报告保留 `peak_voltage` 与 `peak_current` 两项超限。需根据 `analysis_status` 和 `violations` 单独判断电路规格。Windows 的目录、PE 和版本拒绝逻辑有本地模拟测试，原生运行需在 Windows 完成。独立压力和进程回收测试见[工作台压力回归](stress.md)。

## Windows 打包时生成依赖声明

[依赖清点工具](../release/windows_notices.py)从求解器与桌面两个锁定的 Cargo 依赖图中提取目标平台的常规和构建依赖，排除只由开发依赖引入的包。调用 `cargo metadata --locked --offline --filter-platform`，需要本地缓存。默认目标为 GNU，也可显式选择 MSVC。输出目录需为新目录或空目录。

```sh
python3 -B release/windows_notices.py --out "$package/third-party/windows"
python3 -B release/windows_notices.py --target x86_64-pc-windows-msvc --out "$msvc_package/third-party/windows"
python3 -B tests/test_preview.py
```

当前两种目标各解析出 104 个外部依赖，按原文 SHA-256 合并为 66 份文件。`NOTICES.md` 与 `index.json` 记录包名、版本、来源、许可声明、正文路径与所用组件。缺少许可文件会停止生成。三个 `webview2-com` 系列包的发布归档缺少仓库级 MIT 文件，脚本对已经核实的版本和上游地址使用随附原文。若版本、声明或上游不再匹配，需重新核实。该清点仅覆盖 Cargo 包，分发前仍需单独核对原生 Microsoft WebView2 Loader 和运行时的相关条款。
