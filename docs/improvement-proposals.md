# MineChip 改进建议与演进路线

> 基于 MineChip v2.1.0。围绕「可验证、可搭建、可运行的红石 EDA」定位，从电路设计、Minecraft 特性、用户体验和软件工程四个维度整理改进项。

## 交付与核验

本轮按提案分项验收。原始数字保留在下文，当前实现、测量口径与使用限制见[结果记录](optimization-results.md)。点击表中的入口可直接查看做法和复现命令。

| 原提案 | 已交付的功能 | 复核入口 |
| --- | --- | --- |
| 一·1 电路开销与周期 | 原生复合单元、重定时、自动流水、独立时钟与局部门控 | [单元图鉴](cells.md) · [流水](pipeline.md) · [实测对照](feedback-optimization.md) · [独立时钟](events.md) |
| 一·2 RTL 与复用 | 常量上电、异步常量复位、透明锁存器、固定存储及逻辑宏、五个常用外设 | [RTL](rtl.md) · [存储宏](macro-export.md) · [组合硬宏](logic-links.md) · [外设模板](peripherals.md) |
| 一·3 逐刻仿真 | 侧锁、火把烧毁与恢复、侦测器、铜灯、比较器、竞争告警，波形回到版图 | [逐刻模型与工作台](gt-preview.md) |
| 二·1 原版器件 | 铜灯翻转与写入、复位和时钟快线、跨宏传输、端到端 0–15 强度 | [铜灯](copper-storage.md) · [铁轨主干](input-lines.md) · [强度电路](hex.md) |
| 二·2 目标版本 | Java 26.4、1.21.4、1.21.1、1.20.4 的 DataVersion、器件能力和 NBT 回读 | [版本与原版升级校验](implementation.md) |
| 二·3 施工运行 | 加载范围、锚点、模拟距离、原料折算、换色与三种旋转，变换后复核 | [施工与导出](implementation.md) |
| 三·1 调试联动 | 电平叠加、关键路径与反例、信号回标、编辑期诊断与日志直跳 | [像素风工作台](studio.md) · [源码与波形定位](gt-preview.md) |
| 三·2 工程管理 | 工程与运行分层、历史清理、构建对比和可选依赖内嵌 | [工程管理](studio.md) |
| 三·3 搭建引导 | 正交分层图、可保存的逐层进度、一键拼装，三个方向的分片接缝均完成实机回读 | [实装流程](implementation.md) |
| 三·4 跨平台 | 本机静态报告、分层施工图、按位置显示 CLI 原因与修复建议 | [离线对照与复现](../benchmarks/improvements/README.md) · [错误诊断](../src/minechip/diagnostics.py) |
| 四·1 工程整理 | 五个子包、兼容导入、原生引擎文档和自动核对 | [代码与验证记录](optimization-results.md) · [文档检查](../tools/check_docs.py) |
| 四·2 社区工艺 | 工艺、单元、ROM 和 SRAM 接口规范，提取、重证与隔离游戏试验 | [PDK 接入](community-pdk.md) |

**验收范围。** Java 26.4 实机与磁盘回读通过的工程才标为 `CLOSED`。独立时钟按外部稳定操作协议使用。旧版目标经过格式、方块能力和原版升级检查，未在旧版客户端上运行。新一组 20 个工程的[实测表](../benchmarks/improvements/java26.csv)附有源码、物理逻辑、装配命令和采样计划摘要。

## 基线

MineChip 已完成全流程自研闭环（[redstone-algorithms.md](redstone-algorithms.md)、[physical.md](physical.md)）：MineChip HDL → 自研布局布线 → LVS 提取 → RedProof 等价证明；严格区分 `LAYOUT_PROVED`（离线证明）与 `CLOSED`（Java 26.4 实机回读）；导出顺序为 Litematica → 原版 NBT（超 48 格分片）→ 可选世界 ZIP（[implementation.md](implementation.md)），配套原生 WPF 工作台（[studio.md](studio.md)）。

