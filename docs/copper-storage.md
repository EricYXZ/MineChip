# 铜灯触发器与单比特写入门控

在「RTL → 综合 → 红石映射」选择「铜灯触发器」。带高有效使能的单比特也能直接勾选「单比特写入门控」。时钟源设为外部，布局拓扑用自动，引脚用周边模式。命令行可直接运行两个例子。

```powershell
minechip examples/clocked/bulb_toggle.sv --mapper bulb --out build/toggle
minechip simulate build/toggle --gt --steps 3
minechip examples/clocked/gated_bit.sv --clock-gating --out build/gated
minechip simulate build/gated --inputs '{"en":1,"d":1}' --gt --steps 2
minechip pdk --cell TFF_BULB --cell TFFE_BULB --cell DFF_BULB --cell DFFE_BULB --out build/copper
```

第一个例子从 0 开始，推三拍后为 1。第二个例子连续写入两次 1，只有第一次使铜灯翻转。使用外部 STEP 时，先设置数据和使能并等待 `report.json` 的 `period_gt`，再分别保持高、低相各至少同样的时间。该值是手动操作的保守等待窗口。

## 物理开销

下表按「主从墙柱 → 铜灯」列出同一位 RTL、相同采样序列、相同预算下的离线结果。两侧均以 `--clock-source external --effort fast --objective compact` 编译。对照组使用 `--mapper factor --topology matrix --return-path wall`。包括真实拉杆、接线、支撑和输出灯。

| 图鉴名 | 捕获条件 | 方块 | 体积 | 最长延迟 RT | 等待 GT | 写窗用例 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| TFF_BULB | 每次翻转 | 113 → 11 | 1,260 → 16 | 26 → 3 | 80 → 64 | 2 |
| TFFE_BULB | en 时翻转 | 221 → 34 | 3,564 → 154 | 40 → 6 | 108 → 64 | 8 |
| DFF_BULB | 写入 d | 132 → 95 | 1,260 → 858 | 16 → 21 | 64 → 70 | 8 |
| DFFE_BULB | en 时写入 d | 232 → 110 | 3,564 → 1,056 | 34 → 23 | 96 → 74 | 32 |

普通 DFF 减少 37 个方块，代价是多 5 RT 延迟。保留默认映射时，编译器不会自动把板载时钟替换为外部 STEP。

## Java 26.4 回读

四组对照的八个工程均通过放置、重载、`verify --rtl` 和 `compare --matched`，状态为 `CLOSED`。活动记录取自重载轮的整块夹具，箭头左侧是主从墙柱，右侧是铜灯。DFFE 的 500 次变化中包含 8 次铜灯状态更新，通电和断电分别计数。

| 夹具 | 回读样本 | 累计变化 | 邻居调用 | 单刻峰值 |
| --- | ---: | ---: | ---: | ---: |
| TFF_BULB | 2 × 10 | 136 → 18 | 1,708 → 160 | 9 → 2 |
| TFFE_BULB | 2 × 18 | 378 → 98 | 6,400 → 908 | 17 → 4 |
| DFF_BULB | 2 × 26 | 424 → 290 | 5,336 → 3,124 | 9 → 4 |
| DFFE_BULB | 2 × 42 | 1,062 → 500 | 17,444 → 5,752 | 17 → 4 |

矩阵墙柱的 D 端中继器在时钟稳定后才放置。若后端导体上电时已经为高，它可能一直等不到第一次邻居更新。编译器从实际初始电路求出该中继器的电平，安装时一并设置。上表的主从 TFF 已用修正后的装配顺序重新验收。

## 核对写入窗口

- [布局生成器](../src/rededa/pnr/bulb.py)按完整真值识别输入角色。直接翻转用中继器驱动铜灯。带条件的写入由侧锁中继器保存禁止信号。当需要保存数据时，两个减法比较器分别算出 D 和 Q 的差，只有目标值不同且允许写入时才送电。
- [物理提取](../src/rededa/verify/bulb.py)以实际铜灯为状态切点，读取比较器、使能、侧锁和时钟路径。检查时钟后端经过 3 RT，锁定经过 4 RT，下降沿撤去写入电平后才允许掩码改变。通过 RedProof 检查实际提取的下一状态与 RTL 一致。
- `closure.json` 的 `timing.gate_check` 在离线签核时穷举 Q、建立阶段输入和高相输入。高相锁定后与下降沿前各改变一次数据，检查门控输出的边沿时刻、翻转次数、读出和撤销。Java 验收再独立检查每次铜灯通电、熄电、存储值与重载。
- 支持[静态上电初值](rtl.md)。目前只接收单个状态位直接输出、单一外部上升沿的完整模块。`--clock-gating` 要求高有效使能。多位寄存器门控、独立时钟和异步复位可使用[独立时钟模式](events.md)。直接铜灯单元不接入生成时钟和环振。目标版本缺少铜灯时明确拒绝导出。
