# MineChip 改进建议与演进路线

> 基于 MineChip v2.1.0。围绕「可验证、可搭建、可运行的红石 EDA」定位，从电路设计、Minecraft 特性、用户体验和软件工程四个维度整理改进项。

> **进度说明**　原 20 项对照、7,700 个 Java 26.4 采样点已重新签核，见 [原始实测表](../benchmarks/improvements/java26.csv)。[本轮 26 份扩展工程](../benchmarks/improvements/expansion.csv)另有 8,168 个实机采样点。在该基线上扩展了复合网表、流水线、时钟、存储仿真、硬宏、信号强度和墙钟选优。下文保留原始动机，逐条列出实现和使用边界。✅ 表示该条已有实现和可复验用例。`CLOSED` 仅表示相应工程通过真实游戏回读，不由同类设计自动继承。

## 基线

MineChip 已完成全流程自研闭环（[redstone-algorithms.md](redstone-algorithms.md)、[physical.md](physical.md)）：MineChip HDL → 自研布局布线 → LVS 提取 → RedProof 等价证明；严格区分 `LAYOUT_PROVED`（离线证明）与 `CLOSED`（Java 26.4 实机回读）；导出顺序为 Litematica → 原版 NBT（超 48 格分片）→ 可选世界 ZIP（[implementation.md](implementation.md)），配套原生 WPF 工作台（[studio.md](studio.md)）。

后续重点：**压低物理开销与周期、贴合原版红石与施工场景、打通源码到 3D 实物的调试闭环、降低跨平台与协作门槛。**

---

## 一、电路设计与 EDA 架构

### 1. 压缩物理开销与时钟周期　✅ 已完成
- **原始现状**：4 位 `bcd_counter` 占 **1,151 方块**（`23 × 38 × 15`）、周期 **248 GT**（约 12.4 s/拍，[studio.md](studio.md)）；`FA` 夹具 **238 方块 / 34 RT**，`DFF_WALL` **132 方块**，且 `XOR2`/`MUX2`/`FA` 在 [cellbook.py](../src/rededa/export/cellbook.py) 中仍由基本门分解（[cells.md](cells.md)）；`vex_snake` 整机 **795,060 方块**、周期 **1,796 GT**（约 90 s/拍）。
- **已落地**：
  - 小型时序重综合 + 紧缩前置钟：BCD 均衡版 `1,151 → 928` 方块、吞吐版 `248 → 132 GT`（[feedback-optimization.md](feedback-optimization.md)）；
  - 原生复合小单元（含减法比较器）：`FA` `238 → 113` 方块 / `34 → 15 RT`，累计邻居调用 `-73%`（[cells.md](cells.md)）；
  - 前馈等拍重定时与自动流水线：`stream_retime` `292 → 212 GT`、`8,681 → 7,433` 方块，并含固定延迟 RedProof 证明（[pipeline.md](pipeline.md)）；
  - 独立 `events` 后端实现 4 位写入门控（`1,067 → 415` 方块）与多时钟域（[events.md](events.md)）。
- **本轮扩展**
  1. [内部切分与物理替换](cells.md)在较大组合网表上匹配共享真值切分。4 位加法器共用三段内部进位，449 方块、60 RT，两轮各 513 个采样点。向量异或从 376 降至 148 方块。选优仍会比较常规布局，避免强行使用更贵的复合互联。
  2. [状态对应证明](pipeline.md)覆盖反馈、保持使能和常量上电初值。读响应可跨多级，存储器写地址、写数据和写使能保留原边沿。反馈重定时和两级双口 RAM 各自完成双轮实测。增加读延迟时，契约明确采样上升沿前的稳定值。
  3. [普通 RTL 入口](events.md)支持多文件分层门控、超过 64 状态位的设计、独立自由运行的环振和互斥授权邮箱。双环板和邮箱均已双轮重载。未证明隔离的跨域路径会被拒绝。
- **验收**：同 RTL、预算与激励下对比方块数、体积、延迟（RT）、周期（GT）及活动更新（[constraints.md](constraints.md)、[activity.md](activity.md)），全部通过 LVS 与 RedProof。

