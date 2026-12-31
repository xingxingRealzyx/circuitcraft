# 采样式数模混合瞬态

`mixed` 在同一条时间轴上计算模拟网络与同步数字控制器。每个时钟沿读取节点电压，执行比较器、组合门和寄存器，再以有限边沿驱动模拟电压源或电流源。相邻时钟沿之间由 SPICE 瞬态求解器自适应积分，连续保留电容电压、电感电流、半导体电荷、运放状态和累计试步预算。

## 用 1 位反馈读出电压

[一阶 ΣΔ 示例](../examples/mixed/sigma-delta.json)在 100 kHz 时钟下，以理想受控源求取输入与反馈电压的差，驱动 10 kΩ、1 µF 的有泄漏积分网络。比较器读取积分节点正负，反馈端以 0.5 µs 的线性边沿切换 0 V 和 1 V。输入先升至 0.25 V，再升至 0.75 V。

在仓库根目录运行以下命令。前半段和后半段各跳过 64 个时钟周期，再计算接下来 192 拍中的高电平占比。停止时刻只观察一次，没有后继驱动区间，因此不计入占比。

```sh
cargo build --release --locked
bin=target/release/circuitcraft
"$bin" check-mixed examples/mixed/sigma-delta.json
"$bin" mixed examples/mixed/sigma-delta.json > target/converter.json
python3 - <<'PY'
import json
from pathlib import Path
run = json.loads(Path("target/converter.json").read_bytes())
for start in (64, 320):
    window = run["digital"]["bit"][start:start+192]
    print(sum(window), "of", len(window), "high,", sum(window)/len(window), "V")
PY
```

示例的两个窗口分别有 48 和 144 个高电平，折算为 0.25 V 和 0.75 V。该观察验证了这两个输入条件下的反馈方向与位密度。实际 ADC 的噪声、失调、线性度、有效位数和测量带宽需要独立模型及测试。

## 检查迟滞调节的负载响应

[RC 迟滞控制示例](../examples/mixed/thermostat.json)将 1 kΩ、1 µF 网络的输出 `sense` 接到 1.4 V 和 1.8 V 双阈值比较器。控制器在每个 100 µs 时钟沿反相驱动 `Vdrive`。4 ms 时负载开始变化，100 µs 内从 0 增至 500 µA。示例用电压表示受控量，未建立器件热模型。

```sh
target/release/circuitcraft mixed --matrix sparse examples/mixed/thermostat.json > target/control.json
python3 - <<'PY'
import json
from pathlib import Path
run = json.loads(Path("target/control.json").read_bytes())
for n, i in enumerate(run["tick_indices"]):
    heat = run["digital"]["heat"]
    if n == 0 or heat[n] != heat[n-1]:
        print(round(run["time_s"][i]*1e3, 3), "ms",
              round(run["voltages_v"]["sense"][i], 6), "V", "on" if heat[n] else "off")
PY
```

本例共 401 个模拟样本、81 个时钟沿。在 0.8 ms 时 `sense` 约 1.809776 V，控制命令首次关断。此刻驱动仍为 3.3 V，到 0.81 ms 才降到 0 V。取 1 至 4 ms 与 5 至 8 ms 的左闭右开窗口，高电平由 15/30 拍增加至 18/30 拍。采样与边沿耗时使输出可能越过阈值，设计时应同时查看两次采样之间的波形。回归测试按每个线性区间的 RC 解析解逐点复核电压。

[二分频示例](../examples/mixed/divider.json)用 D 触发器、反相反馈和 RC 滤波器展示纯数字信号对模拟网络的驱动。改变 `period_s` 会改变数字时钟。仅改变 `.tran` 第一个参数只调整模拟波形输出间隔。

## 请求与执行顺序

`check-mixed` 和 `mixed` 接受 JSON 文件或标准输入 `-`，支持 `--matrix auto|dense|sparse`。Rust 入口为 `circuitcraft::mixed::{check, solve, check_with_backend, solve_with_backend}`。预检验证语法、连接、时序、回流路径和报告预算，矩阵奇异或积分无法收敛等问题会在实际求解时报告。

| 请求字段 | 规则 |
| --- | --- |
| `netlist` | 包含标题、恰好一条 `.tran` 和 `.end` 的原生 SPICE 网表 |
| `period_s` | 公共数字时钟周期，单位为秒，必须为正 |
| `transition_s` | 有 DAC 输出时必填，所有驱动共用的上升和下降时间，单位为秒，大于零且不超过一个时钟周期 |
| `inputs` | 每项含 `name`、`node`、`low_v`、`high_v`，可选负端 `reference`（默认地）和布尔初值 `initial`（默认低） |
| `gates` | 每项含 `name`、`op`、数字输入名称列表 `inputs`。允许先引用后定义，禁止纯组合环路 |
| `registers` | 同步 D 触发器。每项含 `name` 和数字输入名称 `input`，可选高有效的 `reset`、`enable` 信号及布尔初值 `initial`（默认低） |
| `outputs` | 每项含网表独立源 `source`、数字信号 `signal`、数值 `low` 和 `high`，分别使用伏或安，低值小于高值。每个源只有一个驱动。直流初值须与某一输出电平相符，不可叠加 PWL、SIN、PULSE 或非零交流激励 |

