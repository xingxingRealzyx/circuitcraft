# TTL32 Linux 启动输入 / Linux boot inputs

在本目录执行下列命令。使用 Python 3.9+ 标准库。脚本只下载本地缺失的文件，先验证镜像压缩包，再按 [SHA256SUMS](SHA256SUMS) 验证两个输入。已有文件校验失败时停止并保留原文件。

Run here with Python 3.9+ and the standard library. The script downloads missing files, verifies the upstream ZIP before reading its Image member and checks both inputs against [SHA256SUMS](SHA256SUMS). A bad cache stops the operation without overwriting files.

```sh
python3 fetch.py
python3 fetch.py --check
```

离线使用时将已有的 `Image` 和 `sixtyfourmb.dtb` 放在同一目录，运行 `python3 fetch.py --from-dir /path/to/inputs`。这两个文件均被 Git 忽略。旧测试系统允许串口免密登录，仅在隔离环境仿真。

For offline use, place the raw files together and run `python3 fetch.py --from-dir /path/to/inputs`. Both files are ignored by Git. Keep this test system isolated because its serial console permits passwordless login.

| 文件 / File | 来源 / Pinned upstream |
|---|---|
| `Image` | [Linux 6.1.14 RV32 no-MMU with initramfs](https://github.com/cnlohr/mini-rv32ima-images/blob/7da8c6e486b7d510426b5c2283cd338abcf04eb7/images/linux-6.1.14-rv32nommu-cnl-1.zip) |
| `sixtyfourmb.dtb` | [mini-rv32ima 64 MiB device tree](https://github.com/cnlohr/mini-rv32ima/blob/84858f58cb41899705e2ff2d6ee3b2d5c0795bfe/mini-rv32ima/sixtyfourmb.dtb) |


## 选择执行路径

在仓库根目录用 `python3 examples/ttl32/hardware.py --linux` 执行[并行 NOR 和 64 MiB SRAM 板的启动实验](../README.md#linux-扩展板)。它校验输入文件后生成匹配板载 CPU 时钟的派生设备树，保留原始文件。验收包括完整 SRAM 写入、串口会话和正常关机。500 kHz 板使用原版镜像会在 futex 初始化之后卡在定时中断中。下方的 20 Hz 对照内核可以登录 Buildroot。网表中有已编程的 NOR 内容，保留在本地忽略目录。

`python3 examples/ttl32/run.py --linux` 单独执行 Rust 功能参考实验，使用本目录的 `expected.json`。两条路径的时钟、串口输入节奏和命令集不同。

## 低频处理器上的 Linux 对照实验

默认的 `hardware.py --linux` 始终使用原始镜像。板载时钟为 500 kHz 时，100 Hz 周期节拍只留 5,000 拍。可以另编一个 20 Hz 内核，将每个节拍增加到 25,000 拍。这个改动会降低内核调度和部分超时的时间分辨率。CPU、CLINT、串口与设备树的频率保持不变。

[构建脚本](build_control.py)在 Linux 主机上运行，依赖 Python 3.9+、内核构建工具和支持 RV32IMA 的交叉编译器。以下三个文件放在同一个输入目录，脚本先核对 SHA-256，再在临时目录中解包。无需将第三方源码、补丁或镜像提交到仓库。

| 输入文件名 | 来源 |
|---|---|
| `linux-6.1.14.tar.xz` | [Linux 6.1.14](https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-6.1.14.tar.xz) |
| `cnl-6.1.defconfig` | [原始内核配置](https://raw.githubusercontent.com/cnlohr/mini-rv32ima/c3900613b11ce886e9f01eadb0f6230d04983eb2/configs/custom_kernel_config) |
| `0001-Experimental-RISC-V-32-bit-No-MMU-support.patch` | [原 Buildroot 的 RV32 无 MMU 和系统调用补丁](https://raw.githubusercontent.com/cnlohr/buildroot/f6c5488ad2e8e83e69b29dd573edaeea90a640c2/board/qemu/riscv32-virt/nommu/patches/linux/6.1.14/0001-Experimental-RISC-V-32-bit-No-MMU-support.patch) |

从 `examples/ttl32` 执行，构建输出目录须为新目录。示例使用 Zephyr SDK 1.0.1 的 GCC 14.3.0 和 GNU ld 2.43.1。原始镜像由 GCC 12.2.0 构建，因此比较这两份镜像无法完全分离编译器的影响。可加 `--hz 100` 另建同工具链的对照。

```sh
python3 linux/fetch.py --check
export CROSS_COMPILE=/opt/toolchains/zephyr-sdk-1.0.1/gnu/riscv64-zephyr-elf/bin/riscv64-zephyr-elf-
python3 linux/build_control.py --from-dir /path/to/inputs results/linux-hz20
python3 linux/build_control.py --check results/linux-hz20
python3 hardware.py --linux --kernel results/linux-hz20/Image --out results/ac-pipeline-hz20
```

脚本直接复用原始镜像中的 1,378,336 字节 CPIO。校验涵盖入口地址、内核配置、根文件系统字节和 451 个系统调用槽位的可用性。原始镜像有 209 个有效入口。只改内存映射会遗漏 22 个入口，包括 BusyBox 等待子进程所需的 `wait4`。硬件验收仍需检查引脚仿真输出、完整串口会话和关机结果。

### 五组外设的内核

[扩展板复现步骤](../PERIPHERALS.md)使用 `build_control.py --peripherals --hz 16`。未指定 `--hz` 时常规版本仍默认为 20 Hz，精简版本默认为 12 Hz。它将 `ttl32_board.c`、`ttl32_inputs.c` 和 `../tools/hc_sd.h` 加入内核构建，开启 GPIO、块设备、VFAT、帧缓冲、I²C 和 evdev。构建脚本核对五个初始化函数的实际入口。启用块设备后增加 `ioprio_set` 和 `ioprio_get` 两个系统调用，其余槽位和原始 CPIO 仍须通过基线检查。设备使用固定 MMIO 地址，须与扩展主板配套。

### 串口主板精简内核

`--peripherals --lean` 保留 64 MiB 内存初始化、原始 Buildroot CPIO、正常的 getty 和 login、211 个系统调用及五组外设。去掉 VT 文本控制台、VirtIO、Goldfish、部分调试支持、旧版块设备自动加载和 GPT 解析。VGA 帧缓冲和串口控制台仍可用。整卡 FAT 和 MBR 分区仍受支持，GPT 卡请用未精简的版本。

内核主体继续按体积优化。仅对计时、调度、中断和 8250 串口子目录启用 `-O2`。从 16 Hz 切换到 12 Hz 另行比较，CPU 和 CLINT 仍均为 500 kHz。两档的内核节拍分别约为 62.5 ms 和 83.3 ms。轮询驱动的响应可能变慢，键盘接收 FIFO 仍为 8 字节。

以下命令在 `examples/ttl32` 执行，沿用前文的交叉工具链和输入目录。先按[外设验收](../PERIPHERALS.md)准备基线与空白卡。两次运行都只改写各自的卡副本。

```sh
for rate in 16 12; do
    kernel="results/linux-lean${rate}"
    python3 linux/build_control.py --from-dir /path/to/inputs --peripherals --lean --hz "$rate" "$kernel" || break
    python3 linux/build_control.py --check --peripherals --lean --hz "$rate" "$kernel" || break
    python3 hardware.py --linux --peripherals --kernel "$kernel/Image" --check-io \
        --sd-image results/linux-peripherals/source.img --out "results/lean${rate}" || break
    python3 tools/hc_media.py check "results/lean${rate}/sd-result.img" || break
    python3 tools/hc_vga.py --capture "results/lean${rate}/video.csv" --out "results/lean${rate}/vga" || break
done
python3 tools/hc_startup.py results/peripherals results/lean16 results/lean12
```

[启动对比工具](../tools/hc_startup.py)以第一份报告为基线，核对网表、时钟、输入、串口日志和成功关机记录。计时从复位释放到收到第一个 Shell 提示符。新报告另外记录内核串口发出 `Run /init as init process` 的时刻以及进入 Shell 前的中断窗口总时钟数。窗口包含中断入口到返回之间的调度，和单条中断服务程序耗时不同。旧报告没有这些观测值时不补估算。

#### 500 kHz 主板启动实测

三轮的 CPU、CLINT、设备树、原始根文件系统和初始卡镜像相同。表中时间取自引脚仿真得到的板上周期，均自复位释放开始。最后一列只比较进入 Shell 的时间。

| 构建 | 内核镜像含 CPIO（字节） | 登录提示（秒） | 首次 Shell（拍） | 首次 Shell（秒） | 耗时缩短 |
|---|---:|---:|---:|---:|---:|
| 常规 16 Hz | 3,846,904 | 1,599.01 | 877,346,624 | 1,754.69 | 基线 |
| 精简 16 Hz | 3,759,620 | 1,019.29 | 541,758,152 | 1,083.52 | 38.25% |
| 精简 12 Hz | 3,759,620 | 853.10 | 451,564,573 | 903.13 | 48.53% |

三轮首次取指都在第 50,331,750 拍，完整初始化内存固定占用约 100.66 秒。精简版本同时改变了驱动配置和部分代码的编译选项，无法单独将同频差值归因于其中某一项。两份精简版在进入 Shell 前的中断窗口占比分别为 41.65% 和 30.32%。12 Hz 版本从内核报告启动 `/init` 到登录提示仍需 343.17 秒，登录到提示符另需 50.02 秒。

两份精简镜像均通过标准登录、四个字符设备节点检查、SD 卡 VFAT 文件写入与重挂读回、正常关机及 512 个总线事务的独立四态复核。VGA 子板回放所得的帧与常规版逐字节一致。

### 仅改变内核功能的对照

`--trim` 只选择 Kconfig 开关，不改节拍和编译选项。配合 `--peripherals` 使用。为避免混淆，比较时显式指定同一 `--hz`，并在同一组里保持 `--lean` 的取值相同。原始 CPIO、正常登录、64 MiB 全量初始化及五组外设验收都保留。

| 配置 | 改动及代价 |
|---|---|
| `--trim board` | 采用前文精简版的功能清单，移除虚拟终端、虚拟设备支持、GPT 及部分调试和兼容功能。单独启用时保留常规内核的 `-Os` |
| `--trim minimal` | 在 board 基础上取消 `/proc/sys` 运行时调参、SiFive PLIC、额外的 16550A 型号探测、GPIO 字符设备 v1、独立的 `msdos` 文件系统和解包时恢复归档修改时间。继续用 VFAT 挂载 FAT16，GPIO 保留 v2 和 sysfs。应用若需要上述接口或原始文件时间，应保留上一级配置 |

以下命令沿用前文的输入及空白卡。第一组对照常规 16 Hz，第二组对照已经启用局部 `-O2` 的精简 12 Hz。两组之间还存在优化级别与节拍差异。

```sh
python3 linux/build_control.py --from-dir /path/to/inputs --peripherals --hz 16 --trim board results/linux-features16
python3 linux/build_control.py --from-dir /path/to/inputs --peripherals --hz 12 --lean --trim minimal results/linux-minimal12

for variant in features16 minimal12; do
    out="results/${variant}"
    python3 hardware.py --linux --peripherals --kernel "results/linux-${variant}/Image" \
        --sd-image results/linux-peripherals/source.img --check-io --out "$out" || break
    python3 tools/hc_media.py check "$out/sd-result.img" || break
    python3 tools/hc_vga.py --capture "$out/video.csv" --out "$out/vga" || break
done
python3 tools/hc_startup.py results/peripherals results/features16
python3 tools/hc_startup.py results/lean12 results/minimal12
```

构建目录的 `optimization.json` 将镜像摘要与 Kbuild 实际使用的优化级别关联起来，分别抽查初始化、计时、调度、中断和串口驱动。开启局部优化的 12 Hz 组只在初始化抽查点使用 `-Os`，其他四处为 `-O2`。16 Hz 组五处均为 `-Os`。

#### 仅裁功能的同频实测

两组均在 500 kHz 的 TTL32 引脚仿真中从复位释放计时到第一个 Buildroot Shell 提示符。每行只和本行的基线比较。

| 基线与裁剪档 | 镜像含 CPIO（字节） | 首次 Shell（秒） | 节省（秒） | 耗时缩短 |
|---|---:|---:|---:|---:|
| 常规 16 Hz → `--trim board` | 3,846,904 → 3,718,572 | 1,754.69 → 1,388.09 | 366.60 | 20.89% |
| 精简 12 Hz → 追加 `--trim minimal` | 3,759,620 → 3,704,396 | 903.13 → 890.43 | 12.70 | 1.41% |

两份新镜像均完成串口登录、设备节点检查、SD 卡写入与重挂读回、关机和前 512 个总线事务的独立四态复核。两份 VGA 回放帧都与常规版一致。

建议日常用 `--peripherals --lean --hz 12`。追加深度裁剪后，内核发出启动 `/init` 消息的时间提前了 14.46 秒，从该消息到登录提示仍需 344.84 秒。下一组实验在 12 Hz 精简版上单独对比用户空间启动流程。

### 合并用户空间初始化

推荐保留 `--peripherals --lean --hz 12`，另建一份快速启动镜像。原版 `/init` 通过 Shell 挂载 devtmpfs 和重开控制台，BusyBox 再依次执行 11 条 `sysinit` 命令。单是建立标准输入输出和文件描述符链接就要分别执行四次 `ln`。这块无 MMU 的主板每次加载程序都要花费大量时钟周期。

[早期初始化程序](early_init.c)用一次 RV32 bFLT 程序装载完成挂载、建目录、建立链接和设置主机名，然后用 `execve` 将 PID 1 交给原版 BusyBox init。它保留 getty 重启策略、串口登录、账户文件、Shell 配置和关机动作。原始归档里的根目录已经可写，且没有需要 rcS 启动的服务。此方案只适用于当前锁定的 Buildroot 归档。主机名取自构建时的 `/etc/hostname`，挂载参数对应这份归档的 fstab。自定义启动服务或改动 fstab 时需重新核对初始化程序。

[构建脚本](build_userspace.py)先校验原始内核和 CPIO，再替换归档中的 `/init` 和 `/etc/inittab`。新归档用尾零补齐到原长度，内核及归档外所有字节不变。输出目录里的 `userspace.json` 记录两份镜像摘要和归档范围。`--check` 需要相同工具链，会重新编译并逐字节比对整份镜像。原来的 `build_control.py --check` 仍只接受含原始 CPIO 的基线。

在 `examples/ttl32` 下沿用前文的 `CROSS_COMPILE`、12 Hz 基线和同一空白卡。只需要交叉工具链中的 gcc、ld 与 objcopy，无需重新编译内核。

```sh
python3 linux/build_userspace.py results/linux-lean12 results/linux-quick12
python3 linux/build_userspace.py --check results/linux-lean12 results/linux-quick12
python3 hardware.py --linux --peripherals --kernel results/linux-quick12/Image \
    --sd-image results/linux-peripherals/source.img --check-io --out results/quick12
python3 tools/hc_media.py check results/quick12/sd-result.img
python3 tools/hc_vga.py --capture results/quick12/video.csv --out results/quick12/vga
python3 tools/hc_startup.py results/lean12 results/quick12 > results/quick12/comparison.json
```

#### 同一 12 Hz 内核的冷启动对照

两份镜像均为 3,759,620 字节。在同一 2,866 颗芯片的引脚仿真上，CPU 和 CLINT 均为 500 kHz，内存为 64 MiB。时间从复位释放计算，阶段边界取串口收到相应消息的时刻。

| 阶段 | 原始用户空间 | 合并初始化后 |
|---|---:|---:|
| 复位到内核发出启动 `/init` 消息 | 509.93 秒 | 510.12 秒 |
| `/init` 消息到登录提示 | 343.17 秒 | 43.73 秒 |
| 登录提示到 Shell | 50.02 秒 | 50.00 秒 |
| **复位到 Shell** | **903.13 秒** | **603.85 秒** |
| 首次 Shell 的累计时钟周期 | 451,564,573 | 301,924,215 |

合并初始化后，登录提示前的用户空间阶段缩短 87.26%，完整启动节省 299.28 秒（33.14%）。新镜像的前 510.12 秒约占总耗时的 84.5%，其中首次取指前的内存初始化固定用时 100.66 秒。

两版均通过串口登录、设备节点检查、SD 卡写入及重挂读回、关机和前 512 个总线事务的独立四态复核。VGA 回放帧相同。另一次在登录后检查 `/proc/mounts` 和 `/proc/1/comm`，八个挂载项及其选项一致，PID 1 均为 init。两版的根目录都可写，四条设备链接和所查目录权限一致。
