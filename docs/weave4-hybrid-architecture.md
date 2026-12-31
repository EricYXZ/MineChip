# Weave 4 数模混合架构与五代对比方案

本方案基于已封板的 1-bit 无粉工艺实证结论，正式启动 **Weave 4（4-bit Hex 存算 + 1-bit Weave 3 控制）数模混合红石 EDA** 研发，并最终以默认冷编译产出的 `PicoRV32` 完成**五代同源横向对比**。

## 背景与核心架构决策

Weave 3（分支 `weave3/physical-breakthrough` 提交 `0b6a9e0`，详见 `docs/weave3-physical-results.md`）已将 1-bit 无粉静态工艺推至天花板：`PicoRV32` 达 144 区块、545,726 方块、`191 × 284 × 207`、体积 11,228,508、板钟 888 GT、每拍 521,770 次邻居调用、洁净 ABBA **5.278 Hz**、均衡度 85.13%，但转发占比仍锁死在 **91.72%**。随后 116 个独立 JVM 的系统筛选（`docs/weave4-relay-experiments-results.md`，按 [weave4-relay-experiments.md](weave4-relay-experiments.md) 执行）相继证伪了荧石光照钳位、活塞粘液推杆、气泡柱、倒置瀑布流与二值位切片局部优化，唯独 **B3 端到端 4-bit Hex 存算一体原型**取得压倒性胜利：

- 方块 `2,489 → 551`（**-77.9%**）
- 每事务邻居调用 `30,492 → 3,981`（**-86.9%**）
- 单 GT 变化峰值 `41 → 12`（**-70.7%**）
- 服务端 `GT/s` `23,756 → 24,747`（**+4.2%**）
- 等效事务频率 `59.98 → 100.09 Hz`（**+66.9%**，四对全胜，0 额外跳变，三轮冷重载 `CLOSED`）

**Weave 4 核心架构决策：数模混合（Hybrid 4-bit Hex + 1-bit Weave 3）**，绝不做盲目的全片纯模拟化：

- **4-bit Hex 域（比较器信号强度 0–15，参考 [hex.md](hex.md)）**：承载规则宽字存储（RAM、寄存器堆、ROM）、宽数据总线、宽 MUX 及带进位链的加减法数据通路，将 32 位压缩为 8 条物理轨道。
- **1-bit Weave 3 域**：保留状态机、指令译码、写使能、条件标志与按位布尔逻辑，复用成熟三维布线与字级共享时钟门控。
- **无毛刺域边界**：Hex 与 Binary 之间严格通过同步锁存 / 使能门控隔离，彻底杜绝跨城毛刺传播。

长期红线不变：100% 通用化（[audit_generality.py](../tools/audit_generality.py) 0 违规且随机重命名逐块一致，见 [weave3-general-architecture.md](weave3-general-architecture.md)）、全自研 EDA 算法（[redstone-algorithms.md](redstone-algorithms.md)）、独立混合域 LVS + `RedProof` + 洁净单机（`≤ 10%` 波动，见 `tools/quiet_host.py`）Java 26.4 ABBA + BAAB 与冷重载 `CLOSED`（见 [wallclock.md](wallclock.md)）。

## Stage 0：主干封板与环境准备

1. 确认 `weave4/relay-experiments` 收口并归档全部筛选记录后，将已全量签核的 `weave3/physical-breakthrough`（`0b6a9e0`）合并回 `main`。
2. 跑通全套仓库门禁：`tools.check_docs`、`tools.check_repository`、`tools.audit_generality`、`ruff check`、桌面端 Release 构建及 `tools.weave3_replay`。
3. 从干净基线切出正式研发分支 `weave4/hybrid-eda`，隔离后续开发与历史基准。

## Stage 1：三大混合核心构件微基准门禁（先实证、再建编译器）

全部构件须沿用 B3 严苛门禁：**独立 4-bit / 1-bit 反提 LVS + 含内部支路（防遮蔽漏检）的全端点 `RedProof` + 3 轮 Java 26.4 冷重载 `CLOSED` + 洁净单机正反序 ABBA + BAAB（同板波动 `≤ 10%`、0 额外毛刺）**。任一构件未显著胜过等价 Weave 3 二值版须立即停损重设计，严禁带伤接入整片。

### M1. 跨位片进位回绕 8-bit / 32-bit Hex ALU

- 突破 B3 仅支持模 16 饱和加减的局限，实现无符号与补码回绕加减 `(a + b + cin) mod 16`、跨位片进位/借位传播及零/负/溢出标志。
- 对照等价 Weave 3 二值 32 位加减器：要求方块数、邻居调用、延迟与事务 Hz 同步净赢。

### M2. 4-bit Hex 多字存储阵列与可原位热刷写 Hex ROM