四个数组均可省略，但至少要定义一个数字信号。数字信号名称在比较器、组合门和触发器间唯一，沿用网表的 ASCII 规则，不区分大小写，最长 128 字节。网表节点、电源与数字信号在不同的命名空间中。

1. 在零时刻求直流工作点。显式 DC 与瞬态源首值不同时，第一次采样读取直流工作点。之后从零开始，按固定周期采样，包含与时钟沿重合的停止点。模拟输出间隔、独立源拐点及 DAC 边沿端点均不会额外触发数字更新。
2. 比较器读取 `V(node) - V(reference)`。达到或高于 `high_v` 置高，达到或低于 `low_v` 置低，中间保持前值。两阈值相等时，恰好相等置高。接近阈值时应考虑求解数值误差，优先选择有迟滞的阈值。
3. 触发器在第零拍输出初值，此后同时输出前一拍锁存的状态。组合门按依赖顺序求值。`not` 取一个输入，`and`、`nand`、`or`、`nor`、`xor`、`xnor` 各取 2 至 16 个输入。`mux` 按 `[选择位, 低时输入, 高时输入]` 选择。
4. 用当前数字状态计算下一拍触发器输出。复位优先，复位时返回初值。使能为低时保持，未指定使能时每拍更新。所有触发器同步锁存。
5. 当前数字命令驱动 DAC 从上一电平线性变化到目标，再保持至下一拍。末段不足一个边沿时只积分到停止点。所有可能的 DAC 边沿端点都会加入模拟时间轴，因此预检可直接给出准确的输出点数。

## 输出与适用范围

`circuitcraft.mixed-check/1` 返回矩阵后端、模拟样本数、时钟沿数、信号数和驱动数。`circuitcraft.mixed/1` 的 `time_s`、`voltages_v` 和 `currents_a` 沿用瞬态定义。`digital[名称][i]` 保存第 i 个已保存时钟沿的布尔值，`tick_indices[i]` 给出对应的模拟行号。两个报告均保留完整请求的 SHA-256 和软件版本。求解失败时不返回部分波形。

- 该接口适于单时钟采样控制、逻辑分频、迟滞比较与单位量化反馈。两个采样点之间的窄脉冲可能遗漏。当前混合分析不接受延迟传输线。没有异步事件调度、亚稳态、传播延迟、三态总线或 MCU 固件联合执行。
- ADC 输入理想无负载，DAC 为理想独立源。若需输入漏电、限流、输出阻抗或引脚电容，可在网表中显式建立。
- 整个 JSON 请求最多 6 MiB，内嵌网表最多 2 MiB。数字信号和 DAC 驱动合计最多 1,024 个。未配置 `capture` 时，模拟时间轴最多 100,000 点，预算包含地节点。模拟报告值与数字报告值共用 2,000,000 个数值的额度。全部时钟周期共享 1,000,000 次瞬态试步。

[混合瞬态回归](../tests/mixed.rs)覆盖稠密与稀疏求解、闭环解析解、量化位密度、触发器延迟、分段边沿、非法拓扑和预算检查。

## 长时反馈与周期检查

[400 ms 迟滞控制示例](../examples/mixed/settling.json)将负载阶跃推迟到 200 ms，只保存最后 20 ms。求解器从零开始计算全部 104,001 个模拟网格点和 4,001 个时钟沿，保留 401 行波形与 17 个时钟沿。控制器没有跳过任何采样，电路在窗口结束后仍继续算到 `.tran` 终点。求解失败会报告时钟序号、网格行或工作点错误，未保存的区间发生错误也会终止分析。

```sh
bin=target/release/circuitcraft
"$bin" check-mixed examples/mixed/settling.json
"$bin" mixed examples/mixed/settling.json > target/settling.json
python3 - <<'PY'
import json
from pathlib import Path
r = json.loads(Path("target/settling.json").read_bytes())
s = r["capture"]
print(s["extrema"]["V(sense)"], s["activity"]["heat"], s["comparison"])
for j, k in enumerate(s["tick_numbers"]):
    i = r["tick_indices"][j]
    print(k, r["time_s"][i], r["digital"]["heat"][j], r["voltages_v"]["sense"][i])
PY
```

可在混合请求中添加以下顶层对象。

```json
{
  "capture": {
    "start_s": 0.38, "stride": 13,
    "voltages": ["drive", "sense"], "currents": ["Iload"], "digital": ["heat"],
    "repeat": {"period_ticks": 8, "max_delta_v": 1e-6, "max_delta_a": 1e-9}
  }
}
```