后续重点：**压低物理开销与周期、贴合原版红石与施工场景、打通源码到 3D 实物的调试闭环、降低跨平台与协作门槛。**

---

## 一、电路设计与 EDA 架构

### 1. 压缩物理开销与时钟周期
- **现状**：4 位 `bcd_counter` 占 **1,151 方块**（`23 × 38 × 15`）、周期 **248 GT**（约 12.4 s/拍，[studio.md](studio.md)）；`FA` 夹具 **238 方块 / 34 RT**，`DFF_WALL` **132 方块**，且 `XOR2`/`MUX2`/`FA` 在 [cellbook.py](../src/rededa/cellbook.py) 中仍由基本门分解（[cells.md](cells.md)）；`vex_snake` 整机 **795,060 方块**、周期 **1,796 GT**（约 90 s/拍）。
- **方案**：
  1. **原生复合单元**：为 `XOR2`、`MUX2`、`HA`/`FA`、`AOI21`/`OAI21` 及比较器设计紧凑硬单元（如利用比较器减法模式实现单级 `A & ~B` 与阈值比较），削减分解层级与布线体积。
  2. **重定时与自动流水线**：利用三维空间充裕的特性切分长组合路径，扩展 RedProof 支持固定拍数延迟的等价证明，缩短板钟周期。
  3. **局部时钟门控与多时钟域**：当前仅支持单上升沿时钟（[rtl.md](rtl.md)）。将 `always @(posedge clk) if (en)` 综合为受控时钟门控（须检毛刺与写窗），减少空闲翻转与邻居更新。
- **验收**：同 RTL、预算与激励下对比方块数、体积、延迟（RT）、周期（GT）及活动更新（[constraints.md](constraints.md)、[activity.md](activity.md)），且全部通过 LVS 与 RedProof。

### 2. 扩展 RTL 语义与模块复用
- **现状**：不支持 `initial` 活跃初始化、异步复位、多时钟和锁存器（[rtl.md](rtl.md)）；大设计改外设需整片重布。
- **方案**：
  1. **上电常量初值**（如 `reg [7:0] x = 8'h5A;` / 静态 `initial`）：在导出 `parked-layout`（[implementation.md](implementation.md)）时直接将初态写入铜灯/火把方块，省去复位门电路。
  2. **层次化硬宏与增量编译**：基于 [macro-export.md](macro-export.md)，把已签核子模块打包为带固定引脚、禁布区与时序黑盒的硬宏，支持「改外设不动核」。
  3. **常用外设 RTL 库**：内置七段数码管译码、按键去抖、双口帧缓冲接口、串口与分频器模板。
- **验收**：回读 `parked-layout` 初态与仿真首拍一致，`formal/equivalence.json` 记录初态假设；硬宏复用仅重验顶层互联与边界时序。

### 3. 离线 GT 级红石微仿真引擎
- **现状**：[circuit_sim.py](../src/minechip/circuit_sim.py) 与 RedProof（[equivalence.md](equivalence.md)）仅验证**稳态二值逻辑**；瞬态故障须启动 Java 26.4（JDK 25 + Fabric）实测。
- **方案**：用 Python/C++ 实现轻量 GT 级仿真器，模拟中继器 1–4 RT（2–8 GT）延迟与侧锁、火把 1 RT 翻转及「60 GT 内翻转 8 次烧毁」、侦测器 2 GT 脉冲与重触发、铜灯翻转与比较器减法模式，接入桌面仿真与波形页展示竞争毛刺与烧毁告警。
- **边界**：仅作前置过滤器，`CLOSED` 签核仍以 Java 实机回读为准。

---

## 二、Minecraft 特性与红石工艺

