# TTL32 外设扩展

在 64 MiB 版的 AC/ACT 双读口主板上加 `--peripherals`。不加此选项时，原来的硬件、内核和串口测试保持独立。CPU 仍从并行 NOR 启动，默认 Linux 根文件系统取自原始 Buildroot CPIO。SD 卡用来存放掉电后要保留的文件。

## 复现

下方命令复现 16 Hz 常规版本。需要更快进入 Shell 时，参考[精简内核及启动对照](linux/README.md#串口主板精简内核)，使用 `--peripherals --lean`。精简版保留整卡 FAT 和 MBR，使用 GPT 卡时请选择常规版本。12 Hz 精简版可再用[合并用户空间初始化](linux/README.md#合并用户空间初始化)将冷启动到 Shell 的仿真耗时从 15 分 03 秒缩短到 10 分 04 秒。

在 `examples/ttl32` 目录执行。先按[内核构建说明](linux/README.md#低频处理器上的-linux-对照实验)准备已校验的原始镜像、三个输入文件和交叉工具链。构建和创建空卡分别要求新目录和新文件。已有产物可从对应的校验步骤开始。

```sh
python3 linux/build_control.py --hz 16 --peripherals --from-dir /path/to/inputs results/linux-peripherals
python3 linux/build_control.py --check --hz 16 --peripherals results/linux-peripherals
python3 tools/hc_media.py create results/linux-peripherals/source.img

python3 hardware.py --linux --peripherals --kernel results/linux-peripherals/Image \
  --sd-image results/linux-peripherals/source.img --check-io --clocks 3200000000 \
  --out results/peripherals

python3 tools/hc_media.py check results/peripherals/sd-result.img
python3 tools/hc_vga.py --capture results/peripherals/video.csv --out results/peripherals/vga
```

- `--sd-image` 接受裸扇区文件。测试夹具只打开工作副本进行写入，运行结束在输出目录保存 `sd-result.img`。下次启动可以把它当输入，改用另一个输出目录。无卡时 MISO 保持高电平。
- `--check-io` 会通过串口让客机检查四个字符设备，挂载 `/dev/ttlsd` 上的 FAT 卷，在副本上写入或覆盖 `CARD.TXT`，卸载、重新挂载、读回并再次卸载。原有的 Linux 登录、算术、临时文件、关机检查仍会继续。用空卡执行最容易排除旧数据的影响。
- `hc_media.py check` 在宿主端只读解析示例的 FAT16 卷，检查两份 FAT、根目录、文件簇链及文件里的 `TTL32SD`。不会在宿主上挂载文件系统。示例是 16 MiB 的小型测试介质，使用 SDHC 扇区寻址协议，没有分区表。
- `--ps2-hex "1c f0 1c" --ps2-at 100` 从 CPU 首次取指后 100 拍起，按 Set 2 发送 A 键的按下、释放。输入来自键盘的 CLK 和 DATA 引脚，线时钟约 12.5 kHz。此选项不向 shell 发送字符。
- `--timing-only` 只做主板时序检查，使用时去掉外设刺激和 `--check-io`。重放已生成的主板可用 `--netlist results/peripherals/board.json` 替代 `--linux --peripherals --kernel ...`。

## 时基选择

同一套外设网表、晶振和启动文件下，20 Hz 内核显示登录提示并收到了用户名，但在取得 shell 之前触发了 60 秒登录超时。外设版本采用 16 Hz 调度节拍，每个节拍为 31,250 个 CPU 周期。CLINT 仍每个周期递增，串口、外设计时和登录超时不变。

内核在切到 CLINT 前短暂使用 jiffies 时钟源。原固定点配置在 16 Hz 下将 62,500,000 ns 左移 6 位，若上调 11% 会超过 32 位无符号数范围。构建脚本将低于 17 Hz 的档位改用 5 位小数，对应换算结果仍为 62,500,000 ns。校验脚本从镜像里的 `clocksource_jiffies` 读取乘数和移位值，检查换算精度及调整余量。

## 参考运行结果

使用上述 16 Hz 内核和空卡，复位后第 877,346,624 拍进入 shell，按 500 kHz 折算约 29 分 15 秒。整轮用时 1,299,002,674 拍，退休 217,305,742 条指令，定时中断 38,800 次。中断入口到返回之间合计占 62.07% 的周期。20 Hz 超时对照占 78.32%，两轮的终点及运行负载不同。

- 全部 64 MiB SRAM 完成初始化，读未写入字节 0 次。独立四态仿真的前 512 个总线事务与编译后的网表一致。
- 客机确认四个字符设备，SPI 卡报告 32,768 个扇区。VFAT 两次挂载及卸载成功，重新挂载读回 `TTL32SD`，关机后检查确认 `CARD.TXT` 连同换行共 8 字节。
- VGA 子板从主板写脉冲还原 4,800 个不同位置，完整扫描 52,500 拍，输出符合预期。GPIO 输入输出、I²C 应答和拉伸、PS/2 键码和异常帧在引脚测试中另行检查。Linux 会话验证了对应设备节点，未连接实体从机或键盘。

## 寄存器和 Linux 接口

[地址译码](tools/hc_io.py)只允许按 4 字节对齐的 32 位访问。无效方向、空洞或错误宽度产生访问异常。寄存器按下表的字节偏移排列，未列出的偏移保留。

| 模块和基址 | +0 | +4 | +8 | Linux |
|---|---|---|---|---|
| [GPIO](tools/hc_io.py) `0x12000000` | 读引脚，两级采样 | 读写输出锁存 | 读写方向，1 为输出 | `/dev/gpiochip0`，32 路 |
| [SPI](tools/hc_spi.py) `0x12000100` | 写发送、读上次接收，低 8 位 | 读忙标志 | 读写 CS_N | [卡驱动](tools/hc_sd.h)独占，`/dev/ttlsd` |
| [I²C](tools/hc_i2c.py) `0x12000200` | 读写开漏命令，位 0 为 SCL，位 1 为 SDA，1 为释放 | 读两路回采 | — | `/dev/i2c-0`，i2c-algo-bit |
| [PS/2](tools/hc_ps2.py) `0x12000300` | 读出并弹出最早的扫描码 | 读位 0 有数据、位 1 帧错、位 2 溢出 | 写任意值清错 | `/dev/input/event0`，evdev |
| [VGA](VGA.md) `0x12000400` | 读写位置和 RGB111 暂存 | 写任意值提交 | 读写显示使能 | `/dev/fb0`，80 × 60，1 字节/色块 |

[板级驱动](linux/ttl32_board.c)和[输入驱动](linux/ttl32_inputs.c)作为内置驱动按固定地址注册。仅在扩展网表上使用这个内核。普通版设备树不需要加入虚拟控制器。

- GPIO 每路独立三态输出，复位时为输入，10 kΩ 下拉。切换方向前先写好电平。未实现 GPIO 中断。
- SPI 模式 0，MSB 先行，500 kHz CPU 对应 250 kHz SCK。忙时禁止切换片选或启动新字节。驱动识别高容量扇区寻址卡，按 512 字节读写，检查 CRC 和忙状态。启动时探测，不支持热插拔或通用 spidev。
- I²C 能回读从机应答和时钟拉伸。整机快速运行时外接总线空闲，开漏、应答和拉伸另用四态仿真测试。PS/2 只接收，有奇校验、超时、8 字节 FIFO 和溢出检测。用户打开输入设备后轮询，16 Hz 内核每个节拍 62.5 ms，大量连续输入可能溢出。
- 显示驱动开机写满 4,800 个色块。帧缓冲支持 read/write，读取来自内存副本，写入时暂时消隐。无 mmap，终端仍走串口。独立子板保留写入次序，压缩闲置间隔，扫描最后一幅图并逐点比对。没有对两板的时钟相位做协同仿真。

## 接线与验证范围

J3–J18 使用同一款 1×6 排针，1 脚为 VCC，2 脚为 GND。以下顺序为 3 至 6 脚。

| 排针 | 信号顺序 |
|---|---|
| J3–J10 | GPIO0–31，每组 4 位，低位在前 |
| J11 | SD_CS_N、SPI_SCK、SPI_MOSI、SPI_MISO |
| J12 | SCL_OD、SCL_IN、SDA_OD、SDA_IN |
| J13 | PS2_CLK、PS2_DATA、GND、GND |
| J14–J17 | VGA_P0–15，每组 4 位，低位在前 |
| J18 | VGA_WR、VGA_EN、GND、GND |

主板为 5 V 逻辑。SD 卡需另配 3.3 V 供电和电平转换。I²C 在连接器外将每路 OD 和 IN 短接，配合适的上拉及必要的双向电平转换。PS/2 时钟和数据需要外部上拉。[VGA 子板](VGA.md)需要独立扫描时钟和模拟输出电路。板外电气接口没有计入主板网表。

主板的 2,866 个 IC 和视频子板的 68 个 IC 分别生成网表。主板 4 MHz 晶振八分频，CPU 和 mtime 都是 500 kHz。最长路径折算周期 1,568 ns，初筛负余量端点为 0。仍有 633 条网超过延迟表最大测试负载，保持时间、布线、驱动能力、外设电平和跨时钟时序需要实板设计复核。

`report.json` 记录启动、串口验收、时钟、输入输出摘要和四态对照。`uart.log` 是实际 TX 输出。`video.csv` 记录主板的写入与使能边沿，独立扫描结果见 `results/peripherals/vga/frame.png` 和 `raster.csv`。卡文件和键盘刺激仅连接在板外引脚上，未给 CPU 注入读取结果。

```sh
python3 -m unittest discover -s tools -p 'test_hc*.py'
```
