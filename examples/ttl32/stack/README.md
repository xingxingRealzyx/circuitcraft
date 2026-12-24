# TTL32 单灯逐位显示与 50 芯 IDC 版本

## 四层版 · 138 张

本机优先打开 `results/idc4/optimized/final/ROUTED.md`，或在解压后的 `TTL32-IDC-4L-optimized` 目录执行 `pcb project open --path final/B43`。工程清单仍为 `project.json`。共享模型在 `final/models/`，请整体解压并保留相对位置。需要支持原生图纸 v2 的 PCBCraft。第一次打开会按原参数重铺并核对铜面，后续可使用本机缓存。独立转交一张图纸时用“另存为”。本机工程含私有库快照，不随仓库发布。

旧版 PCBCraft 可打开 `results/idc4/final` 下的完整 v1 工程。两版使用相同的原理图、PCB 和规则。原始验收报告绑定 v1 文件摘要，`optimized/final/storage-audit.json` 记录原始、存储和回读内容的对应关系。

| 板号 | 分区 |
|---|---|
| B01 | 接口排针 |
| B02–B17 | SRAM 与本地数据总线 |
| B18–B33 | 寄存器文件 |
| B34–B43 | DB、ADDR、CTRL、IR、A、D、RB、B、RB2、PC 指示及周边逻辑 |
| B44–B75 | x0 至 x31 指示及周边逻辑 |
| B76–B138 | 运算、控制和其余逻辑 |

- 旧版器件的位号、型号和分区保留，用 `results/idc4/part-map.csv` 查询新旧板号和新位置。共 9,788 个原件，另配 448 个 50 针牛角座。每组 32 个 LED 保持同板。
- 100 × 100 × 1.6 mm。F.Cu 和 B.Cu 走信号并铺地，In1.Cu 铺 GND，In2.Cu 铺 VCC。信号线宽 0.175 mm，电源与地引线宽 0.25 mm，异网最小间距 0.15 mm。仅用外径 0.45 mm、孔径 0.20 mm 的通孔过孔。
- `connected` 存放冻结计划和布线前工程，`routed` 存放走线和过孔，`final` 存放原生铺铜并重开后的成品工程。每张板重开检查 DRC、连通性和引脚，另从实际铜三角形核对内层连续性、焊环接触、外层地覆盖与过孔缝合。整批核验还对照源网表、全套灯位和 IDC 接点。
- `assembly.csv` 列出 10 组安装位置，组内板距 32 mm。按 `interconnect/wiremap.csv`、`joints.csv` 和 `jumpers.csv` 分线。原线槽的直段容量不足，`raceway-options.csv` 估算并联线槽的截面。排线弯折、接点体积、实际线长、接插件应力与电源分配尚未验证。计划保留 DRAFT，未做仿真、装机验证或生产放行，影片保留旧版。

### 复现四层版

在 `examples/ttl32` 下运行。沿用 `results/led-quick12` 的原始电路和灯位、`results/idc/layout.json` 的旧版对照及 `results/idc/connected/models.json` 的 R17 快照。保持本机已安装的 PCBCraft 库版本一致。分配接点使用 NumPy 2.0.2 和 SciPy 1.13.1，其余脚本使用 Python 3.12。以空的 `results/idc4` 开始，已有结果时仅执行审核或从同一冻结工程续跑。

```sh
export PCB=../../../pcbcraft/target/release/pcb
python3.12 -B stack/four_layout.py
python3 -B stack/four_idc.py
python3.12 -B stack/four_raceways.py
python3.12 -B stack/pcbcraft.py --layout results/idc4/layout.json --links results/idc4/interconnect --out results/idc4/connected --require-four-layers --jobs 2
python3.12 -B stack/native_audit.py --root results/idc4
clang++ -std=c++17 -O3 stack/four_route.cpp -o results/idc4/four-router
python3.12 -B stack/four_build.py --router results/idc4/four-router --jobs 3 --pours 2
python3.12 -B stack/check_routes.py --root results/idc4 --four --strict
python3.12 -B stack/four_open.py
python3.12 -B stack/package_four.py
python3.12 -B -m unittest stack/*_test.py
```