- 实现 1 单元存 4 bit 的多字 Hex RAM / 双读寄存器堆（带共享字级写门控）以及免重布线原位盲刷写、支持自由指令开放插口证明的 Hex ROM。
- 对照等价 Weave 3 二值阵列：要求方块、总线轨数与邻居调用显著下降，且三轮冷重载 100% 保持 0–15 全部强度值。

### M3. 无毛刺同步数模域桥接（Hex ↔ Binary）

- 覆盖 `32-bit Hex → 1-bit` 按位布尔/条件分支与 `1-bit 控制/立即数 → 4-bit Hex` 打包写回。
- 在全组合激励下验证 0 额外毛刺，并精确测量跨域编解码延迟与邻居调用成本，直接喂给 Stage 2 自动域划分器作为真实成本参数。

## Stage 2：通用数模混合编译器与中型全栈验证

1. **纯拓扑自动混合域划分（零设计特化）**：依据网表位宽（`≥ 4 bit` 规则存储、寄存字、宽 MUX、连续加减链）与 Stage 1 实测成本自动划分 Hex 域与二值域；对跨域不划算的小设计自动保留纯 Weave 3。
2. **统一 3D 混合布图布线与发射**：4-bit 比较器束状走廊与 Weave 3 二值三维网格共存于统一固定外框立方体，垂直方向继续复用已准入 `wall` 墙柱下行与字级共享时钟门控。
3. **联合独立 LVS 与 `RedProof`**：升级生产 `lvs.py` 与 `RedProof`，仅从实体方块同步反提 1-bit 二值图与 4-bit 强度图（含内部掩码支路检查），对同源 RTL 完成全量等价证明。
4. **中型门槛（`micro8s`）**：默认 `minechip <rtl>` 在 `micro8s` 上通过独立 LVS、`RedProof`、随机重命名逐块一致、Java 26.4 双轮 `CLOSED` 与洁净 ABBA + BAAB，相对 `0b6a9e0`（129,142 块、1,204 GT、571,741 调用/拍、5.73–5.93 Hz）取得明确净胜后，方准进入 Stage 3。

## Stage 3：`PicoRV32` 默认冷编译与五代同源横向大对比

### 多架构泛化与验证闭环

- 默认入口 `minechip <rtl>`（无专属参数、无手写外框、无离线检查点）全链路通过 `≥ 5` 类 RTL（组合、控制器、多存储、`micro8s`、`SERV`、`VexRiscv`、`PicoRV32`），全员 Java 26.4 双轮 `CLOSED`。
- `PicoRV32` 额外通过：247 个标识符及全部文件名随机置换逐块一致、`PYTHONHASHSEED` 双种子确定性复现、`ram.S` 原位热刷写 40 拍盲测与 1,809 位开放 ROM 插口证明（同步更新验收校验逻辑，沿用 [weave3_acceptance.py](../tools/weave3_acceptance.py) 的证据签名标准）。

### 五代同源 `PicoRV32` 横向演进与 Weave 4 硬验收目标

*(Gen 3 基线见 [stacked-results.md](stacked-results.md)；Weave 3 基线见 `docs/weave3-physical-results.md`。)*

| 指标 | Gen 1 初代 | Gen 2 紧凑 | Gen 3 stacked | Weave 3 (`0b6a9e0`) | Weave 4 验收目标 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 加载区块 | 1,504 | 829 | 336 | 144 | `≤ 100`（力争 `80–96`） |
| 电路方块 | 2,610,171 | 1,599,059 | 716,419 | 545,726 | `≤ 350,000`（再降 `≥ 35%`） |
| 包围盒体积 | 60,016,000 | 24,958,941 | 18,820,635 | 11,228,508 | `≤ 7,500,000` |
| 板钟周期 (GT) | 3,616 | 1,756 | 1,292 | 888 | `≤ 700 GT` |
| 每拍邻居调用 | — | 1,511,252 | 838,228 | 521,770 | `≤ 320,000`（再降 `≥ 38%`） |
| 满载实机 Hz | 0.399 | 0.880 | 3.116 | 5.278 | `≥ 7.5–10.0 Hz`（同机四对全胜） |
| 转发节点占比 | — | — | 93.45% | 91.72% | `≤ 80–85%`（并列披露 1/4-bit 口径） |
| 跨层均衡度 / 离群率 | — | — | 78.45% / 0% | 85.13% / 0% | `≥ 85%` / `0%`（偏斜 `0 GT`） |

### 最终交付物

- 五代同源横向对比报告 `docs/weave4-picorv32-comparison.md`（完整记录所有代际实测值、成功与失败迭代及方法学边界）。
- 同比例正交三视图三维渲染对比（左 Weave 3 `0b6a9e0`，右 Weave 4）。
- 便携离线重放器与全套归档证据，覆盖冷编译、双轮 `CLOSED`、洁净 ABBA + BAAB 与盲测。
- 全仓库门禁全绿：`pytest`、`ruff check`、`tools.check_docs`、`tools.check_repository`、`tools.audit_generality` 与桌面端 Release 构建。