### 2. 扩展 RTL 语义与模块复用　✅ 已完成
- **原始现状**：不支持 `initial` 活跃初始化、异步复位、多时钟和锁存器（[rtl.md](rtl.md)）；大设计改外设需整片重布。
- **已落地**：
  - 静态常量上电初值贯通前端、RedProof、`parked-layout` 导出及 Java 冷启动（[rtl.md](rtl.md)、[implementation.md](implementation.md)）；
  - 内置 5 个外设 RTL 模板且全部 Java 26.4 `CLOSED`（[peripherals.md](peripherals.md)）；
  - 存储宏支持原位复用 `--reuse-macros`（[macro-export.md](macro-export.md)）；组合硬宏支持打包互联 `minechip link`（[logic-links.md](logic-links.md)）。
- **本轮扩展**
  1. [多硬宏互联](logic-links.md)支持多个源文件、头文件、参数覆盖、总线、多对端口及多模块扇出。新增 12 位整总线和三宏串联测试，移除原有 10 个输入位的枚举限制。
  2. 一个已签核的时序核心可带组合外设，支持 ZIP 打包、原位复用和边界证明。小型 CPU 两版均完成双轮重载。VexRiscv 的 795,060 个核心方块保持原位，外设变更保留 356 个外部方块、拆除 126 个并新增 99 个。后者为 `BOUNDARY_PROVED`，单独记录核心与新边界的证据。
- **验收**：回读 `parked-layout` 初态与仿真首拍一致，`formal/equivalence.json` 记录初态假设；硬宏复用仅重验顶层互联与边界时序。

### 3. 离线 GT 级红石微仿真引擎　✅ 已完成
- **原始现状**：[circuit_sim.py](../src/minechip/circuit_sim.py) 与 RedProof（[equivalence.md](equivalence.md)）仅验证**稳态二值逻辑**；瞬态故障须启动 Java 26.4（JDK 25 + Fabric）实测。
- **已落地**：`minechip simulate --gt` 与桌面 GT 波形视图（[gt-preview.md](gt-preview.md)），覆盖中继器 1–4 RT（2–8 GT）与侧锁、火把 60 GT 8 次烧毁、侦测器 2 GT 脉冲、铜灯、比较器及 `GLITCH` / `TORCH_BURNOUT` / `OBSERVER_BUSY` 告警。
- **本轮扩展**　RAM 写窗、单写单读、单写双读及 ROM 与 RAM 混合装配已进入同一逐刻时间线。四份存储工程两轮共 1,424 个样本、2,196 个写窗及 5,386 条 Q 事件逐项对齐。另有 48 份工程、8,020 组输入的 11 项活动统计逐向量重放，详见 [GT 验收](gt-preview.md)。
- **边界**：仅作前置过滤器，`CLOSED` 签核仍以 Java 实机回读为准。

### 4. 等效墙钟频率联合 PPA 优化（周期 × 最大可加速倍率）　✅ 已完成
- **原始现状**：[optimize.py](../src/rededa/synth/optimize.py) 原先将 `throughput`（周期优先）与 `quiet`（活动优先）割裂优化。实测中 69 格环振铁轨主干虽将周期从 `268 → 160 GT`，但邻居调用从 `479,580` 增至 `770,000`（`+60.6%`，[java26.csv](../benchmarks/improvements/java26.csv)）；大电路开启 `/tick rate` 加速时，高更新负载会拉低单核可持续最大 tick 速率 `R_max`，实际墙钟速度反而受限（类比芯片 TDP 功耗墙下的真实主频）。
- **方案**：
  1. **建立联合指标**：以等效墙钟频率 `f_eff = R_max / T_gt ≈ 1000 / (MSPT_base * T_gt + W_cycle)` 统一性能与更新负载，自动区分静态基线主导区（压 `T_gt` 优先）与动态更新主导区（压单拍加权更新代价 `W_cycle` 优先），并约束 `peak_per_gt` 单刻尖峰。
  2. **标定相对算力模型**：用 Java 26.4 实验室探针标定邻居调用、状态变化、铁轨/红石粉、方块实体与常加载区块的相对 MSPT 权重（硬件无关的相对成本，避免写死单机绝对主频）。
  3. **接入优化器与对比视图**：新增 `--objective wallclock`（或 `effective-hz`），结合 GT 预检预测的 `W_cycle`、区块数与 `T_gt` 选优；报告与 `minechip compare` 并列展示「20 GT/s 标称频率」「单拍更新效率」与「参考机满载等效 Hz」。
