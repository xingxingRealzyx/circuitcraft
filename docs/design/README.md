# CircuitCraft 工作台设计

设计顺序为 FigCraft 画板、导出预览、核对入口和异常状态、实现、实际 WebKit 截图。文件可在 FigCraft 中继续编辑。预览中的数据用于说明交互，数值验收使用求解器输出。

| 设计稿 | 预览 | 核对范围 |
| --- | --- | --- |
| [主窗口](CircuitCraft.figcraft) | [PNG](CircuitCraft.png) | 12 个画板覆盖波形、频谱、工况、紧凑窗口、联动、错误、运行、空白、混合、噪声和周期 |
| [控件与系统交互](Controls.figcraft) | [PNG](Controls.png) | 菜单、文件操作、运行控制、主题语言、游标和确认流程 |
| [密集信号与判定](Signals.figcraft) | [PNG](Signals.png) | 8 个画板覆盖探针筛选分页、频谱分贝、去直流、工况、周期偏差、数字失配与抽取后的离散采样 |
| [交付与兼容性](Delivery.figcraft) | [PNG](Delivery.png) | 求解器身份与不兼容状态、Windows 桌面、切换主题、超时与放弃修改 |
| [数值核验](Verification.figcraft) | [PNG](Verification.png) | 6 个画板覆盖入口、核验与取消、通过、部分覆盖、超差定位、高偏置纵轴和报告不匹配 |

主窗口沿用 PCBCraft 的亮暗色、蓝色操作按钮和测量栏。外壳的主题管理、图标生成及 Swift 编译兼容脚本复用并调整了同套件 ArrayCraft 的处理方式。独立应用无须安装这些工作台。PCBCraft 侧的入口和选区状态由其仓库的 `docs/ui-ux/PCBCraft-CircuitLink.figcraft` 维护。

按[工作台复验说明](../desktop.md#复验)生成真实截图。重点核对 `01-main` 至 `05-bridge` 的常用分析，`06-compare` 的 1024 × 680 紧凑布局，`07-error` 至 `09-empty` 的状态恢复，`10-mixed` 至 `16-mismatch` 的信号、指标、分页和通过或超限判定。 另核对 `verification-pass`、`verification-partial`、`verification-fail-compact` 和 `verification-mismatch` 的双语状态、误差与限值、跳过原因和紧凑窗口布局。
