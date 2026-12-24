# TTL32 · 用 74 系列逻辑仿真一颗 32 位 CPU

[English](#english) · [工程格式与仿真范围](../../docs/digital.md) · [裸机汇编](smoke/smoke.S) · [整机生成器](tools/hc_cpu.py) · [基础网表](hardware/pin-netlist.json) · [基础 BOM](hardware/bom.csv)

TTL32 是一颗单核 RV32 实验 CPU。默认的裸机实验用 74HC 引脚网表执行[原版程序](smoke/smoke.S)。加装并行 NOR 和 64 MiB SRAM 的[扩展板](#linux-扩展板)可从复位开始运行无 MMU Linux 内核，500 kHz 双读口配置搭配 20 Hz 内核已登录 Buildroot，根文件系统保持原样。默认原版 100 Hz 镜像仍未完成启动。Rust 功能仿真可单独运行。

[四层板工程与逐位 LED](stack/README.md)将同一份电路拆成 138 张 100 × 100 mm 四层板，配套 448 个 50 针牛角座。本机从 `results/idc4/optimized/final/ROUTED.md` 查看工程索引、核对表与位号对照表。移动整套工程时请保留共享的 `final/models/`。旧版 PCBCraft 仍可打开 `results/idc4/final`。实物排线、整机供电和时序仍需验证。影片保留旧版 30 张板的装配，启动来自此前的网表运行。

[可选外设扩展](PERIPHERALS.md)提供 32 路 GPIO、SPI 存储卡、I²C、PS/2 键盘和 [VGA 子板](VGA.md)。配套 Linux 驱动和文件系统验收可独立启用。

## 整机引脚仿真

在 CircuitCraft 仓库根目录运行下列命令，只需 Python 3.9+ 标准库。

```sh
python3 examples/ttl32/hardware.py
```

预期输出为 `1715 ICs, 1184 clocks, 63 retired, 87 beats, poweroff, TX='TTL32_OK\n'`。生成的 `examples/ttl32/results/hc/` 包含下列文件。

| 文件 | 用途 |
|---|---|
| `board.json` | 完整引脚网表，含原有 355 片、控制器、硬连线 ROM、RAM、外设和连接器 |
| `bom.csv` | 逻辑芯片、去耦电容、下拉电阻和 J1 的型号、立创编号、封装、数量和位号 |
| `interface.csv` | 原数据通路 67 根控制输入、一级译码 12 根输出对应的驱动芯片、物理脚号与接收端数量 |
| `report.json` | 上电后的实际写入记录、PC、完成指令数、异常、所有有效总线拍、引脚负载和网表摘要 |
| `pins.vcd` | 每次外部时钟或复位变化后稳定的引脚值，横轴为采样序号 |
| `uart.bin` | 从 TX 引脚的起始位、八个数据位和停止位解出的字节 |

```sh
# 独立重放已经生成的网表，不读取程序文件
python3 examples/ttl32/hardware.py --netlist examples/ttl32/results/hc/board.json
# 更换程序会重新生成 ROM 的实际接线。可选 RX 每个 CLK 输入一位
python3 examples/ttl32/hardware.py --image examples/ttl32/smoke/smoke.bin --rx-hex 41 --clocks 5000
# 器件、子电路、整机和接错引脚的回归
python3 -B -m unittest discover -s examples/ttl32/tools -p 'test_hc*.py'
```

自定义镜像写到 `results/hc-custom/`，重放写到 `results/hc-replay/`。可用 `--out` 指定目录。加 `--logic fast` 可用下文的高速器件跑裸机程序，输出目录前缀改为 `ac`。关机返回 0，重启请求、未处理的异常和超时返回非零。超时不会被判断成运行成功。默认自检还会比对原程序的 SHA-256、输出、乘积和全 87 拍传输摘要。

### 谁在驱动电路

[生成器](tools/hc_cpu.py)把状态转移、操作数选择、总线方向和片选连接到实际封装引脚。程序字节在生成阶段编成固定逻辑。运行阶段[测试台](tools/hc_bench.py)只向板外接口送信号。[四态求值器](tools/check74.py)按器件引脚的逻辑、边沿和三态规则传播变化，每次迭代检查总线争用。它不会解释指令、改写内部寄存器或预装 RAM。报告里的寄存器值由写入各行的真实时钟和 D 总线重建，读出时与 RB 比对。

- J1 使用 C2905416，1 至 6 脚依次接 VCC、GND、CLK、RESET_N、TX、GND。带 RX 的网表将第 6 脚接到 RX。供电、时钟与低有效复位来自板外夹具。仿真以理想电源和数字边沿为输入。
- [SN74HC74DR](models/74hc74.json)实现可异步复位的状态位。控制器在 CLK 上升沿切换状态，低半周发出锁存脉冲。74HC574 上电值为未知，复位序列经原写端口清零 x1–x31，x0 硬接零。PC 从 `0x80000000` 开始。
- [乘除电路](tools/hc_muldiv.py)每次用 32 拍迭代。[原子操作](tools/hc_atomic.py)限单主机、自然对齐的 RAM 字。[CSR 与异常](tools/hc_csr.py)覆盖 M/U 切换、直接模式 mtvec、异常返回、定时中断与 WFI。未实现的 CSR 访问触发非法指令。向量为零时锁存未处理异常。
- [存储器](tools/hc_memory.py)接受 1–4096 字节镜像，ROM 向上补至二次幂，最小 128 字节。16 字节 RAM 从 `0x80001000` 开始，由 16 片 74HC574 组成。未写入的字节保持未知。跨字访问先检查两端地址，再分两拍进行。
- UART 数据和状态地址为 `0x10000000`、`0x10000005`。同步 8N1 每 CLK 一位，可选单字节接收。64 位 mtime 每个时钟加一，mtime 和 mtimecmp 地址分别为 `0x1100BFF8` 和 `0x11004000`。向 `0x11100000` 写 `0x5555` 或 `0x7777` 锁存关机或重启请求，板外供电不会自动断开。

### 验收边界

原程序把 2368 写到 `0x80001003`，两拍字节使能为 `1000` 和 `0111`。把第一拍 RAM 的一根 D 输入接地，x30 会读回 2304，程序请求重启且不会发送成功消息。[整机回归](tools/test_hc_cpu.py)也用不同 ROM 检查跳转、原子读改写、串口回环、定时唤醒和异常。

默认网表有 1715 片逻辑芯片、1715 颗去耦电容、96 颗下拉电阻和 J1。时钟、复位与两根高负载指令位使用两级缓冲。最大直接负载为 36 个输入脚。扇出计数不能代替负载和时序分析。器件有型号与引脚定义，公共库审核、库存、板级电源、时钟偏斜、传播延迟、建立保持、三态换向裕量和 PCB 仍需核实。这个小容量配置仅用于裸机。

## Linux 扩展板

从仓库根目录运行。需要 Python 3.9+ 和支持 128 位整数的 C++17 编译器，例如 Apple Clang 或 GCC。可用 `CXX` 指定编译器路径。第一次获取[固定镜像](linux/)需要网络。已有文件只校验，不会重新下载。启动命令可离线运行，不需要编译 Rust CLI。

```sh
python3 examples/ttl32/linux/fetch.py
python3 examples/ttl32/hardware.py --linux --timing-only
python3 examples/ttl32/hardware.py --linux
```

默认采用高速器件与双读口控制器。完整结果在 `results/ac-pipeline-clocked/`，仅时序在 `results/ac-pipeline-timing/`。重放时从引脚网表读取配置，不再传入 `--cpu` 或 `--logic`。重放无需原始镜像，跳过需要该镜像的独立四态对照。

```sh
# 独立重放最终板，输出到 results/ac-pipeline-replay/
python3 examples/ttl32/hardware.py --netlist examples/ttl32/results/ac-pipeline-clocked/board.json
# 重新分析原控制器，保留旧实验的启动输出
python3 examples/ttl32/hardware.py --linux --cpu classic --timing-only
python3 examples/ttl32/hardware.py --linux --logic hc --cpu classic --timing-only
# 检查新版裸机板和九组独立程序，第二条命令还需已构建的 Rust CLI
python3 examples/ttl32/hardware.py --cpu pipeline
python3 examples/ttl32/tools/hc_cross.py --pipeline
```

### 控制器和访存

[控制器生成器](tools/hc_cpu.py)提供三种接线，均使用相同的时序检查。裸机默认使用原版 HC。Linux 模式默认使用 `--cpu pipeline`，也可指定 `--cpu overlap` 复现单读口优化版或 `--cpu classic` 复现原控制器。

| 裸机同一程序 | classic | overlap | pipeline |
|---|---:|---:|---:|
| 从复位到关机的拍数 | 1184 | 682 | 562 |
| 完成指令数 | 63 | 63 | 63 |
| 有效总线传输 | 87 | 87 | 87 |

- [双读口](tools/hc_dual.py)用两组独立的 74HC574 和 74HC138。两份寄存器共用写地址，经独立反相器同时写入。每四行单独接到局部总线，三级 74HC157 选择数据。x0 两侧都固定读零。取指后同一拍完成合法性检查、写地址准备与 A、B、存储源采样，非法指令不产生架构写入。
- 8 片 74HC283 直接计算访存及 JALR 目标地址。普通加载在最后一个读保持周期同时更新目的寄存器和 PC。跨字读取第一拍不写回，原子读改写保留独立写回。
- [计时器](tools/hc_memory.py)将 64 位比较拆成 16 路 4 位减法与分层比较，保留完整的进位和相等判定。SRAM 字节写入和 UART 接收选通先锁存地址译码。CSR 改写使用前一拍保存的值。
- 程序计数器使用独立的 74HC157 选择路径，普通写回与更新 PC 可同时进行。链接指令保留旧 PC，CSR 写入在寄存器写回之后进行。
- 单次访存沿用完整的准备、采样和保持过程，在保持阶段决定是否跨字。换组保留关闭驱动的间隔，写结束先撤使能再切换方向。
- 在指令完成阶段送出已确定的下一条地址。仅在合法存储区且串口不忙、无待处理中断时进入预取，将中断判定和读取重叠。中断恰好到来时丢弃已经锁存的字，保存尚未执行的 PC。没有可跨越存储指令的缓存。LR 保留地址直接取自运算结果。
- 九组独立程序共 2,040 条指令，3,084 次有效传输。相同程序的合计拍数从单读口的 22,019 降至双读口的 17,522，减少 20.4%。每组程序先由独立网表完成执行，再用 Rust 指令执行器交叉核对。
- [双端口穷举](tools/test_hc_dual.py)检查 1024 对读地址。[四态回归](tools/test_hc_pipeline.py)和[预取边界测试](tools/test_hc_prefetch.py)覆盖跨区读写、LR/SC、自修改、WFI、中断前后沿和非法目标。

### R14 高速器件

[换料程序](tools/hc_fast.py)在接好存储器与时钟后，按原位号核对物理脚序，更新器件、封装与逻辑。交付清单见 `bom.csv`，逐位号变更和新增去耦见 `changes.csv`。以下数量对应默认 Linux 网表、全量清零和 8 分频。`changes.csv` 对比同一控制器和分频下的 HC/HCT 用料。

| 原器件 | 新器件 | 立创编号 | 原位替换 | 另增 | 封装变化 |
|---|---|---|---:|---:|---|
| SN74HC08DR | [SN74AC08DR](https://www.ti.com/lit/ds/symlink/sn74ac08.pdf) | C352941 | 242 | 0 | 保持 D0014A |
| SN74HC32DR | [SN74AC32DR](https://www.ti.com/lit/ds/symlink/sn74ac32.pdf) | C352943 | 191 | 0 | 保持 D0014A |
| SN74HCT244DWR | [SN74ACT244PWR](https://www.ti.com/lit/ds/symlink/sn74act244.pdf) | C6930 | 9 | 142 | DW0020A 改为 PW0020A，须使用 TSSOP-20 焊盘 |

AC/ACT 输入电容按每脚 10 pF 估算，走线和焊盘另留 10 pF。新增 142 片 ACT244 分配逻辑、状态和译码信号，使用 1133 路，每路最多 4 个接收脚。时钟低相由同深度时钟树上的四个反相器分组驱动，避免单路重载。所有 AC/ACT 输出在当前估算下均未超过 50 pF。实际输入边沿、寄生参数以及高速切换对供电和串扰的影响仍待验证。

[离线器件表](models/fast74.json)保留 R14 的器件编号、引脚、逻辑、延迟和来源摘要。仿真不需要访问私有库。维护者可在 CircuitCraft 仓库根目录用 `python3 examples/ttl32/tools/hc_fast_catalog.py --library ../pcbcraft-library --check` 对照 R14 发布包、三维包和数字模型。回归逐脚追溯分配树，检查控制、存储器和每个接收端与 HC 对照板等价。

### 板载时钟与时序初筛

[时钟电路](tools/hc_clock.py)使用[实际封装和引脚定义](models/hc_clock.json)。默认版共 2534 片有源器件，每片旁边分配一颗 100 nF 去耦电容。J1.3 接 GND，板外控制只有 RESET_N 和 RX。供电稳定后保持复位至少 5 ms，释放时须避开晶振上升沿。仿真从晶振已稳定、分频级已清零的状态开始。

| 器件 | 数量 | 连接 |
|---|---:|---|
| [扬兴 OH2EL89CFI-111YLC-4M](https://item.szlcsc.com/44509783.html) · C42448900 | 1 | 5 V、4 MHz 有源晶振，OE 接 VCC，OUT 只接第一级 CLK |
| [SN74HC74DR](https://www.ti.com/lit/ds/symlink/sn74hc74.pdf) · C6762 | 2 | 3 级 /Q 反馈至 D，Q 驱动下一级，合计 8 分频 |
| SN74ACT244PWR · C6930 | 9 | 两组 /OE 接地，按 3、11、42 个通道分三层驱动 165 个输入脚，每路不超过 4 个负载 |

[时序分析](tools/hc_sta.py)在 52 个独热状态下分别检查两个半周期。沿实际引脚追踪组合逻辑、时钟与存储器通路，检查建立时间、脉宽、片选与写入，并列出无法证明的保持时间、异步控制和总线高阻切换。器件表见 [74HC](models/timing74.json)、[补充的逻辑和存储器](models/timing_hc_extra.json)及[负载估算](tools/hc_load.py)。4.5 V、0–70 °C，连线按每段 2 ns 预留，时钟按 ±30 ppm 考虑，选频预留 20%。以上是设计假设。

分析器从状态触发器的 D 输入推导前驱。在全部可能前驱及当前状态都不变的状态 Q 端，本次上升沿没有新数据。其余输入按未知处理，只有能沿常开缓冲、反相器及 AND/OR 证明某控制输入持续阻断时才排除相应数据弧。上个半周期不可能出现发射沿的路径仍按一个周期检查。若状态推导失败则保留原上界。门控、脉宽、保持和三态交接检查仍然独立。`timing.json` 包含原始结构结果 `structural`、状态前驱、可用发射沿及逐端点路径。

| 同一块 500 kHz 网表 | 原结构初筛 | 状态与发射沿复核 |
|---|---:|---:|
| 最长路径折算周期 | 3011 ns | 1568 ns |
| 负余量端点 | 1241 | 0 |
| 最长路径余量 | −505.53 ns | +215.97 ns |

限制路径是第二拍写入前的 SRAM 地址 A18。余量按最快晶振计算，未先扣除预留。2 MHz 和 1 MHz 分别有 8,684 和 5,691 个负余量端点。保留 20% 选频余量后，4 MHz 晶振选择 8 分频。逐档结果见 `timing.md`，路径见 `paths.csv`。同一算法复核上一版单读口网表在 500 kHz 仍有 43 个负余量端点。

**实物频率待验证。** 9,952 条网中，606 条超过已收录的最大负载表，包括 128 条 SRAM 数据网。2,865 个端点的保持时间尚未证明。时序初筛用最重一档延迟估算超范围路径。晶振到首级的连线和焊盘预留 5 pF。仍需复核实际布线、控制信号在换态时的毛刺、三态交接、功耗与偏斜。

### 500 kHz 启动结果

原始镜像和设备树先校验散列。仅在[设备树副本](tools/hc_dtb.py)中把 `timebase-frequency` 设为 500000、串口参考频率设为 8000000、早期控制台波特率设为 500000。mtime 每个 CPU 周期递增一次，无额外预分频。默认上限 18 亿个 CPU 周期，折合 1 小时仿真时间，可用 `--clocks` 调整。

- 250 kHz 单读口对照停在 `Mountpoint-cache` 之后。500 kHz 双读口板已打印 `devtmpfs`、`clocksource: jiffies` 和 `futex`。原版 100 Hz 内核未进入 Buildroot。18 亿拍内共执行 311,023,049 条指令，完成 432,874,832 次有效传输。64 MiB 交接验证通过，未写先读为 0，四态对照通过 512 次传输。
- 从首条取指到第一次定时中断，单读口板用时 95.54 秒，双读口板用时 34.79 秒。这是按各自板载时钟折算的时间。
- 在第 2,864 次定时中断内观测到重复补算周期节拍。第 1.33 亿至 1.34 亿拍的被动指令采样中，`0x80053138` 的 64 个相邻间隔平均 15,554 拍。每次请求的截止时间增加 10 ms，只够执行 5,000 拍。继续增加仿真时长无法消除这个差距。
- `report.json` 中的 `prefetches` 记录物理预取次数，`discarded_prefetches` 记录被中断取消的次数。有效总线对照不含取消的取指。`irq_windows` 从进入定时异常到观测到对应的 MRET 退休累计周期，单列未结束的窗口，包含嵌套异常。`uart_clocks` 记录接收欢迎行、登录提示、首次 Shell 提示和通过校验时的 CPU 周期，0 表示尚未观察到。全部统计仅用于观察。
- 可用 `--linux --kernel /path/to/Image` 测试另行编译的 RV32IMA 无 MMU 内核。传入的文件是平坦镜像，入口位于 `0x80000000`，须容纳于 NOR 前 4080 KiB。仍校验固定设备树，报告单列来源及镜像 SHA-256。默认输出目录附带镜像摘要，原始实验保留。参见[低频内核构建与验证](linux/README.md#低频处理器上的-linux-对照实验)。

### 20 Hz 内核的 Buildroot 验收

按[构建步骤](linux/README.md#低频处理器上的-linux-对照实验)准备镜像后，在 CircuitCraft 根目录执行下列命令。默认启动命令仍保留 100 Hz 原版作为对照。

```sh
python3 examples/ttl32/linux/build_control.py --check examples/ttl32/results/linux-hz20
python3 examples/ttl32/hardware.py --linux --kernel examples/ttl32/results/linux-hz20/Image --out examples/ttl32/results/ac-pipeline-hz20
```

两次启动使用相同的 2,534 片器件、接线、8 分频、设备树和 500 kHz 时基。网表仅 NOR 中的内核内容、长度和摘要不同。对照内核为 Linux 6.1.14，启用原 Buildroot 的 RV32 无 MMU 补丁。周期节拍从 10 ms 调为 50 ms，代价是调度与部分超时的分辨率降低。原始 CPIO 和系统调用表的可用槽位一致。使用相同工具链独立重编得到完全相同的镜像，SHA-256 为 `8f9e9656cabba86659deaa20894b4fa5e85983b4e3fca8ee7d251d06044e8733`。

| 观测位置 | 复位释放后的累计周期 | 按板载时钟折算 |
|---|---:|---:|
| 首次取指 | 50,331,750 | 1 分 40.7 秒 |
| Buildroot 登录提示 | 1,044,437,835 | 34 分 48.9 秒 |
| 首次 Shell 提示 | 1,136,826,999 | 37 分 53.7 秒 |
| 串口自检通过 | 1,297,584,290 | 43 分 15.2 秒 |
| 正常请求关机 | 1,327,231,105 | 44 分 14.5 秒 |

`results/ac-pipeline-hz20/report.json` 显示 `passed=true`。共执行 222,208,108 条指令、320,215,176 次有效总线传输，观测到 49,525 次定时中断。64 MiB SRAM 的交接内容和写入标记均通过检查，未写先读为 0。独立四态对照的 512 次传输中有 397 次取指。`uart.log` 中的用户态会话报告 `rv32ima`、无 MMU、`MemTotal` 为 62,848 kB。算术结果为 2368，文件写入并读回 `HC32`，最后返回 `TTL32_LINUX_OK` 和 `reboot: Power down`。本次仿真的主机求值耗时约 230 秒，不含构建和独立四态复核。

### 存储与启动

| [物理器件](models/hc_storage.json) | 数量 | 电路作用 |
|---|---:|---|
| [AS6C4008-55STIN](https://www.alliancememory.com/wp-content/uploads/AS6C4008.pdf) · C1349756 | 128 | 每片 512 KiB，4 片并成 32 位，32 组覆盖 `0x80000000–0x83FFFFFF` |
| [SST39SF040-70-4C-WHE](https://ww1.microchip.com/downloads/en/DeviceDoc/20005022C.pdf) · C633800 | 8 | 2 组各 4 条字节通道，共 4 MiB 并行 NOR，板上 /WE 接高电平 |
| [SN74HCT245DWR](https://www.ti.com/lit/ds/symlink/sn74hct245.pdf) · C132267 | 20 | 接收存储器的 TTL 电平输出，隔离各组数据总线 |

1. 只有 NOR 带有预烧录数据。低地址放原始 Image，最后 16 KiB 存放设备树。每个器件的内容单独保存在 `nor/U*.bin`。网表也包含这些字节，请将其和原始镜像一起留在忽略目录。
2. 上电清零寄存器后，[硬件装载电路](tools/hc_backplane.py)用 24 位字地址计数器依次选择全部 16,777,216 个字。每个字经过写入与保持阶段，/WE 结束沿由实际芯片引脚采样。设备树映射到 `0x83FFC000`，不在 SRAM 的低端保留副本。其余空白区由总线写零。写期间复位会先撤销 /WE，读操作在换组前释放输出。
3. 控制器将设备树地址送到 x11 的写端口。x10 保持 0，符合 [RISC-V Linux 启动约定](https://docs.kernel.org/arch/riscv/boot.html)。CPU 从 SRAM 的 `0x80000000` 取第一条指令。测试夹具没有改写 PC、寄存器或 SRAM 的入口。
4. J1 第 6 脚连接 RX。J2 第 1–6 脚依次为 GND、RX_READY、TX_BUSY、POWER_OFF、REBOOT、FAULT。[串口夹具](tools/hc_console.hpp)只通过发收引脚和接收缓冲状态与来宾交互。它等候 Buildroot 登录提示，逐字节发送命令，检查内核版本、指令集、内存、算术和临时文件读写，并请求关机。此免密测试镜像仅用于隔离仿真。

### 启动结果如何核对

在所选输出目录的 `report.json` 中查看 `passed`、`handoff.all_written`、`unwritten_reads` 和 `four_state.beats`。通过时前两项为真，未初始化读取数为 0，启动对照为 512 次传输。串口日志应有 `Welcome to Buildroot`、`rv32ima`、`mmu` 为 `none`、算术输出 `2368`、文件读回 `HC32`、独立一行 `TTL32_LINUX_OK` 和关机请求。

原版设备树的机型字符串含 `qemu`，会原样出现在启动日志中。上述命令不运行 QEMU。64 MiB 对应 65,536 KiB，最高 16 KiB 留给设备树，内核报告 65,520 KiB 的地址区间。扣除内核驻留和保留空间后，此前外部时钟对照实验的 `/proc/meminfo` 报告 `MemTotal` 为 62,836 kB。

### 验证与局限

- [网表编译器](tools/hc_compile.py)从器件引脚提取门、寄存器、三态条件和片选。按单热状态化简组合逻辑，编译为[本机求值器](tools/hc_native.cpp)。每半周期计算稳定逻辑值，再按引脚边沿同时更新触发器。所有状态转移来自 D 引脚。它不调用 RV32 指令执行器，不跳过 WFI 时钟，也不回放预先算好的总线活动。
- 长时间运行使用二值逻辑。存储器按型号实现引脚读写与存储单元，每个字节另有写入标记。首次取指时记录 128 片 SRAM 的只读快照，退出后检查所有地址均已写入、总计 67,108,864 个字节、镜像和设备树完整且其他字节为零。未写入就读取会导致验收失败。`report.json` 保留摘要与统计，快照随临时目录清除。
- `trace.csv` 的列依次是对齐地址、字节使能、数据、取指标志、写标志。`--linux` 另用 Python 四态求值器对照前 512 次传输。这个短测保留相同的控制器、器件系列和时钟，只需内核最前 512 字节和设备树，单独接线的计数器跳过空白区。完整 Linux 网表会遍历并初始化全部 SRAM。
- 此处验证数字功能。存储器内部没有展开到晶体管级，二值运行也不验证传播延迟或毛刺。UART 每 CLK 一位，支持轮询和分频寄存器访问。本机求值器在核对晶振、分频链和缓冲树的实际接线后按 CPU 边沿求值。四态对照逐个翻转晶振，检查每次分频输出的边沿位置。关机仅锁存请求。

## Rust 功能仿真与旁路比对

在 CircuitCraft 仓库根目录，用 Rust 1.88 或更新版本构建。首次构建需要获取 Cargo 依赖。编译完成后，下面的自检完全离线，随附的 [110 字节程序](smoke/)不需要交叉编译器、外部模拟器或私有器件库。

```sh
cargo build --release --locked
target/release/circuitcraft rv32 examples/ttl32/smoke.json > target/ttl32.json
```

打开 `target/ttl32.json`，确认 `passed` 为真、串口输出 `TTL32_OK`、`registers[28]` 为 2368。查看 `trace` 的第 8、9 拍。写入地址 `0x80001003` 时先使能字节通道 `1000`，再使能下一字的 `0111`。读回时重复这两个通道组合。整个程序执行 63 条指令，发生 87 拍传输。

## 综合回归

使用 Python 3.9+ 标准库。按需运行下列命令。若使用自定义构建目录，可在命令后加 `--cli /path/to/circuitcraft`。

```sh
python3 examples/ttl32/run.py
python3 examples/ttl32/tools/hc_cross.py
python3 examples/ttl32/run.py --linux
```

- `run.py` 先独立跑完整机网表，再和 Rust 参考结果比对全部总线拍、PC、寄存器、指令数、串口和关机状态。随后离线校验两份网表和 BOM，执行 14,068 项裸机比对、12,840 项四态 ALU 检查、1,024 对寄存器读写和 16,384 种一级译码转换。脚本还会改错预期值，并给 10 份接错引脚的网表重新计算摘要，验证仿真器能发现接线错误。
- `tools/hc_cross.py` 用九份独立镜像对照两条路径。异常用例要求硬件在片选前拒绝对地址 32 的写入，另记录 Rust 参考路径中该笔失败请求。有效传输逐拍对照。结果见 `results/hc/cross.json`。
- `--linux` 包含上述检查，还会按需获取[固定版本的镜像和设备树](linux/)并校验 SHA-256。内核与设备树单独获取。串口自动登录仅用于隔离的仿真环境。
- 结果写入 `examples/ttl32/results/`。先看本次运行的 `summary.json`，再查看 `bare/vectors.tsv` 和 `pins.vcd`。Linux 实验另有 `uart.log`、`boot74.md` 和 `bus.vcd`。引脚波形按四态求值的迭代次数排列，总线波形按采样序号排列。两者都不能用来测量物理延迟。

| 工程 | 验证内容 | 预期结果 |
|---|---|---|
| [smoke.json](smoke.json) | 乘法、跨字读写、UART 和关机 | `TTL32_OK`，跨字 2 次 |
| [linux.json](linux.json) | 使用真值表计算 ALU | 53,929,405 条指令，202 次中断 |
| [linux-pins.json](linux-pins.json) | 使用网表计算 ALU，与真值表运行逐项比较 | 相同的寄存器、串口、RAM 及 80,932,345 拍总线摘要 |
| [timer-stress.json](timer-stress.json) | 虚拟定时器每个执行机会推进 1 µs | 75,157,321 条指令，7,038 次中断 |

[Linux 回归基线](linux/expected.json)记录固定输入的指令数、中断数和摘要。两种 ALU 共享 CPU 控制模型。[独立四态测试台](tools/boot74.py)先从镜像开始执行，再比较启动前 397 条指令产生的 512 个连续总线拍。这个 Linux 窗口仍由测试台生成控制信号。

## Rust 参考路径的电路范围

[九种 74HC 器件](models/74xx.json)共 355 片，149 片用于 ALU 和结果选择，201 片用于寄存器、锁存、总线等，另有 5 片用于[一级译码](hardware/decode.json)。模型以器件引脚、[逻辑真值表](models/logic74.json)和[时序参数](models/timing74.json)描述。用 `python3 examples/ttl32/tools/pins74.py --check` 可复核网表和 BOM。

完整启动时，CircuitCraft 对指定网表的 ALU 逐门求值，按接线生成行选择和一级译码表。寄存器传送、控制时序、CSR、64 MiB RAM、定时器和串口使用行为模型。BOM 仅包含这两份网表的器件。静态估算中，最长写回路径需要 674 ns，在 2 MHz 下单周期余量为 −174 ns。走线、负载、保持时间和电源完整性仍待验证。详见运行生成的 `results/timing.md`。

## English

Run `python3 examples/ttl32/hardware.py` from the repository root with Python 3.9+. The standalone board boots the original 110-byte program from wired logic, with 16 bytes of uninitialized scratch RAM. Only clock and reset are supplied. The default build uses 1715 logic packages and completes 63 instructions in 1184 clocks. Find the board, BOM, pin waveform, decoded TX bytes and report under `examples/ttl32/results/hc/`. The package simulation checks four-state logic and bus contention. Timing, power and PCB signoff remain open. For the parallel-memory board, run `python3 examples/ttl32/linux/fetch.py` once and then `python3 examples/ttl32/hardware.py --linux`. A C++17 compiler with 128-bit integer support compiles the package graph. The Linux board uses R14 AC/ACT logic, dual register reads and overlapped load writeback. Select `--cpu overlap` for the single-read version or `--cpu classic` for the original controller. The state-aware timing screen retains structural results for comparison. The 4 MHz oscillator is divided by eight. At 500 kHz the pinned 100 Hz guest reaches futex initialization and then falls behind in the periodic timer handler. A separately compiled 20 Hz Linux 6.1.14 kernel reaches a Buildroot shell with the same initramfs, board and 500 kHz CLINT. See the [build and verification procedure](linux/README.md#低频处理器上的-linux-对照实验). See `results/ac-pipeline-clocked/report.json`, `timer.csv`, `uart.log` and `timing.md`. Add `--timing-only` to screen maximum delays and loads without running the kernel. Physical timing remains unverified. The long run uses settled binary logic. A separate four-state run checks the first 512 transfers. The Rust functional path below remains independent.

TTL32 models a single RV32IMA hart with a shared 32-bit bus. Run the commands above from the repository root with Rust 1.88+ and Python 3.9+. After the build, the [bundled smoke test](smoke/) and the default Python suite work offline. Inspect beats 8 and 9 in `target/ttl32.json` for the split store of 2368 to `0x80001003`. The program prints `TTL32_OK` and powers off.

Run `python3 examples/ttl32/run.py --linux` to download missing [pinned inputs](linux/) and boot Linux 6.1.14 without an MMU. The runner compares the truth-table and wired ALUs, checks the [regression digests](linux/expected.json), and repeats the boot with more frequent timer interrupts. See `examples/ttl32/results/summary.json` for the latest run and `uart.log` for the guest session.

The full boot uses a functional control, register transfer, RAM and peripheral model. A separate four-state testbench exercises 355 packages for the first 397 instructions and checks 512 consecutive bus beats. The BOM covers the modeled circuits only. See `results/timing.md` for the 674 ns writeback estimate and remaining physical checks. The VCD axes use delta steps or sample indices, with no mapping to wall-clock time.