`four_build.py` 可在命令末尾指定板号，已完成的同版输入按摘要校验后跳过。搜索时允许拆线重走，在冲突点累计代价。固定短线按物理端点识别。只有信号全部连通且本机 PCBCraft 保存重开后检查通过，工程才会移入 `final`。若要与铺铜并行审核，可在 `check_routes.py` 加 `--wait 2400` 等待发布。缺件、缺板、开路、规则变化、摘要不符或残留诊断均阻止打包。

### 共享模型和迁移核对

在完整 v1 工程和原 ZIP 验收通过后执行下列步骤。目标 `results/idc4/optimized/final` 应为新目录。普通单工程由 PCBCraft 保存时自动共享快照，批量迁移示例另将同级工程合用的模型放入同一目录。

```sh
mkdir -p results/idc4/optimized
cargo run --release --manifest-path ../../../pcbcraft/Cargo.toml -p pcb-session --example resave_collection -- results/idc4/final results/idc4/optimized/final 2
python3.12 -B stack/package_optimized.py
```

迁移先逐张比对原生回读内容。重新打包复核两套图纸、共享模型与原验收资料的 SHA-256，交付普通 ZIP。旧工程和影片原样保留。

## 归档 · 30 张多层版

30 张 100 × 100 × 1.6 mm 单板分成两摞，每摞 15 张，中心距 32 mm。共用 217 个立贴简牛座。完整布线版从 `results/idc/final/B01/project.json` 进入，其他板按编号打开。工程含私有库快照，仅限本机。实物线束、整机供电、时序和板厂叠层仍需验证。

### 旧版工程文件

- [接口与装配](idc.md)说明星坤板端、压线头、排线、红边和分线端。每根排线在一端压入母头，另一端分线接合。不能按相邻两板的同号针直接对插。
- [原生工程](pcbcraft.md)说明正式库、封装朝向和引脚核对。`connected` 是共同的未布线输入。信号线和电源引出在 `breakout`，重铺电源地、保存和重开复核的工程在 `final`。
- `final/route-audit.json` 汇总逐板 DRC、原理图与焊盘比对、电源焊环接触、LED 和跨板端点。逐项见同目录中的 `route-*.csv`。本机包 `results/idc/TTL32-IDC-routed.zip` 附工程、接线表与校验清单。
- 旧版四层走线保留在 `routed` 和 `poured`。同级的 `REVIEW.md`、`open.csv`、`TTL32-IDC.zip` 和 `results/idc-film/TTL32-74.mp4` 对应旧版，不能用来检查新版铜线。

## 指示灯

`hardware.py --leds` 在 AC/ACT 双读口配置中加入 42 组 32 位硬件观测点。PC、IR、A、B、ADDR、DB、D、RB、RB2 与 CTRL 占十组，x0 至 x31 占其余三十二组。每一位有独立 KT-0603R 和 10 kΩ 电阻，x0 的信号接地。通用寄存器的显示镜像用 74HC574 锁存，其余观测点用缓冲器隔离。灯按输出高电平点亮。500 kHz 下肉眼能看到的是时间平均亮度。影片按时钟顺序放慢展示稀疏的引脚采样。

`results/led-quick12/led-map.csv` 给出每一位的来源、输出、限流电阻、LED 和阳极网。交付核对会读取原生连通图，分别检查缓冲或锁存输出到电阻、电阻到 LED、LED 回地。它不代替对缓冲器输入、写时钟、电源完整性和实际亮度的验证。

## 根据已有运行记录重建旧版

在 `examples/ttl32` 下，使用空的工程输出目录和已有的 `results/led-quick12`。本次分板用 Python 3.12、PyMetis 2025.2.2、Apple Clang 和 C++17。编辑后的板子应另外保存，避免生成过程覆盖。

