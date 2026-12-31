# CircuitCraft · macOS installation / macOS 安装

[Internal desktop testing / 独立桌面内测](docs/desktop-delivery.md) · [Quick start / 安装与切换](release/QUICKSTART.md)

**Apple silicon · macOS 13+** · [Releases](https://github.com/xingxingRealzyx/circuitcraft/releases) · [Build from source](https://github.com/xingxingRealzyx/circuitcraft/blob/main/README.en.md) · [源码构建](https://github.com/xingxingRealzyx/circuitcraft/blob/main/README.md)

Use the public preview for Apple silicon Macs. Windows and Intel Mac installers are not included in this release. If the assets below are unavailable, follow the source build guide.

本预览包适用于 Apple 芯片 Mac。该版本暂未提供 Windows 和 Intel Mac 安装包。发布页尚未提供下列附件时，可按源码指南自行构建。

For the independent [development workbench](docs/desktop.md), build from source. The steps below cover the CLI preview.

独立[桌面工作台](docs/desktop.md)目前从源码构建。下文适用于 CLI 预览包。

## 1. Verify the archive / 校验下载

Choose **v0.6.0-preview.1** on the Releases page. Save both files from the same release to a new folder. Run the following command in that folder before opening the ZIP.

在发布页找到 **v0.6.0-preview.1**，将该版本的两个附件存入同一个新文件夹。在终端进入该目录，解压前执行校验。

- `CircuitCraft-0.6.0-preview.1-macos-arm64.zip`
- `SHA256SUMS`

```sh
shasum -a 256 -c SHA256SUMS
```

Expect `OK` for the ZIP. To verify the GitHub Actions build attestation, use a signed-in GitHub CLI with attestation support. Stop if a check fails.

ZIP 应显示 `OK`。还可使用已登录且支持构建证明的 GitHub CLI 复核发布来源。校验失败请停止安装。

```sh
gh attestation verify CircuitCraft-0.6.0-preview.1-macos-arm64.zip \
  --repo xingxingRealzyx/circuitcraft \
  --signer-workflow xingxingRealzyx/circuitcraft/.github/workflows/release.yml
```

The binaries use ad hoc signatures. They have not been signed with an Apple Developer ID or notarized by Apple. If macOS blocks opening a file, keep the security settings in place and build from the public source.

这些程序使用临时签名，尚未经过 Apple Developer ID 签名和公证。若系统阻止打开，请保留安全设置并从公开源码构建。

## 2. Install / 安装

Extract the ZIP to get `CircuitCraft/`. This is a command-line package. Keep the entire extracted directory together. No separate SPICE installation, GUI or part library is required.

解压后得到 `CircuitCraft/` 目录。本包提供命令行工具。请整体保留解压目录。无需另装 SPICE 引擎、图形工作台或器件库。

## 3. Run the example / 运行示例

Open Terminal in a fresh, writable copy of the extracted `CircuitCraft/` folder. The commands use the files under `bin/` and `examples/`.

在终端进入新解压且可写的 `CircuitCraft/` 目录。命令使用其中的 `bin/` 和 `examples/`。

```sh
./bin/circuitcraft check examples/orion-reset.cir
./bin/circuitcraft solve examples/orion-reset.cir > reset.json
```

In `reset.json`, the last transient sample of `voltages_v.RESET` should be about 3.27765 V at 50 ms. This is an unloaded RC model.

查看 `reset.json` 中瞬态分析的 `voltages_v.RESET`，50 ms 末点约为 3.27765 V。这个 RC 模型未接芯片负载。

## 4. Update or remove / 更新或移除

Store projects outside the installation folder. For updates, verify a fresh download and keep the previous version until you have tested the new one. Remove the extracted folder to uninstall. See `SOURCE.txt` in the preview for the source revision.

请把工程保存在安装目录之外。更新时重新下载并校验，确认新版可用后再移除旧版。卸载时移除解压目录。预览包中的 `SOURCE.txt` 记录构建所用的源码版本。
