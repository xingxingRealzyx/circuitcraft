# 内测版安装、升级与回退

[安装工具](../release/manage_preview.py)管理本地、已解压且来源可信的 CircuitCraft 桌面内测版。需要 Python 3.10 或更高版本。macOS 使用 Apple 芯片版本，Windows 使用 x64 版本并需已安装 WebView2 Runtime。原有 CLI 独立发行包和日常应用目录不参与此流程。

先通过可信渠道核对下载包的独立 SHA-256，再用系统工具解压。程序不下载或解压 ZIP。包内清单可检查内容是否一致，无法证明来源。macOS 应用使用本地签名，未完成 Developer ID 签名或公证。若系统拒绝运行，请保留原有安全设置。

## 首次安装

先关闭正在使用的内测版并保存工程。安装位置必须是新目录或空目录，与解压位置相互独立。请把个人工程、模型和导出结果保存在安装目录外。

macOS 终端示例从解压后的包根目录运行。

```sh
ROOT="$HOME/CircuitCraft-Preview"
python3 -B manage_preview.py --root "$ROOT" install "$PWD"
python3 -B manage_preview.py --root "$ROOT" status
```

Windows PowerShell 示例同样从包根目录运行。

```powershell
$Root = Join-Path $HOME 'CircuitCraft-Preview'
py -3 -B .\manage_preview.py --root $Root install (Get-Location).Path
py -3 -B .\manage_preview.py --root $Root status
```

成功时输出一行 JSON。用 `desktop` 指向的 .app 或 .exe 打开工作台，`cli` 指向配套求解器。`current` 为已选版本，`previous` 为上次选择，`installed` 列出已登记版本。初次安装的 `previous` 为空。工具不改系统 PATH、快捷方式、PCBCraft 配置或已启动的进程。切换后重新读取 `status` 返回的程序路径，固定的旧路径仍会启动旧版。

## 升级和恢复

1. 核对并解压较新版本。进入新包目录，沿用同一个独立安装目录再次运行 `install`。版本形如 `0.6.0-preview.4`，按数字比较。已安装的版本不会被覆盖。
2. `rollback` 会验证并重新选中上一版。该操作交换当前和上一版，重复执行可切回。用 `activate VERSION` 选择已登记的其他版本。
3. `status` 重新核对当前版本并执行示例。若当前文件损坏，可直接尝试回退。回退目标必须通过同样的验证。若目标也已损坏，请将可信包安装到另一个全新目录。

例如已从 preview.3 升级到 preview.4 后，可运行以下命令。Windows 下将 `python3` 换成 `py -3`。

```sh
python3 -B manage_preview.py --root "$ROOT" rollback
python3 -B manage_preview.py --root "$ROOT" activate 0.6.0-preview.4
python3 -B manage_preview.py --root "$ROOT" status
```

## 切换时的检查

- 比对 `manifest.json` 的版本、平台和 `circuitcraft.preview/1` 格式，重新列举除清单外的文件并逐个校验 SHA-256。拒绝链接、重复键、缺失、多余或被修改的文件。后续切换还会核对安装时保存的清单摘要。
- macOS 检查应用与内置求解器的签名、架构和 Info.plist。Windows 检查桌面程序与求解器的 PE 架构，验证桌面版本，并在临时用户目录执行隐藏窗口的 `--self-test`。若 WebView2 退出后短时占用临时数据，清理最多重试 6 次，累计等待 3.15 秒，仍无法清理时该次验证失败。两端都检查探针协议、求解器 `--version` 和 `--capabilities` 的命令格式、矩阵、分析类型及规模上限。
- 对内置 `orion-reset.cir` 执行 `check` 和 `solve`，核对输入摘要、工作点、31 个交流复数值和 5,001 个瞬态样本。50 ms 末点 `reset_v` 应约为 3.27765 V。该检查只覆盖内置 RC 示例。需要复验完整示例集时，从解压目录执行 `python3 -B check_preview.py --root "$PWD"`，Windows 下使用 `py -3 -B check_preview.py --root (Get-Location).Path`，详见[预览包复验](preview-checks.md)。
- 在独立安装目录内先暂存，再放入 `versions/<版本>`，两处各验证一次。最后通过原子替换 `.circuitcraft-preview.json` 更新选择。复制、验证或提交失败时，工具返回非零状态，已有版本的选择保持不变。异常断电或强行终止可能留下锁或暂存目录。确认没有进程正在安装后，可用全新独立目录重新安装，避免误删原来的版本。

## 开发复验

以下命令从源码仓库根目录运行。只做合成测试时不设置环境变量。增加原生测试时，指定对应平台已解压的可信包，版本至少为 preview.2。

```sh
export CIRCUITCRAFT_TEST_PREVIEW="/absolute/path/to/CircuitCraft-0.6.0-preview.4-macos-arm64"
python3 -B -m unittest discover -s tests -p 'test_manage_preview.py' -v
```

```powershell
$env:CIRCUITCRAFT_TEST_PREVIEW = 'C:\preview\CircuitCraft-0.6.0-preview.4-windows-x86_64'
py -3 -B -m unittest discover -s tests -p 'test_manage_preview.py' -v
```

原生测试仅操作临时目录。它用同一应用的本地前一版标签演练升级、回退和重新选择，再修改探针配置并更新清单，检查失败后原选择和示例仍然有效。这不能证明任意历史版本的用户数据都可迁移。Windows 的交叉编译包只能在 Windows 本机确认桌面运行结果。
