# CircuitCraft · 内部验证版 / Internal preview

仅在可信环境中使用。macOS 版为 Apple 芯片本地签名构建，未公证。Windows x64 版需 WebView2 Runtime。若 manifest.json 中 native_checks 为 false，构建机仅检查过包的结构，需在 Windows 通过桌面自测与示例复验。请保留整个目录。随包清单用于检查文件完整性，来源应通过可信渠道独立核对。

请打开 CircuitCraft.app 或 CircuitCraft.exe。首个复位示例应显示 31 个交流频点和 5001 个瞬态点，50 ms 末点约为 3.27765 V。工作台支持中英文和浅色、深色、跟随系统。打开降压示例后请查看每个指标，示例含未达标工况。PCBCraft 打开的原理图快照只读，选取电压或电流后可以返回定位。

Keep the entire directory. Use trusted builds only. The Apple silicon app is locally signed and unnotarized. Windows x64 requires WebView2 Runtime. If native_checks is false, native validation is pending. Open CircuitCraft.app or CircuitCraft.exe. The reset circuit should reach 3.27765 V at 50 ms. The buck example includes an out-of-spec result.

## 本机复验 / Local checks

从解压目录运行，使用 Python 3.10 或更高版本。请把 PACKAGE 和 ROOT 替换为解压目录和独立安装目录的绝对路径。Windows 可用 py -3。只在已经安装另一个版本后使用 rollback。安装工具保留各版本，输出当前程序路径。

Run with Python 3.10+ from the extracted package. Substitute absolute paths for PACKAGE and ROOT. Use an isolated install directory. Rollback needs a previous version. The manager prints the active desktop and CLI paths.

```sh
python3 -B check_preview.py --root PACKAGE
python3 -B manage_preview.py --root ROOT install PACKAGE
python3 -B manage_preview.py --root ROOT status
python3 -B manage_preview.py --root ROOT rollback
```

Windows 还需运行 `CircuitCraft.exe --self-test` 检查 WebView2 界面能否载入并显示计算结果。On Windows, also run `CircuitCraft.exe --self-test` to check the embedded desktop.
