# MineChip 改进建议与演进路线

> 基于 MineChip v2.1.0。围绕「可验证、可搭建、可运行的红石 EDA」定位，从电路设计、Minecraft 特性、用户体验和软件工程四个维度整理改进项。

> **进度说明**　截至当前版本，27 个提交已完成 20 项对照、合计 7,700 个采样点的 Java 26.4 `CLOSED` 实机基线（见 [optimization-results.md](optimization-results.md)、[java26.csv](../benchmarks/improvements/java26.csv)）。下文各条保留原始提案基线，并用标记区分状态：**✅ 已完成**（核心目标闭环）；**🟡 部分完成**（受控子集已跑通证明与实机，仍列明具体未完成/待泛化缺口）；**⬜ 未启动**（新增提案，待进入排期）。

## 基线

MineChip 已完成全流程自研闭环（[redstone-algorithms.md](redstone-algorithms.md)、[physical.md](physical.md)）：MineChip HDL → 自研布局布线 → LVS 提取 → RedProof 等价证明；严格区分 `LAYOUT_PROVED`（离线证明）与 `CLOSED`（Java 26.4 实机回读）；导出顺序为 Litematica → 原版 NBT（超 48 格分片）→ 可选世界 ZIP（[implementation.md](implementation.md)），配套原生 WPF 工作台（[studio.md](studio.md)）。

后续重点：**压低物理开销与周期、贴合原版红石与施工场景、打通源码到 3D 实物的调试闭环、降低跨平台与协作门槛。**

---

## 一、电路设计与 EDA 架构

### 1. 压缩物理开销与时钟周期　🟡 部分完成
- **原始现状**：4 位 `bcd_counter` 占 **1,151 方块**（`23 × 38 × 15`）、周期 **248 GT**（约 12.4 s/拍，[studio.md](studio.md)）；`FA` 夹具 **238 方块 / 34 RT**，`DFF_WALL` **132 方块**，且 `XOR2`/`MUX2`/`FA` 在 [cellbook.py](../src/rededa/export/cellbook.py) 中仍由基本门分解（[cells.md](cells.md)）；`vex_snake` 整机 **795,060 方块**、周期 **1,796 GT**（约 90 s/拍）。
- **已落地**：
  - 小型时序重综合 + 紧缩前置钟：BCD 均衡版 `1,151 → 928` 方块、吞吐版 `248 → 132 GT`（[feedback-optimization.md](feedback-optimization.md)）；
  - 原生复合小单元（含减法比较器）：`FA` `238 → 113` 方块 / `34 → 15 RT`，累计邻居调用 `-73%`（[cells.md](cells.md)）；
  - 前馈等拍重定时与自动流水线：`stream_retime` `292 → 212 GT`、`8,681 → 7,433` 方块，并含固定延迟 RedProof 证明（[pipeline.md](pipeline.md)）；
  - 独立 `events` 后端实现 4 位写入门控（`1,067 → 415` 方块）与多时钟域（[events.md](events.md)）。
- **未完成**：
  1. 原生复合单元目前仅按**完整 2–3 输入顶层小模块**真值匹配，尚未实现**大型网表内部的自动子图识别与局部替换**；
  2. 自动流水线/重定时仅限纯前馈、拍数可对齐路径，不支持**反馈环、保持使能、常量初值或存储宏**；
  3. 局部时钟门控与多时钟域尚未并入**通用大型 SoC 综合路径**（当前仅限独立 `events` 后端、≤ 64 状态位、外部稳定拉杆），也不支持**自由运行的异步时钟源**。
- **验收**：同 RTL、预算与激励下对比方块数、体积、延迟（RT）、周期（GT）及活动更新（[constraints.md](constraints.md)、[activity.md](activity.md)），全部通过 LVS 与 RedProof。

### 2. 扩展 RTL 语义与模块复用　🟡 部分完成
- **原始现状**：不支持 `initial` 活跃初始化、异步复位、多时钟和锁存器（[rtl.md](rtl.md)）；大设计改外设需整片重布。
- **已落地**：
  - 静态常量上电初值贯通前端、RedProof、`parked-layout` 导出及 Java 冷启动（[rtl.md](rtl.md)、[implementation.md](implementation.md)）；
  - 内置 5 个外设 RTL 模板且全部 Java 26.4 `CLOSED`（[peripherals.md](peripherals.md)）；
  - 存储宏支持原位复用 `--reuse-macros`（[macro-export.md](macro-export.md)）；组合硬宏支持打包互联 `minechip link`（[logic-links.md](logic-links.md)）。