- `start_s` 和 `end_s` 默认取 0 和停止时间。保存闭区间内的实际网格点，不在边界插值。窗口至少包含两个模拟点，选了数字信号时还需要一个时钟沿。三类探针按需指定，缺省的列表为空，合计 1 至 1,024 个。名字大小写不敏感，输出保留网表拼写。拒绝地、内部模拟状态、未知名称和重复选择。
- `stride` 是正整数，默认为 1。从窗口第一个模拟点和第一个时钟沿分别开始，每隔给定行数或拍数保留一次，另保留两组的末项。每个保留时钟沿的对应模拟样本也会保留。由此 `tick_indices[j]` 始终指向 `time_s` 中正确的一行。采样间距可能不均等。`capture.tick_numbers[j]` 给出从零开始的原始时钟序号。
- 预检和求解的 `capture.grid_samples`、`clock_ticks` 记录完整模拟网格和时钟规模，`window_samples`、`window_ticks` 为抽取前的窗口规模。预检顶层 `samples` 和 `ticks` 是最终保留的两组长度。显式捕获允许最多 1,000,000 个合并网格点，报告最多 100,000 行。数值预算按实际选中的模拟与数字探针分别乘以相应行数。独立源折点、内部试步和求解器资源仍受各自预算限制。
- `extrema` 在抽取前的窗口网格上计算电压、电流最小值和最大值，分别记录首次出现的时刻。内部自适应子步和网格间的尖峰不在统计范围内。`activity` 按窗口内所有原始时钟沿统计高电平拍数 `high_ticks`、相邻翻转次数 `transitions`。`drive_intervals` 与 `high_intervals` 统计这些沿中仍有后继驱动时间的拍数与对应高电平拍数，排除恰好落在停止点的纯观测拍。部分周期只按一拍计，不做时间加权。
- `repeat` 可选。设 `period_ticks=P`，窗口至少应有 2P 个时钟沿。每个选中类别有模拟探针时必须提供相应的最大绝对差 `max_delta_v` 或 `max_delta_a`，单位为 V 或 A，取非负值。无该类探针时省略对应字段。逐拍比较窗口内当前值与 P 拍前的值。数字探针需要完全相等。比较在抽取前进行，环形缓冲区只保留一个周期，P 乘以探针总数不得超过 1,000,000。`comparison` 返回各类最大差、探针名和原始拍号、数字逐信号失配次数、首次失配拍号及 `passed`。超限会返回完整报告并标记未通过。该指标只验证指定相位和信号在有限窗口内的重复性，无法证明闭环渐近稳定或排除两拍间的振荡。
- 显式捕获且电路仅含独立源、电阻和线性受控源时，`algebraic=true`，每个合并网格点求一次完整节点方程。该子集没有需积分的储能状态。不符合条件的电路保留原有 TR-BDF2 自适应误差判据和整段试步预算。DAC 命令平稳时复用求解器视图，改变电平或清空斜坡时重建。与 DAC 并联的理想电容按当前斜坡的实际斜率计算电流。

示例的 201 个窗口时钟沿有 200 个驱动区间，其中 125 个为高，信号翻转 50 次。指定周期 8 拍，共比较 193 个对应相位，数字信号完全一致，最大电压差约 1.48 × 10⁻¹³ V。窗口内输出仍在 1.2512–1.8544 V 间振荡。重复性检查通过仅表示该振荡波形可重复。

## 规模复验

[验证脚本](../tools/verify_mixed_scale.py)离线生成电阻、触发器及动态负载阵列，核对预检、选中探针、独立分压与一阶 RC 解析解、数字流水延时和未抽取的全窗口计数。`--out` 指定新目录保留生成的请求和原始报告，`--baseline` 可指定此前版本以比较不变请求的输出和内存。脚本使用 Python 3.9+。省略这两个选项即可单独验证本版。

```sh
cargo test --locked --release --test mixed --test mixed_capture
python3 -B tools/verify_mixed_scale.py --bin target/release/circuitcraft
```

| 合成工况 | 分析量 | 本机复验 |
|---|---|---|
| 8,192 支路分压器、64 级寄存器 | 8,195 个未知量，128 个驱动周期 | 电源电流与解析值最大差约 7.28 pA |
| 512 级移位寄存器与分压器反馈 | 500,001 拍，末 10,001 拍保留 21 拍 | 10,000 次翻转均被统计，未跳过控制更新 |
| 256 路 RC、64 级寄存器 | 515 个未知量，2,048 个驱动周期 | 电压和电源电流最大差分别约 0.242 nV 和 0.062 nA |
| 400 ms 迟滞控制 | 104,001 个网格点，4,001 拍 | 对一阶解析解的最大电压差约 13.65 nV |

同一台 macOS arm64 设备，构建 `3ac73287ab3e` 和 `b50dfccf6e81` 对 260 组分压器的 2,001 拍全量输出逐字节相同。各跑 3 次，CLI 中位耗时由 624 ms 变为 377 ms，峰值 RSS 由 28.64 MiB 变为 16.36 MiB。选 3 路电压、1 路电流和 1 路数字信号，保留全部时刻，输出值与完整报告逐项一致，峰值 RSS 约 3.94 MiB。性能受系统负载和电路拓扑影响。以上均为合成算例，未验证特定实物器件。