- **已实现**　[墙钟选优](wallclock.md)提供 `--objective wallclock`、`--max-peak-per-gt`、双工艺主干试排，以及 CLI、离线对比页和桌面读数。[三档 Java 标定](../benchmarks/wallclock/README.md)共采集 14,688 GT，保留原始测量与重算脚本。四位异或的两种布局在留出实测中分别达到 98.58、110.02 等效 Hz，排序与离线预估一致。69 格主干的 24 拍短测出现反向排序，四轮 240 拍交错测试合并为中继器 41.74 Hz、铁轨 51.27 Hz，持续负载排序与预测一致。数值随机器和负载变化。
- **验收**：候选排序与 Java 26.4 满载加速实测趋势一致；报告严格区分离线估算、硬件无关能效指标与单机实测等效 Hz。

---

## 二、Minecraft 特性与红石工艺

### 1. 深挖原版高密度红石器件　✅ 已完成
- **原始现状**：[weave26.json](../src/minechip/pdk/weave26.json) 将标准单元红石粉压至 0（TPS 稳，但密度与长距速度受限）。堆肥桶 ROM 实验（[vex-well.md](vex-well.md)）显示：局部多电平配合外部 1-bit 转换会吃掉收益，整机方块变化反增 **21.03%**。
- **已落地**：
  - 涂蜡铜灯单比特触发器：`TFF` `113 → 11`、`DFFE` `232 → 110` 方块，`TFF`/`DFF`/`DFFE` 已 `CLOSED`（[copper-storage.md](copper-storage.md)）；
  - 铁轨-侦测器快线用于 69 格外部输入（`39 → 12 RT`）、环振时钟主干（`268 → 160 GT`，[input-lines.md](input-lines.md)）及跨宏连线（`44 → 17 RT`，[logic-links.md](logic-links.md)）；
  - 独立 0–15 Hex 信号强度工艺（算术、比较、锁存、译码、16 选 1 等 8 项示例全部 `CLOSED`，[hex.md](hex.md)）。
- **本轮扩展**
  1. [铜灯寄存器组](copper-storage.md)支持多位、门控和板载环振。4 位同激励对照从 967 降至 423 方块，等待窗口从 256 降至 196 GT。
  2. [内部长线与复位广播](input-lines.md)以存储边界隔离毛刺，对复位做硬件滤波。5 条 69 格链路通过两轮、每轮 33 次操作，含 6 次正负短脉冲。施工先等待轨道和侦测器稳定，再安装铜灯。
  3. [Hex 强度综合](hex.md)可直接读取四位 SystemVerilog，区分模 16 与饱和算术，支持分支、汇合、共享输入和多级模拟锁存。新版四块板已在 Java 双轮回读，双级锁存另通过冷启动。
- **验收**：实测支撑、朝向、脉宽、复原与重载行为，纳入 `physical.json` 提取规则；同时报告方块数、延迟、单刻峰值与累计变化量（区分预测与实测）。

### 2. 多版本 Target Version Profile　✅ 已完成
- **已落地**：[profiles.py](../src/rededa/export/profiles.py) 与 [litematic.py](../src/rededa/export/litematic.py) / [structure_nbt.py](../src/rededa/export/structure_nbt.py) 完整支持 `26.4`（`DataVersion 5136`）、`1.21.4`、`1.21.1`、`1.20.4`（[implementation.md](implementation.md)）；`1.20.4` 缺铜灯时明确报错，并通过 26.4 `DataFixer` 升级回读校验。
- **边界备注**：旧版仅完成离线格式、能力矩阵与升级回读检查，未在对应旧版客户端实机运行。

### 3. 玩家搭建与运行实用特性　✅ 已完成
- **已落地**：[construction.py](../src/rededa/export/construction.py) 自动生成按 256 区块分段的 `/forceload add` 命令、推荐锚点与模拟距离，并按整批配方折算基础原料与余量；[transform.py](../src/rededa/export/transform.py) 支持 `90° / 180° / 270°` 旋转导出及非电气外观色块一键替换（禁用黑色陶瓦），并在变换后重跑 LVS。

---

## 三、用户使用体验（桌面端 & CLI）

### 1. 打通「RTL ↔ 3D 版图 ↔ 仿真/波形 ↔ 签核」联动　✅ 已完成
- **已落地**：[ChipViewport.cs](../desktop/MineChip.Desktop/Views/ChipViewport.cs) 支持 3D 版图实时电平高亮、最长路径高亮、`Ctrl+单击` 经 `source-map.json` 反标 RTL 行号，反例几何分离导出为 `debug-layout.json`；[RtlDiagnostics.cs](../desktop/MineChip.Desktop/Views/RtlDiagnostics.cs) 与 [CodeEditor.cs](../desktop/MineChip.Desktop/Views/CodeEditor.cs) 实现编辑期轻量诊断及日志 `file:line` 直跳；新增 Hex / 多时钟 / 宏连线桌面工作流（[studio.md](studio.md)）。

