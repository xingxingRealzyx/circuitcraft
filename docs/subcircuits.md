# 子电路与层级探针

用 `.subckt` 和 `.ends` 定义可重用电路，通过以 `X` 开头的实例名、按端口顺序排列的节点和定义名调用。定义可写在调用之后，允许分层调用。下面两级分压器各自用理想受控源隔离负载。

```spice
Two buffered dividers
V1 IN 0 8
XA IN Out Gain
Xb Out B Gain
.subckt Gain p q
Xz p q half
.ends Gain
.subckt half a b
R1 a tap 1k
R2 tap 0 1k
E1 b 0 tap 0 1
.ends
.op
.end
```

将网表存为 `cascade.cir`，执行 `circuitcraft solve cascade.cir`。在 `analyses[0].voltages_v` 中，`XA:Xz:tap` 和 `Xb:Xz:tap` 分别为 4 V 和 2 V。电流键保留器件类型前缀、实例路径和完整器件名，`currents_a["R:XA:Xz:R1"]` 为 4 mA。报告的 `input_sha256` 仍对应原始网表。

## 作用域

- 标识符按 ASCII 大小写不敏感匹配。端口按位置连接，形参在同一定义内唯一。节点 `0` 在每层均为全局地，可以作为实参，不能作为形参。其他内部节点按实例隔离。
- `.model` 可在引用之后声明。定义中的局部模型只在本定义内优先于同名全局模型。被调用的另一子电路独立查找自身的局部模型和全局模型。
- 元件支持与[平铺网表](../README.md)相同的 R、L、C、V、I、D、M、Q、E、F、G、S、H、T、A 语法。器件模型名、引脚和节点按作用域解析，模型参数和数值保持原有含义。
- 在顶层放置所有定义和分析指令。`.ends` 后的定义名可省略，写出时须匹配。`.dc` 可用 `V:X1:Vbias` 一类的完整层级名指定内部独立源。X 实例本身没有单独的支路电流，测端口电流可串接一个 0 V 独立源。

## 静态参数与实例覆盖

[双级低通样例](../examples/vendor/parameterized-filter.cir)为两路滤波器分别指定 1 kHz 和 4 kHz 的单级极点频率。两级均用理想缓冲器隔离。每一路在自己的极点频率，输出相对输入的幅度是 0.5，相位为 −90°。测试按解析传递函数 `1/(1+jf/fp)²` 逐点核对 161 个频率的复电压。

```sh
cargo build --release --locked
target/release/circuitcraft solve examples/vendor/parameterized-filter.cir
cargo test --locked --test vendor_params --test subckt
```

- 电容参数可显式写 `22pF`、`10nF`、`4.7uF` 等带量级的数值。单独的后缀 `F` 仍按 SPICE 的 femto 解释。
- 在顶层或定义内部用 `.param R=1k C=100n` 声明常量。在 `.subckt` 或实例的名称和端口列表之后填写 `PARAMS: R=1k C=100n`，也可省略 `PARAMS:`。可用空格或逗号分隔多个赋值，行首 `+` 接续上一条有效语句。分号到当前物理行末为注释。X 实例的空 `PARAMS:` 沿用子电路默认值。
- 导入网表时，X 实例允许在首个赋值前重复一次标记。例如 `X1 in out stage PARAMS: PARAMS: gain=4` 与单个标记的写法等效。第二个标记后须留空格并给出赋值。在 `.subckt` 声明中重复标记、在赋值中途插入标记或连续写三个标记都会报错。常规参数作用域和重复赋值检查仍然生效。
- 形参必须有默认值。实例右侧表达式在调用方求值，传入后再计算该实例的默认值和局部常量。只允许覆盖定义头中声明的形参。局部参数在本定义内优先于全局参数，嵌套调用需要显式传递。可前向引用，重复声明、循环依赖、未知变量或覆盖私有常量均报错。所有定义的默认值都要有效。
- 直接赋值可以写 `r=1/(2*pi*fc*c)`。在器件、模型、波形或分析指令的数值位置，使用完整字段 `{r}`、`{2*r}` 或 `{max(r,1k)}`。不能改写元件名、端口、网络、模型名或指令名。单个表达式的后缀应写在其中的数字上，如 `{r*1k}`。支持 `PWL`、`SIN` 和 `PULSE` 的数值参数。
- 支持圆括号、花括号、正负号、四则运算、右结合幂运算 `**` 和 `^`。比较运算 `< <= > >= == !=` 返回 0 或 1。内置常数 `pi`，函数包括 `abs sqrt exp ln log log10 sin cos tan floor ceil pow min max limit if`。三角函数使用弧度，`log` 和 `ln` 均为自然对数。`limit(x,a,b)` 按上下界裁剪。`if(test,a,b)` 对非零条件选 a，两个分支都必须是有效常量。此处只对常量求值。运行时的节点电压和独立电压源的支路电流可放在 E 或 G 行为源的 `VALUE` 或 `TABLE` 表达式中。
- 参数名以英文字母或下划线开头，可含数字，最多 64 字节。每个作用域至多 128 个名字。单个表达式最多 256 项，表达式递归和参数解析栈分别限 32 层。一次展开含默认值校验的求值预算为 1,000,000 项。数值超范围、除零和未支持的语法均中止解析。

## 含行为源的子电路

```spice
Differential gate
Vdrive in 0 1.2
Vref ref 0 0.2
X1 in ref out detector PARAMS: threshold=0.6
.subckt detector p n y PARAMS: threshold=0.8 high=3.3 low=0
Egate y 0 VALUE = {IF(V(p,n) >= {threshold},
+ {high}, {low})}
.ends detector
.op
.end
```

