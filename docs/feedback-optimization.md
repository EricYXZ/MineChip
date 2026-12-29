# 小型时序电路的映射与时钟接线

目标是在快速搜索中减少重复逻辑和引脚接线。对于最多 128 个逻辑节点、输入和状态合计最多 12 位的时序电路，默认映射器使用[有界多输出重综合](../src/rededa/pnr/native_refine.py)比较完整的组合切面真值。只有门数减少、早排和晚排均不增加预计占地、体积或延迟，并且两种排程的布线成本估计均至少减少四分之一时，才先布置新映射。若布局、提取或硬约束不通过，继续尝试原始映射。`candidates.json` 的 `cover_screen` 记录筛选依据，最终尺寸和时序来自方块。

单列前置板钟把手动时钟插口移到距首弯两格的位置，保留中间的隔离中继器，移除最外侧两列接线和支撑。检查点保存 `tight_spine`。重放旧检查点或显式选择旧映射时保持原来的引脚位置。网格、专用灯阵、指定活动优化和已有检查点不参加这项快速映射筛选。

## 4 位 BCD 计数器

下面三份独立构建使用同一份 [bcd_counter.sv](../examples/clocked/bcd_counter.sv)，原生前端、RedProof、同一工艺、种子 17、快速搜索、350 次布线迭代上限、相同激励和状态序列。基线与均衡版均执行两次排程和布局尝试。吞吐版复用相同放置，对比侦测器竖列和关键路径墙柱两种实现，按反馈捕获约束选钟。

| 已验收项目 | 原先快速映射 | 新版均衡 | 吞吐率优先 |
| --- | ---: | ---: | ---: |
| 外形 X × Y × Z | 23 × 38 × 15 | 19 × 38 × 15 | 19 × 39 × 15 |
| 方块 | 1,151 | 928 | 1,195 |
| 包围盒体积 | 13,110 | 10,830 | 11,115 |
| 最长结构延迟 RT | 108 | 103 | 74 |
| 手动采样等待上限 GT | 244 | 234 | 176 |
| 板钟实测周期 GT | 248 | 236 | 132 |
| 重载轮累计方块变化 | 32,914 | 28,902 | 25,206 |
| 重载轮邻居更新调用 | 561,900 | 489,084 | 446,820 |
| 重载轮单刻变化峰值 | 17 | 17 | 133 |

每份板都通过了方块提取、逻辑等价、原版存档回读、两轮独立加载各 262 个稳定样本，以及板钟启动、暂停、恢复共 24 个上升沿的测试，验收状态为 `CLOSED`。表中更新量来自最后一次独立加载的手动引脚测试。GT 离线模型的十拍计数预测为原版 4,236 次、均衡版 3,720 次，设备范围和激励均与表中实测不同。

均衡版方块数减少 19.4%，占地和体积均减少 17.4%。吞吐版周期短 46.8%，但同步变化的墙柱推高了单刻峰值。对服务器瞬时负载敏感时应先测试均衡版。数据只覆盖该例的工艺和激励，不承诺每份 RTL 都有相同收益。筛选中还观察到交通灯的某种重综合映射虽然减小体积，却让延迟从 124 RT 增至 129 RT，因此保留保守的双排程门槛。最终默认快速模式下交通灯为 1,844 方块和 123 RT，移位灯为 1,547 方块和 106 RT，这两份仅作离线对照。

## 复现与核对

~~~powershell
uv run minechip examples/clocked/bcd_counter.sv --clock-source ring --effort fast --mapper cut4d --out build/bcd-old
uv run minechip examples/clocked/bcd_counter.sv --clock-source ring --effort fast --out build/bcd-new
uv run minechip examples/clocked/bcd_counter.sv --clock-source ring --effort fast --objective throughput --cycle capture --out build/bcd-fast
uv run minechip compare build/bcd-old build/bcd-new --matched
uv run minechip simulate build/bcd-new --gt --steps 10
~~~

要重现实测，按[实验环境说明](runtime.md)准备本机 Java 26.4，依次为每个目录执行 `minechip release 目录 --no-install --runs 2` 和 `minechip verify 目录 --rtl`，再执行对比命令。没有实测时对应字段显示短横线。`--matched` 会检查顶层、源文件、RTL 摘要、工艺、激励、状态序列和搜索预算；`--json` 返回材料差值及输入摘要。比较命令只读已有报告，不能代替签核复核。