### 2. 优化工程迭代与依赖管理　✅ 已完成
- **已落地**：[RunHistory.cs](../desktop/MineChip.Desktop/Services/RunHistory.cs) 实现 Project / Run 分层目录与安全回收；`Ctrl+B` / `minechip compare` 提供两次运行并排对比；[RtlBundle.cs](../desktop/MineChip.Desktop/Views/RtlBundle.cs) 支持 `.minechip` 可选依赖打包（`.svh`/`.hex`/`.mem`/`.csv`）。

### 3. 强化玩家施工引导　✅ 已完成
- **已落地**：桌面原生 [LayerPlan.cs](../desktop/MineChip.Desktop/Views/LayerPlan.cs) 与离线 `exports/layers.html`（[layers.py](../src/rededa/export/layers.py)）提供 2D 正交分层施工图、朝向箭头、中继器档位（1–4）及逐层进度保存；超 `48 × 48 × 48` 自动导出分片拼装数据包，并经 [verify_assembly.py](../tools/verify_assembly.py) 在 Java 26.4 实机拼装 3 份工程（9,156 方块、拆包后通过 648 样本，[implementation.md](implementation.md)）。
- **边界备注**：数据包实机拼装验证目前仅覆盖 Java 26.4 严格放置模式。

### 4. 跨平台与 CLI 体验　✅ 已完成
- **已落地**：自包含离线 HTML（`index.html`、`layers.html`、`hex.html`、`compare.html`）服务 Linux/macOS 与 CI，桌面端保持纯本地无 HTTP 服务；[diagnostics.py](../src/minechip/diagnostics.py) 统一输出带位置、原因与建议的可操作诊断。

---

## 四、软件工程与生态

### 1. 包结构与文档一致性　✅ 已完成
- **已落地**　原顶层 118 个 Python 文件中的 116 个实现已迁入 `frontend/`、`synth/`、`pnr/`、`verify/`、`export/`。仅保留包入口与命令入口。旧模块路径和新路径解析到同一对象，见[兼容性测试](../tests/test_rededa_packages.py)。文档和基准脚本已同步，历史冻结输入保留原始哈希。已核对安装后的 wheel 和 Windows 离线包。

### 2. 开放自定义 PDK / 宏规范　✅ 已完成
- **已落地**：发布 `minechip/physical-cell-1` 规范与 `pdk pack / characterize / accept / accept-macro` 验收流水线（[community-pdk.md](community-pdk.md)），示例紫晶 `XOR2`、`led_map` ROM 与 `pixel_store` SRAM 均达到 Java 26.4 `CLOSED`（[weave26.json](../src/minechip/pdk/weave26.json)、[library.json](../src/minechip/pdk/library.json)）。

---

## 五、优先级路线图与剩余清单

### 原路线图完成情况

| 阶段 | 状态 | 摘要 |
| --- | :---: | --- |
| **短期** | ✅ | `/forceload` 与拼装数据包、Project/Run 分层与对比、报错跳转、多版本 `DataVersion` 配置、过期文档清理均已闭环 |
| **中期** | ✅ | 内部复合切分、分层门控、铜灯、板钟与受保护长线均有实机对照 |
| **长期** | ✅ | GT 存储事件、硬宏、Hex、多级读响应及旧模块迁移完成；增加墙钟联合选优和三档标定 |

### 本轮交付与复核入口

| 提案 | 实现与可复核材料 | 验收边界 |
| --- | --- | --- |
| 一.1 | [复合切分](cells.md)、[重定时](pipeline.md)、[层级时钟](events.md) | 预算合法的布局才参与选优，跨域需要独立性或互斥授权 |
| 一.2 | [硬宏与原位外设](logic-links.md) | 完整重载与边界证明分别签核 |
| 一.3 | [逐刻仿真和活动对照](gt-preview.md) | 仿真预检与真实存档验收分开 |
| 一.4 | [模型、测速及跨布局对照](wallclock.md) | 20 GT/s、相对工作量、参考机估算、本机实测分别显示 |
| 二.1 | [铜灯](copper-storage.md)、[长线](input-lines.md)、[Hex](hex.md) | 拒绝不安全的脉冲输入和不可布线的强度拓扑 |
| 四.1 | [命名空间与发布包](../tests/test_rededa_packages.py) | 116 个历史实现路径仍兼容，两个根入口保留 |
