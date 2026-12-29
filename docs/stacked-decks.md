# PicoRV32 立体布线与复现

本轮在同一套 [RV32I RTL](../examples/picorv32/pico_board.sv) 上重建了计算网格和存储端口网格。选中的九级写入网格把整板压到 **716,419 方块、336 区块、305 × 201 × 307 格、1,292 GT**。包围盒体积为 18,820,635 格。[逐阶段记录](../examples/picorv32/evidence/stacked-refinement.json)保留了两张布线网格的步数、时序投影、阻塞数和最终物理候选的提取数据。

## 复现选中路线

在仓库根目录运行以下命令。输出路径必须空闲，脚本会拒绝覆盖已有路线或报告。

```powershell
.venv/Scripts/python.exe -m examples.picorv32.refine_die --fold-ingress --out build/rebuild/route.json --report build/rebuild/refinement.json
```

[种子生成器](../examples/picorv32/compute_seed.py)默认用 `grouped` 映射、6 位铜灯、153 × 149 × 27 网格、种子 27、790 轮和密度目标 4.75。第三个网格参数为寄存器列数。重放已有种子可指定 `--seed-route`。对照时可将冷启动与末级折叠拆开，保留同一份主网格。

```powershell
.venv/Scripts/python.exe -m examples.picorv32.refine_die --out build/rebuild/base.json --report build/rebuild/base-report.json
.venv/Scripts/python.exe -m examples.picorv32.refine_die --refined-route build/rebuild/base.json --fold-ingress --out build/rebuild/folded.json --report build/rebuild/folded-report.json
.venv/Scripts/python.exe -m examples.picorv32.refine_die --refined-route build/rebuild/base.json --fold-ingress --ingress-passes 3 --out build/rebuild/three-cuts.json --report build/rebuild/three-cuts-report.json
```

上面三次重建的紧凑 JSON 文件均做过 SHA-256 比对。最后一行是额外三轮下层切割的实验版。发布流程重新格式化了选中的 JSON，因此另记录发布文件摘要。两份选中路线解析后每个字段和坐标都相同。

| 路线 | SHA-256 |
| --- | --- |
| 十一级对照 | `f015d94fa161b2adfbcdb57b3c89615f4d249315c57057e6baad8c770f4ac2eb` |
| 九级折叠，选中 | `1392f8a992131115f0af33cb0e821a3332c6b9c27ab7eb87364a033a42e1d7bd` |
| 九级折叠，额外三轮切割 | `a7a40e2b89e2f642653118ba8b1a528df60eedaf14e1e0da365b481bd88abf51` |
| 选中路线的发布文件 | `ef30f86846a12c7b3d5684093e0d7043d435036040ce0f8c6c2908c0872d1bc0` |

## 如何缩短三维通路

1. [布图](../src/rededa/pnr/near_place.py)把寄存器堆和 RAM 的 Q 面抬到计算首层下方 16 格。两个存储宏保留独立的位线与写入门。最低时钟插口位于首层下方 48 格，根部再低 4 格，留出完整反相器对。六个铜灯按独立时钟高度接入。
2. [计算调度](../src/rededa/pnr/clustered.py)将 525 个计算寄存器分到第 6、12、18、24 层，分别有 55、127、195、148 位。H 树分支分别补偿 42、28、14、0 RT。根部到锁线插入延时为 185 RT，提取偏斜为 0 RT。
3. [关键路径布线](../src/rededa/pnr/cluster_timing.py)依次给竖直回传预留 8、4、0 格时序裕量。裕量只影响搜索代价。计算网格先进行整路径改线和导线压缩，再做两轮外形切割。剩余 7 处墙柱顶部冲突中，路径动态规划解除 3 处，邻域整数求解解除其余 4 处。525 个计算寄存器均可使用墙柱，物理选优实际替换 16 根。
4. 端口网格末两层原本各含 91 条同相中继。折叠前先核对这两层只转发已有信号，且前一层已有每个写入端口的独立出口。移除 182 个中继后重新分配全部下层导线，用原生轨道约束求解消除交叠。计算网格与端口网格的首层间距从 90 格收至 82 格，实际入口数量和位置保持不变。
5. [时钟走廊](../src/rededa/pnr/fast_trunk.py)在延时和转弯空间足够时将东侧远端支路向内折 8 格。按 [8 格投影分箱规则](../src/rededa/pnr/die_shape.py)统计，选中候选的离群方块数为 0。扫描全部 256 种区块相位后，XZ 平移量为 0、6，区块计数从 349 降至 336。

## 指标边界与取舍

| 路线 | 计算网格步数 | 端口网格步数 | 时序投影 RT | 方块级反馈 RT | 板钟 GT |
| --- | ---: | ---: | ---: | ---: | ---: |
| 十一级实验对照 | 123,332 | 12,925 | 638 | 640 | 1,304 |
| 九级折叠，内收走廊 | 123,332 | 14,031 | 632 | 633 | 1,292 |

九级方案多走了 1,106 步水平线，换来 8 格高度和 12 GT 板钟周期的缩减。三轮切割实验把下层减至 13,686 步。其早期直通时钟走廊实板占 338 区块，同走廊的未切割方案占 336 区块，板钟均为 1,292 GT，最终保留未切割路线。

选中路线的布线投影为 632 RT，独立方块级提取的反馈为 633 RT。开放 ROM 插口的最小半周期为 323 RT，对应整周期 1,292 GT。持续墙钟需另用 Java 26.4 双轮回读和 240 拍 ABBA 数据确认，不能从布线投影推出。

当前使用 201 格垂直空间，尚未把全部功能纵向摞到 384 格。投影长宽比约为 1.007，层间均衡度为 0.7845，存储宏矩形度为 0.6350，寄存器簇矩形度为 0.1976。离群计数归零后，稀疏的高层寄存器、143 格长的回传列以及分布在多个深度的输出端子仍需优化。当前物理候选仍高于 240 区块、55 万方块、1,200 万格体积及 1,050 GT 目标。