示例的差分电压为 1 V，高于 0.6 V，输出为 3.3 V。最外层花括号包围动态表达式。内层 `{threshold}` 和 `{high}` 在实例化时求值，单个参数也可省略内层花括号。有关 `TABLE` 和 `POLY(2)` 的写法见[行为源](behavior.md)。`V(p,n)` 映射到实际端口，内部节点则带实例路径。`I(Vsense)` 引用本实例内的独立电压源，可在声明前使用。嵌套花括号中含有电压或电流探针时，该组仍为动态表达式。动态 VALUE 的 `^` 表示逻辑异或，常量表达式中的 `^` 表示乘方。行为表达式的原始花括号部分限 64 KiB，展开后最多 16 KiB。动态函数与探针语法对未使用的定义同样检查。

`Fout pos neg Vsense {gain}` 和 `Hout pos neg Vsense {gain}` 都可以前向引用同一定义中的独立电压源。前者按增益输出电流，后者按跨阻输出电压。每个实例独立绑定感测源，避免误用上层或兄弟实例中的同名部件。`T1 a b c d Z0={z} TD={delay}` 的四个节点按普通端口映射。每条 `.ic V(node) [=] {initial}` 可指定一个瞬态初始电压，节点与初始值分别按该实例展开。

## 本地厂商库复核

[离线脚本](../tools/check_tps62162_passives.py)要求使用者自行提供 TI SLVM430B 原版 `TPS62162_TRANS.lib`。脚本检查摘要后，在内存中将原库全部定义接入固定的 5 V、11 Ω 预检网表。随后单独选取 LDCR 和 CESR 子电路原文，分别使用默认参数和替换参数。脚本没有修改工程或器件库。

```sh
python3 -B tools/check_tps62162_passives.py --library /path/to/TPS62162_TRANS.lib --bin target/release/circuitcraft
```

`regulator_check` 给出完整网表的预检结果。输入在 1 µs 内从 0 V 上升至 5 V，使用 2.2 µH 和 22 µF 的 LDCR、CESR 实例，检查 800 µs 瞬态请求的参数、规模和采样预算。在本次验证中，稀疏求解器预检读到 332 个节点、551 个器件及 663 个矩阵未知量。默认只做预检，报告标记为 `regulator_transient = not_run`，不能由预检推断启动、收敛或稳压能力。可加 `--early-transient` 实算前 100 ns 的 11 个输出点。此时输入仅到 0.5 V。

`runs` 在 1 kHz 至 100 MHz 内的 51 个频点，分别用 `R+jωL` 和 `R+jωL+1/(jωC)` 核对两个模型。每种矩阵后端比较 204 个复阻抗值，允许最大相对误差 10⁻⁸。复阻抗检查仅覆盖这两个无源模型。完整电源级另有[原生启动、负载阶跃和外部对照](vendor-startup.md)。这里的 CLI 结果不会更改 PCBCraft 自有库的模型审核状态，原理图导入仍受其预检限制。

## Static parameters and vendor checks

Declare constants with `.param` and public defaults after `.subckt` pins. Supply overrides after the subcircuit name on an X line. The `PARAMS:` marker is optional. Overrides evaluate in the caller. A callee sees its own parameters and globals. References to caller locals require an explicit assignment. Use braces for complete numeric fields and a leading `+` for continuation. Unknown or recursive names, invalid numeric results and malformed expressions stop expansion.

An X instance also accepts `PARAMS: PARAMS: gain=4` at the start of its overrides. The second marker needs whitespace and an assignment. Repeated markers inside a declaration or between assignments are invalid.

E and G sources accept `VALUE {expression}`, piecewise-linear `TABLE` data and quadratic `POLY(2)` expressions. Voltage and current probes are bound per instance. Inner constants such as `{threshold}` are resolved before solving. Like F and H sources, `I(Vsense)` can refer to a local independent voltage source defined later in the same scope. T lines and transient `.ic` node voltages follow the same pin mapping. In behavioral expressions, `^` denotes logical XOR. Static parameter expressions use it for powers.

Run the filter and offline verification commands above to reproduce the analytical checks. The TI check requires a local copy of SLVM430B. The native check covers all definitions with a fixed regulator preflight circuit. Use `--early-transient` to solve the first 100 ns. The script does not solve the complete transient. Each matrix backend verifies 204 AC impedances for the passive LDCR and CESR definitions over 51 frequencies. See the [separate native and external startup checks](vendor-startup.md) for the complete power stage.

## 限制与排查

子电路定义可以互相调用，但禁止递归、在定义中再声明定义、空定义以及外部文件引用。动态电压表达式只可放在支持的 E、G 行为源中。即使未实例化也检查端口、调用、器件和模型语法。含子电路的网表为层级名保留冒号，平铺网表沿用原有命名规则。

每个定义允许 1 至 256 个端口，最多嵌套 32 层，单个标识符和实例路径各限 1,024 字节。层级网表原始有效语句数和展开访问数各限 32,768。端口绑定中形参与实参名累计最多 4 MiB，原始网表和展开网表各限 2 MiB。求解时继续应用原有矩阵和采样预算。

展开阶段的行号对应输入，后续解析或求解报错中的行号按展开后的网表计算。可用实例路径定位内部器件。运行 `cargo test --locked --test subckt` 可复核示例、模型隔离、器件引脚、异常输入及展开限额。
