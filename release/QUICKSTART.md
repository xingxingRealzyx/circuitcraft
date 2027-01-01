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

## 数值核验 / Numerical verification

在工作台打开 `.cir` 网表，运行 `solve` 后点「数值核验」。右栏显示检查、跳过和超差次数。展开检查项查看最坏点、误差限值和跳过原因。命令行可获取完整的 `circuitcraft.verification/1` 报告。

Open a `.cir` netlist, run `solve` and select **Verify**. Expand a check to inspect its worst sample, tolerance or reason for a skipped check. The CLI returns the full `circuitcraft.verification/1` report.

从解压目录运行以下命令。后续示例沿用同一终端中的变量。Run from the extracted package and keep the same shell for the following examples.

**macOS**

```sh
cli=./CircuitCraft.app/Contents/Helpers/circuitcraft
"$cli" verify --matrix auto CircuitCraft.app/Contents/Resources/examples/orion-reset.cir
```

**Windows PowerShell**

```powershell
$cli = ".\bin\circuitcraft.exe"
& $cli verify --matrix auto .\examples\orion-reset.cir
```

| `status` | 解释 | Meaning |
| --- | --- | --- |
| `pass` | 列出的检查均在容差内 | All listed checks were within tolerance. |
| `partial` | 已检查项未超差，仍有跳过项，需查看 `reasons` | Completed checks were within tolerance. Inspect `reasons` for gaps. |
| `not_checked` | 没有可用的核验结果 | No applicable check completed. |
| `fail` | 至少一项超差 | At least one check exceeded tolerance. |

`verify` 的 `fail` 仍输出报告并返回 2。其余数值状态返回 0，自动化验收应明确检查 `status`。数值一致性不能证明实物精度。

`verify` returns 2 with a report for `fail` and 0 for the other numerical outcomes. Check `status` explicitly before accepting a run. Numerical consistency alone cannot establish hardware accuracy.

## 单元件校准 / Single-component calibration

`calibrate` 在命令行中拟合一个 R、L 或 C，再用独立数据验证。`calibration/` 中的 `dc-divider.json`、`ac-inductor.json` 和 `rc-step.json` 可直接运行。另有 RC 模板和两份 CSV，供你复现从导入到验证的过程。示例数据均为合成数据。将生成的文件写到包外的新路径，避免破坏包的完整性。

Use `calibrate` in the CLI to fit one R, L or C and validate it on held-out data. Run any of the three JSON examples above directly, or rebuild the RC request from the template and two CSV files. All example observations are synthetic. Use a new output path outside the package to preserve its integrity.

**macOS**

```sh
"$cli" calibrate calibration/dc-divider.json
work=$(mktemp -d)
python3 -B calibration_csv.py --kind synthetic --template calibration/rc-template.json --fit calibration/rc-fit.csv --validation calibration/rc-validation.csv --out "$work/request.json"
"$cli" calibrate "$work/request.json"
```

**Windows PowerShell**

```powershell
& $cli calibrate .\calibration\dc-divider.json
$request = Join-Path $env:TEMP ("circuitcraft-" + [guid]::NewGuid() + ".json")
py -3 -B .\calibration_csv.py --kind synthetic --template .\calibration\rc-template.json --fit .\calibration\rc-fit.csv --validation .\calibration\rc-validation.csv --out $request
& $cli calibrate $request
```

RC 示例的 `parameter.fitted` 应约为 `1.2e-6` F。请对比 `validation.baseline` 和 `validation.calibrated`。使用实测记录时，按自己的电路调整模板，并将 `--kind synthetic` 换为 `--kind measured --instrument "仪器标识"`。两份 CSV 必须来自独立记录，文件名与采样坐标互不重复，表头需标注单位，测量不确定度需大于零。校准不会改写网表或器件库。

The RC example should give `parameter.fitted` near `1.2e-6` F. Compare `validation.baseline` with `validation.calibrated`. For real measurements, adapt the template and replace `--kind synthetic` with `--kind measured --instrument "instrument ID"`. Use independent recordings with distinct filenames, disjoint sample coordinates, units in the header and positive measurement uncertainties. Calibration leaves the netlist and library unchanged.

`calibrate` 通过时返回 0，其他数值结论返回 2 并保留 `circuitcraft.calibration/1` 报告。两条求解命令返回 1 时，请先处理输入或求解错误。

`calibrate` returns 0 on `pass` or 2 with a `circuitcraft.calibration/1` report for other numerical conclusions. Exit code 1 from either solver command indicates an input or solver error.