### 1. 深挖原版高密度红石器件
- **现状**：[weave26.json](../src/minechip/pdk/weave26.json) 将标准单元红石粉压至 0（TPS 稳，但密度与长距速度受限）。堆肥桶 ROM 实验（[vex-well.md](vex-well.md)）显示：局部多电平配合外部 1-bit 转换会吃掉收益，整机方块变化反增 **21.03%**。
- **方案**：
  1. **涂蜡铜灯原生 `T-FF / DFF`**：利用 1.21+ 铜灯单格翻转与保持能力，替代部分 132 方块级的 `DFF_WALL` 主从锁存器。
  2. **长距受控快线**：对时钟主干、复位广播与跨宏长连线引入动力铁轨+侦测器链（每段 9 格仅 1 RT，无红石粉更新风暴）或受控瞬时中继，压缩板钟周期。
  3. **端到端模拟信号强度（SS 0–15）模式**：避免局部 ADC/DAC 损耗，探索全链路 Hex 域的可选工艺（4-bit 比较器加减、模拟锁存器、16 选 1 译码）。
- **验收**：实测支撑、朝向、脉宽、复原与重载行为，纳入 `physical.json` 提取规则；同时报告方块数、延迟、单刻峰值与累计变化量（区分预测与实测）。

### 2. 多版本 Target Version Profile
- **现状**：硬绑定 Java 26.4（`DataVersion 5136`，[implementation.md](implementation.md)），多数玩家与服务器仍停留在 `1.20.4`、`1.21.1`、`1.21.4`。
- **方案**：将 [litematic.py](../src/rededa/litematic.py) 与 [structure_nbt.py](../src/rededa/structure_nbt.py) 中的 `DataVersion`、方块 ID 与属性映射抽象为可切换 Profile；对缺失新方块的旧版（如 `1.20.4` 无铜灯）提供能力矩阵、回退到锁定中继器或显式报错。
- **验收**：各支持版本具备 NBT 校验用例，`implementation.json` 记录目标 `DataVersion` 与实际工艺。

### 3. 玩家搭建与运行实用特性
- **区块加载指引**：导出附带 `/forceload add` 命令、推荐区块加载器锚点坐标与最低模拟距离提示（弥补投影不含加载票据的限制）。
- **生存成本与色块替换**：材料统计折算基础原料（原木、铁锭、红石粉、石英、铜锭、粘液球等）；支持一键替换非电气外观色块（如羊毛/混凝土），替换后重跑 LVS。
- **90° / 180° / 270° 旋转导出**：正确重映射中继器、侦测器、楼梯、拉杆、火把等方向属性，旋转后重跑物理提取与引脚更新。

---

## 三、用户使用体验（桌面端 & CLI）

### 1. 打通「RTL ↔ 3D 版图 ↔ 仿真/波形 ↔ 签核」联动
- **现状**：跨视图调试仍依赖手动查坐标；[CodeEditor.cs](../desktop/MineChip.Desktop/Views/CodeEditor.cs) 尚无编辑期语法诊断与错误直跳。
- **方案**：
  1. **3D 版图实时电平**：仿真拨杆或推钟后，在 [ChipViewport.cs](../desktop/MineChip.Desktop/Views/ChipViewport.cs) 高亮通电火把、中继器、红石灯及铜灯/墙柱状态。
  2. **关键路径与反例 3D 高亮**：渲染最长时序路径坐标与 `formal/counterexample.json` 输入锥节点，点击反标回 RTL 信号与行号。
  3. **静态诊断与日志跳转**：后台轻量检查括号、位宽及锁存器风险并标记；支持点击构建日志 `file:line` 跳转源码。

### 2. 优化工程迭代与依赖管理
- **现状**：每次编译均在 `build/desktop-projects` 新建平铺目录；`.minechip` 不嵌入头文件、ROM 初值与 CSV 激励（[studio.md](studio.md)）。
- **方案**：
  1. **Project / Run 分层**：同一工程集中管理历史构建，支持一键清理旧缓存。
  2. **Run 对比视图**：并排比较两次构建的方块数、尺寸、区块数、延迟、周期、材料差异及证明/约束状态。
  3. **`.minechip` 可选 Bundle 模式**：除 JSON 快照外，支持将小型 `.svh`/`.hex`/`.mem`/`.csv` 一并打包为单文件（带体积与路径安全上限），便于分享与复现。

