# 桌面版构建与配套验证

本流程面向内部验证。CLI 公开预览继续使用原来的发布流程。这里的脚本不会上传、替换系统安装或发布版本。工作台设计见[交付与兼容性](design/Delivery.figcraft)和[预览图](design/Delivery.png)。

## 版本与协议

`circuitcraft --capabilities` 无需网表。单行 JSON 声明 `circuitcraft.capabilities/1`、产品、程序版本、命令对应的结果格式、分析类型、矩阵及容量。已发布的同版本号程序可能具有不同能力。独立工作台只调用自身附带的求解器。启动分析前检查产品、软件版本、命令、矩阵和输入长度。收到报告时核对格式、版本和实际输入的 SHA-256。验证失败时保留输入并显示错误。

PCBCraft 侧还检查预检与求解是否使用相同二进制，显示来源、协议和摘要。旧版本只有明确返回已知用法错误时才能走兼容分支。未知格式、错误声明、超时、程序被替换都不能走该分支。原理图联动使用 `probes.json` 声明的 `circuitcraft.probes/1`，最多 24 MiB。快照内可以读波形、导出或按探针返回，不会通过快照改写原理图。参见[联调复验](https://github.com/xingxingRealzyx/pcbcraft/blob/main/docs/circuit-desktop-test.md)。

## 构建

使用 Python 3.10 以上和 Rust 1.92。首次构建需要获取锁定的 Cargo 依赖。使用新的输出位置。版本号以根目录 Cargo.toml 为准，后缀 `-preview.N` 用于标记内测包。

### Apple 芯片 Mac

```sh
bash app/build.sh
python3 -B release/preview.py --platform macos-arm64 --version 0.6.0-preview.9 --output target/preview
python3 -B tests/desktop/run.py --out "$PWD/target/native-shots"
node --test tests/desktop/plots.cjs
```

工作台最低系统版本为 macOS 13，打包时检查本地签名、示例和界面资源。测试驱动只能存在于单独的测试构建中。与 PCBCraft 联调时将两个 .app 放在同一目录。

### Windows x64

请在有 MSVC、Windows SDK、Rust MSVC 工具链和 WebView2 Runtime 的 Windows 上用 PowerShell 执行。

```powershell
$env:CARGO_TARGET_DIR = "$PWD\target"
cargo build --release --locked
$env:CRAFT_SOLVER_TEST = "$PWD\target\release\circuitcraft.exe"
cargo test --manifest-path app/windows/Cargo.toml --locked
cargo build --release --locked --manifest-path app/windows/Cargo.toml
python -B release/preview.py --platform windows-x86_64 --version 0.6.0-preview.9 --output target/preview
$env:CIRCUITCRAFT_TEST_PREVIEW = "$PWD\target\preview\CircuitCraft-0.6.0-preview.9-windows-x86_64"
python -B -m unittest discover -s tests -p 'test*preview.py' -v
```

工作台使用 Wry 与 WebView2，在本地加载编入程序的 HTML、CSS、JS。文件对话框由系统提供。Windows 主程序和求解器分别为 `CircuitCraft.exe` 与 `bin/circuitcraft.exe`。联动建议将整个解包目录作为 `PCBCraft.exe` 旁的 `CircuitCraft` 子目录保留。切勿将两个程序平铺在同一个文件夹中。`--version` 输出产品与软件版本。`--self-test` 在隐藏窗口中载入示例，完成求解、核对输入并检查结果区，超时或未显示结果均失败。偏好仅保存受支持的语言与主题。

从其他平台检查 Windows GNU 产物时，需明确指定 `--target x86_64-pc-windows-gnu --cross --build-dir DIR`。这种包的 `native_checks` 为 false。交叉编译只适合开发验证，不能据此推断真机安装、WebView2 渲染或原理图回跳通过。外部分发前还需独立核验 WebView2 原生加载器的许可、平台签名及系统安装体验。

## 验收

1. 从可信来源核对 ZIP 的 SHA-256。运行[解压包回归](qualification.md)核对清单、校准正反例、两套求解后端和信号链。解压后按[离线检查](preview-checks.md)运行 16 个示例、双后端解析对照和错误拒绝测试。计算成功与工况合规分别记录。
2. 按[版本切换与回退](preview-install.md)在空目录验证安装。通过 `CIRCUITCRAFT_TEST_PREVIEW` 提供受信任的包目录后，`tests/test_manage_preview.py` 会构造前一版的包标识，验证切换、回退和损坏包拒绝。这项自动化演练复用同一程序。实际跨版本迁移仍需两个独立构建。
3. macOS 继续执行[原生宿主压力测试](stress.md)。另在 PCBCraft 中用交流电压、电流及取消分别检查回跳，并核对两侧选区。
4. 用 [ESP32-P4-C6-UNO](board-regression.md)复查电路与工程归档，保留未覆盖、证据失效及指标未通过的记录。
5. [原生验证工作流](../.github/workflows/desktop-preview.yml)支持按需执行和相关 PR 检查。两个平台独立构建、解压和回退，执行[波形、网表及内测回归](qualification.md)，不上传安装包。