```sh
export PCB=../../../pcbcraft/target/release/pcb
mkdir -p results/idc
clang++ -std=c++17 -O3 stack/split.cpp -o results/idc/split
python3 stack/repartition.py --cards 30 --seed 171 --pitch 32
python3 stack/idc.py
python3 stack/pcbcraft.py --layout results/idc/layout.json --links results/idc/interconnect --out results/idc/connected --jobs 2
python3 stack/idc_clearance.py
clang++ -std=c++17 -O3 stack/multilayer.cpp -o results/idc/multilayer
python3 stack/multilayer.py --router results/idc/multilayer --layers 14 --jobs 2 B01 B12 B14
python3 stack/multilayer.py --router results/idc/multilayer --layers 18 --jobs 2 B07 B15 B16 B17 B18 B19 B20 B23 B27 B29
python3 stack/multilayer.py --router results/idc/multilayer --layers 20 --jobs 2 B02 B04 B05 B06 B08 B09 B10 B13 B25 B26 B28 B30
python3 stack/multilayer.py --router results/idc/multilayer --layers 22 --jobs 2 B03 B21 B22
python3 stack/multilayer.py --router results/idc/multilayer --layers 24 --jobs 2 B11 B24
for pcb in results/idc/breakout/B??/B??.PcbDoc; do
  python3 stack/plane_run.py --strict "$pcb" || exit 1
done
python3 stack/check_escape.py --src results/idc/final --require-fill --out results/idc/final/route-geometry.json
python3 stack/check_routes.py --strict && python3 stack/package_routes.py
```

使用同一批已有 `connected` 输入时，从编译 `multilayer.cpp` 开始，在新的目标目录中运行。以上层数是本次找到可行路径的配置，没有穷举最低层数。原四层板的两个外层需要同时容纳双面密集器件和长总线，旧版搜索达到上限后留下 20,212 个连接缺口。

分板会先把共享局部三态总线的元件和每组 LED 驱动器合并成放置单元，随后按每个网络实际占用的板端接点数、板面积和可放行数迭代调整。每板上限为 8 只座，每只最多 36 路信号。每颗逻辑芯片都带随放的旁路电容。

### 完整布线与验收

`multilayer.cpp` 按 0.1 mm 网格搜索。将顶、底面各引脚的出口一起分配，反复拆掉相互阻挡的引线。内层从每个网络的生成树开始，对可以共用同一路径的候选层进行并行搜索。遇到拥堵可以尝试占用旧路径，但必须撤下冲突线路重新连接。还有未解冲突时程序退出，适配器丢弃临时输出。最末的连通性判断来自 PCBCraft 重开工程后的实际铜形。

信号线宽 0.175 mm，电源引出 0.25 mm，最小间距 0.15 mm。通孔外径 0.45 mm，钻孔 0.20 mm。保留板厚、安装孔禁布区、两外层和中央 GND/VCC 平面。表面与参考平面的名义铜厚为 35 μm，14 层板的内部信号层采用 35 μm，其余内部信号层采用 18 μm。各层高度按板厚均分，仅供布线建模。下单前需要板厂确认介质、铜厚、层压与孔径能力，工程需求中未定的成本及验收条款仍保留为草稿。

`plane_run.py` 在每个内电源面建立共边的同网区域，由 PCBCraft 原生填充。除原生检查外，逐个核对铜区接缝、同网过孔铜环四个方向的接触及异网重叠。`check_routes.py` 对照原始端子与实际焊盘，按接点和跳接线重新构建跨板连接关系。零诊断只覆盖板内 DRC 与列出的连通性检查。

## 影片来源

旧四层版影片独立保留。完整布线、检查和打包命令都不会重渲染视频。

U25、U1 和 U33 分别为 74AC08、74HC86 和 74AC32。片头按真实网名演示 U1 四路异或门如何将 ADDB0 至 ADDB3 接入 U9 的 B 端，以及 U9 至 U16 八片 74HC283 的 32 位进位链。每个逻辑引脚都与 B08、B24 的原理图和 PCB 焊盘交叉检查。扫光用于强调设计关系，不表示实际传播速度。

[终端镜头](vga_terminal.md)和灯光复用已有记录。没有用新板重新跑 Linux。画面中串口终端的命令与输出可以在已有 UART 日志中核对。反向浮点深度、连续排线网格、固定材质编号、双倍线性分辨率及空间滤波用于控制远近镜头的闪烁。`depth_check.py` 固定时间，只将相机平移焦平面上 1/64 像素，统计两帧中任意颜色通道变化超过 32 级的像素。自然边缘移动也会计入，不能把总数当作几何冲突数量。