- **未完成**：
  1. `minechip link` 一次仅连接**两个单文件组合硬宏的一对端口**（合计 ≤ 10 输入位，不含多文件、头文件或非默认参数覆盖）；
  2. 尚不支持把**任意大型时序子模块（如整颗 CPU 核）**打包为黑盒硬宏并进行顶层增量编译（改外设仍需重布顶层）。
- **验收**：回读 `parked-layout` 初态与仿真首拍一致，`formal/equivalence.json` 记录初态假设；硬宏复用仅重验顶层互联与边界时序。

### 3. 离线 GT 级红石微仿真引擎　🟡 部分完成
- **原始现状**：[circuit_sim.py](../src/minechip/circuit_sim.py) 与 RedProof（[equivalence.md](equivalence.md)）仅验证**稳态二值逻辑**；瞬态故障须启动 Java 26.4（JDK 25 + Fabric）实测。
- **已落地**：`minechip simulate --gt` 与桌面 GT 波形视图（[gt-preview.md](gt-preview.md)），覆盖中继器 1–4 RT（2–8 GT）与侧锁、火把 60 GT 8 次烧毁、侦测器 2 GT 脉冲、铜灯、比较器及 `GLITCH` / `TORCH_BURNOUT` / `OBSERVER_BUSY` 告警。
- **未完成**：尚不支持 **RAM 写窗、双口/多口 SRAM 与混合存储宏**的逐刻事件仿真（存储阵列仍退回稳态仿真）。
- **边界**：仅作前置过滤器，`CLOSED` 签核仍以 Java 实机回读为准。

### 4. 等效墙钟频率联合 PPA 优化（周期 × 最大可加速倍率）　⬜ 未启动
- **现状**：[optimize.py](../src/rededa/synth/optimize.py) 目前将 `throughput`（周期优先）与 `quiet`（活动优先）割裂优化。实测中 69 格环振铁轨主干虽将周期从 `268 → 160 GT`，但邻居调用从 `479,580` 增至 `770,000`（`+60.6%`，[java26.csv](../benchmarks/improvements/java26.csv)）；大电路开启 `/tick rate` 加速时，高更新负载会拉低单核可持续最大 tick 速率 `R_max`，实际墙钟速度反而受限（类比芯片 TDP 功耗墙下的真实主频）。
- **方案**：
  1. **建立联合指标**：以等效墙钟频率 `f_eff = R_max / T_gt ≈ 1000 / (MSPT_base * T_gt + W_cycle)` 统一性能与更新负载，自动区分静态基线主导区（压 `T_gt` 优先）与动态更新主导区（压单拍加权更新代价 `W_cycle` 优先），并约束 `peak_per_gt` 单刻尖峰。
  2. **标定相对算力模型**：用 Java 26.4 实验室探针标定邻居调用、状态变化、铁轨/红石粉、方块实体与常加载区块的相对 MSPT 权重（硬件无关的相对成本，避免写死单机绝对主频）。
  3. **接入优化器与对比视图**：新增 `--objective wallclock`（或 `effective-hz`），结合 GT 预检预测的 `W_cycle`、区块数与 `T_gt` 选优；报告与 `minechip compare` 并列展示「20 GT/s 标称频率」「单拍更新效率」与「参考机满载等效 Hz」。
- **验收**：候选排序与 Java 26.4 满载加速实测趋势一致；报告严格区分离线估算、硬件无关能效指标与单机实测等效 Hz。

---

## 二、Minecraft 特性与红石工艺

### 1. 深挖原版高密度红石器件　🟡 部分完成
- **原始现状**：[weave26.json](../src/minechip/pdk/weave26.json) 将标准单元红石粉压至 0（TPS 稳，但密度与长距速度受限）。堆肥桶 ROM 实验（[vex-well.md](vex-well.md)）显示：局部多电平配合外部 1-bit 转换会吃掉收益，整机方块变化反增 **21.03%**。
- **已落地**：
  - 涂蜡铜灯单比特触发器：`TFF` `113 → 11`、`DFFE` `232 → 110` 方块，`TFF`/`DFF`/`DFFE` 已 `CLOSED`（[copper-storage.md](copper-storage.md)）；
  - 铁轨-侦测器快线用于 69 格外部输入（`39 → 12 RT`）、环振时钟主干（`268 → 160 GT`，[input-lines.md](input-lines.md)）及跨宏连线（`44 → 17 RT`，[logic-links.md](logic-links.md)）；
  - 独立 0–15 Hex 信号强度工艺（算术、比较、锁存、译码、16 选 1 等 8 项示例全部 `CLOSED`，[hex.md](hex.md)）。
