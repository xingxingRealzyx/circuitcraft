# TTL32 · 用 74HC 逻辑仿真一颗 32 位 CPU

[English](#english) · [工程格式与仿真范围](../../docs/digital.md) · [裸机汇编](smoke/smoke.S) · [网表](hardware/pin-netlist.json) · [BOM](hardware/bom.csv)

TTL32 是一颗单核 RV32IMA 实验 CPU，指令和数据共用 32 位总线。先让它算出 74 × 32，再观察它如何把结果写到跨越两个总线字的地址。可选实验让同一套数据通路运行无 MMU Linux，登录 Buildroot，执行算术和文件读写，最后关机。

## 第一次运行

在 CircuitCraft 仓库根目录，用 Rust 1.88 或更新版本构建。首次构建需要获取 Cargo 依赖。编译完成后，下面的自检完全离线，随附的 [110 字节程序](smoke/)不需要交叉编译器、外部模拟器或私有器件库。

```sh
cargo build --release --locked
target/release/circuitcraft rv32 examples/ttl32/smoke.json > target/ttl32.json
```

打开 `target/ttl32.json`，确认 `passed` 为真、串口输出 `TTL32_OK`、`registers[28]` 为 2368。查看 `trace` 的第 8、9 拍。写入地址 `0x80001003` 时先使能字节通道 `1000`，再使能下一字的 `0111`。读回时重复这两个通道组合。整个程序执行 63 条指令，发生 87 拍传输。

## 运行验证

使用 Python 3.9+ 标准库。下列两个命令任选其一。若使用自定义构建目录，可在命令后加 `--cli /path/to/circuitcraft`。

```sh
python3 examples/ttl32/run.py
python3 examples/ttl32/run.py --linux
```

- 默认离线校验两份网表和 BOM，执行 14,068 项裸机比对、12,840 项四态 ALU 检查、1,024 对寄存器读写和 16,384 种一级译码转换。脚本还会改错预期值，并给 10 份接错引脚的网表重新计算摘要，验证仿真器能发现接线错误。
- `--linux` 包含上述检查，还会按需获取[固定版本的镜像和设备树](linux/)并校验 SHA-256。内核与设备树单独获取。串口自动登录仅用于隔离的仿真环境。
- 结果写入 `examples/ttl32/results/`。先看本次运行的 `summary.json`，再查看 `bare/vectors.tsv` 和 `pins.vcd`。Linux 实验另有 `uart.log`、`boot74.md` 和 `bus.vcd`。引脚波形按四态求值的迭代次数排列，总线波形按采样序号排列。两者都不能用来测量物理延迟。

| 工程 | 验证内容 | 预期结果 |
|---|---|---|
| [smoke.json](smoke.json) | 乘法、跨字读写、UART 和关机 | `TTL32_OK`，跨字 2 次 |
| [linux.json](linux.json) | 使用真值表计算 ALU | 53,929,405 条指令，202 次中断 |
| [linux-pins.json](linux-pins.json) | 使用网表计算 ALU，与真值表运行逐项比较 | 相同的寄存器、串口、RAM 及 80,932,345 拍总线摘要 |
| [timer-stress.json](timer-stress.json) | 虚拟定时器每个执行机会推进 1 µs | 75,157,321 条指令，7,038 次中断 |

[Linux 回归基线](linux/expected.json)记录固定输入的指令数、中断数和摘要。两种 ALU 共享 CPU 控制模型。[独立四态测试台](tools/boot74.py)先从镜像开始执行，再比较启动前 397 条指令产生的 512 个连续总线拍。只有这一段做了独立的逐引脚启动验证。

## 电路范围

[九种 74HC 器件](models/74xx.json)共 355 片，149 片用于 ALU 和结果选择，201 片用于寄存器、锁存、总线等，另有 5 片用于[一级译码](hardware/decode.json)。模型以器件引脚、[逻辑真值表](models/logic74.json)和[时序参数](models/timing74.json)描述。用 `python3 examples/ttl32/tools/pins74.py --check` 可复核网表和 BOM。

完整启动时，CircuitCraft 对指定网表的 ALU 逐门求值，按接线生成行选择和一级译码表。寄存器传送、控制时序、CSR、64 MiB RAM、定时器和串口使用行为模型。BOM 仅包含这两份网表的器件。静态估算中，最长写回路径需要 674 ns，在 2 MHz 下单周期余量为 −174 ns。走线、负载、保持时间和电源完整性仍待验证。详见运行生成的 `results/timing.md`。

## English

TTL32 models a single RV32IMA hart with a shared 32-bit bus. Run the commands above from the repository root with Rust 1.88+ and Python 3.9+. After the build, the [bundled smoke test](smoke/) and the default Python suite work offline. Inspect beats 8 and 9 in `target/ttl32.json` for the split store of 2368 to `0x80001003`. The program prints `TTL32_OK` and powers off.

Add `--linux` to download missing [pinned inputs](linux/) and boot Linux 6.1.14 without an MMU. The runner compares the truth-table and wired ALUs, checks the [regression digests](linux/expected.json), and repeats the boot with more frequent timer interrupts. See `examples/ttl32/results/summary.json` for the latest run and `uart.log` for the guest session.

The full boot uses a functional control, register transfer, RAM and peripheral model. A separate four-state testbench exercises 355 packages for the first 397 instructions and checks 512 consecutive bus beats. The BOM covers the modeled circuits only. See `results/timing.md` for the 674 ns writeback estimate and remaining physical checks. The VCD axes use delta steps or sample indices, with no mapping to wall-clock time.