### 3. 强化玩家施工引导
- **现状**：超 `48 × 48 × 48` 需手动拷贝 `generated/` 并按 `placements.csv` 逐个放结构方块（[implementation.md](implementation.md)）；无模组手搭时，纯 3D 视图难以辨清中继器档位与密集朝向。
- **方案**：
  1. **2D 正交分层施工图**：标注坐标刻度、朝向箭头与中继器档位（1–4），支持逐层勾选并保存进度。
  2. **一键拼装数据包**：超 48 格分片时额外导出含 `pack.mcmeta`、`generated/` 与 `.mcfunction` 的数据包，在基准点执行一条命令即可按序放置并保持 `RUN`/`CLK` 停钟。

### 4. 跨平台与 CLI 体验
- **非 Windows 一等入口**：维护 WPF 桌面端的同时，完善 `src/minechip/web/` 离线静态报告，服务 Linux/macOS 与 CI（桌面端仍保持纯本地、无 HTTP 服务）。
- **可操作 CLI 诊断**：编译失败（语法、锁存器、拥塞、超预算）时统一输出「位置 + 原因 + 建议」（如超预算差值及推荐的 `--objective`/`--effort`）。

---

## 四、软件工程与生态

1. **包结构与文档一致性**：将 100+ 文件扁平组织的 `src/rededa/` 渐进拆分为 `frontend/`、`synth/`、`pnr/`、`verify/`、`export/`（保留顶层兼容导出）；同步清理文档中残留的旧版 Yosys/Z3 描述（如 [cells.md](cells.md) 与 [redstone-algorithms.md](redstone-algorithms.md) 的表述偏差），并在 `tools/` 增加文档检查。
2. **开放自定义 PDK / 宏规范**：基于 [weave26.json](../src/minechip/pdk/weave26.json) 与 [library.json](../src/minechip/pdk/library.json) 发布单元接入规范（接口、支撑/朝向、禁布区、时序弧、LVS 与实机标准），用 `cellbook` + `RedProof` + `lab` 自动验收社区提交的紧凑/高速宏。

---

## 五、优先级路线图

| 阶段 | 重点任务 | 涉及模块 / 文档 | 预期收益 |
| --- | --- | --- | --- |
| **短期** | `/forceload` 与分片拼装数据包；Project/Run 分层、对比与报错跳转；多版本 `DataVersion` 配置；清理过期 Yosys/Z3 文档 | [litematic.py](../src/rededa/litematic.py)、[structure_nbt.py](../src/rededa/structure_nbt.py)、[CodeEditor.cs](../desktop/MineChip.Desktop/Views/CodeEditor.cs)、[cells.md](cells.md) | 降低施工落地成本与日常迭代摩擦 |
| **中期** | 3D 实时亮灯与关键路径/反例高亮；原生复合单元、铜灯触发器与铁轨-侦测器快线；`initial` 常量初值与时钟门控；`.minechip` 打包与 2D 施工图 | [weave26.json](../src/minechip/pdk/weave26.json)、[cellbook.py](../src/rededa/cellbook.py)、[ChipViewport.cs](../desktop/MineChip.Desktop/Views/ChipViewport.cs)、[rtl.md](rtl.md) | 明显压缩面积/周期，调试所见即所得 |
| **长期** | 离线 GT 级红石微仿真；硬宏打包与增量编译；`src/rededa/` 分包与静态报告完善；社区 PDK/宏自动验收生态 | [circuit_sim.py](../src/minechip/circuit_sim.py)、[macro-export.md](macro-export.md)、[library.json](../src/minechip/pdk/library.json)、`src/rededa/`、`src/minechip/web/` | 支撑更大红石 SoC，形成开源 PDK 飞轮 |