- **未完成**：
  1. 铜灯触发器仅限**单比特直接输出、外部上升沿**的完整模块，尚未推广至**多位寄存器组、环振与通用综合流程**；
  2. 铁轨快线仅限受控无毛刺源，尚未支持带毛刺保护的**通用内部长连线与复位广播**；
  3. Hex 强度工艺仅接受专用 `minechip/hex-1` JSON（单条串联路径、≤ 32 级、最多 1 个锁存器），**尚不支持从通用 SystemVerilog 自动综合到 0–15 强度域**，也不支持分支数据流与多级模拟存储。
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

### 1. 包结构与文档一致性　🟡 部分完成
- **已落地**：清理了 [cells.md](cells.md) 等文档中残留的旧版 Yosys/Z3 默认描述，新增文档检查器 [check_docs.py](../tools/check_docs.py)；`src/rededa/` 已建立 `frontend/`、`synth/`、`pnr/`、`verify/`、`export/` 五个子包（35 个模块，含 `__init__.py` 共 40 个文件）。
- **未完成**：`src/rededa/` 顶层仍遗留 **118 个**历史模块尚未迁入对应子包（当前仍为「新代码入子包、旧代码留顶层」阶段）。

### 2. 开放自定义 PDK / 宏规范　✅ 已完成
- **已落地**：发布 `minechip/physical-cell-1` 规范与 `pdk pack / characterize / accept / accept-macro` 验收流水线（[community-pdk.md](community-pdk.md)），示例紫晶 `XOR2`、`led_map` ROM 与 `pixel_store` SRAM 均达到 Java 26.4 `CLOSED`（[weave26.json](../src/minechip/pdk/weave26.json)、[library.json](../src/minechip/pdk/library.json)）。

---

## 五、优先级路线图与剩余清单

### 原路线图完成情况

| 阶段 | 状态 | 摘要 |
| --- | :---: | --- |
| **短期** | ✅ | `/forceload` 与拼装数据包、Project/Run 分层与对比、报错跳转、多版本 `DataVersion` 配置、过期文档清理均已闭环 |
| **中期** | 🟡 | 桌面联动、`.minechip` 打包、2D 施工图、常量初值已完成；复合单元、铜灯存储、时钟门控、铁轨快线已单点 `CLOSED`，待泛化到通用大网表 |
| **长期** | 🟡 | 社区 PDK 规范已闭环；GT 预检、硬宏复用、Hex 工艺、`rededa` 分包已形成首期可用形态，待补齐下列剩余缺口 |

### 下一阶段待完成清单（🟡 项具体缺口）

| 对应条目 | 待完成工作 | 目标形态 |
| --- | --- | --- |
| 一.1 物理优化 | 复合单元自动子图匹配；流水线/重定时支持反馈、使能、初值与宏；门控/多时钟并入通用 SoC 流程与自由异步时钟 | 大型 SV 网表自动受益，不再限于完整小模块或独立 `events` 后端 |
| 一.2 硬宏复用 | 解除 `minechip link` 单对组合端口（≤ 10 输入位）与单文件限制，支持**大型时序子模块（如 CPU 核）黑盒打包** | 修改外设时无需重布顶层与核心 |
| 一.3 GT 微仿真 | 扩展 `simulate --gt` 覆盖 **RAM 写窗、双口/多口 SRAM 与混合存储宏** | 存储与逻辑在同一 GT 时间线上检查竞争与脉冲 |
| 二.1 原版器件 | 铜灯触发器推广至**多位寄存器组与环振**；铁轨快线支持带毛刺保护的**内部长连线/复位广播**；Hex 工艺支持**从 SV 自动综合**及分支/多级模拟存储 | 摆脱单比特/受控源/专用 `hex-1` JSON 的局限 |
| 四.1 包结构 | 将 `src/rededa/` 顶层遗留的 **118 个历史模块**渐进迁入 `frontend/`、`synth/`、`pnr/`、`verify/`、`export/` | 保持兼容导出并收敛扁平目录 |
| 一.4 等效墙钟 PPA（⬜） | 标定相对 MSPT 权重，新增 `--objective wallclock`（联合 `T_gt`、`W_cycle`、区块基线与 `peak_per_gt`），在报告与 `compare` 展示标称/能效/等效 Hz | 自动按瓶颈体制权衡周期与更新负载，贴近 `/tick rate` 满载加速体验 |
