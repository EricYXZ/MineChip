# 等效墙钟频率与单拍更新代价

红石板的游戏内周期和服务器每秒能推进的游戏刻数共同决定实际速度。用 `--objective wallclock` 时，MineChip 先按常规规则布局、提取电路并检查时序，再逐刻预测候选的更新负载。只有预算合格的候选才能参与比较。

## 复现同一条 69 格时钟主干的选优

```powershell
minechip examples/clocked/bcd_counter.sv --clock-source ring --cycle capture --return-path wall --clock-span 69 --effort fast --objective wallclock --out build/clock-best
minechip examples/clocked/bcd_counter.sv --clock-source ring --cycle capture --return-path wall --clock-span 69 --clock-line pads --effort fast --objective wallclock --out build/clock-pads
minechip compare build/clock-pads build/clock-best --matched --html build/clock-comparison.html
```

在上面的板钟设计中，省略 `--clock-line` 会分别尝试中继器与铁轨。显式写 `pads` 或 `rail` 可固定工艺。改变目标不会取消预算、LVS、时序或 RedProof 检查。只想控制每刻尖峰时，其他目标也能使用 `--max-peak-per-gt N`。例如下面的计数器在快速搜索中会淘汰预估峰值 67 的回路，仍保留峰值不超过 15 的候选。

```powershell
minechip examples/counter.sv --clock-source ring --cycle capture --effort fast --objective wallclock --max-peak-per-gt 15 --out build/bounded
```

`candidates.json` 列出试排结果、得分和淘汰原因。`report.json` 的 `wallclock` 字段给出所选方案，`wallclock-model.json` 固化本次使用的标定。重新签核会从方块重新提取电路、回放确定性负载并复算估值。多时钟工程按域报告，异步时钟没有共同的指令周期。

## 三种读数

| 字段 | 如何解读 |
| --- | --- |
| `period_gt`、`nominal_hz` | 真实板钟周期 T 和标称 20/T Hz。组合电路取测试采样间隔，手动时序预检使用数据设置、上升、下降三个窗口 |
| `updates_per_cycle`、`relative_cost` | 每拍邻居调用和加权更新量。后者以一次普通邻居调用为 1，便于在相同模型及工作负载下比较；数值越小越省 |
| `peak_per_gt` | 确定性预检中最忙一刻的状态变化数。该预算只覆盖所测激励 |
| `estimated_tps`、`estimated_hz` | 参考机模型估算的可持续 GT/s 与等效频率。模型不代表具体玩家机器的保证值 |
| `measured_tps`、`measured_hz` | 该机器上实测的冲刺 GT/s 及按声明周期换算的等效频率。没有连续有效记录时留空 |

R 为服务器实测或估算的 GT/s，等效加速倍率为 R/20。标称 20/T 乘以该倍率即 R/T。模型按下式估算，B 的单位为毫秒/GT，W 的单位为毫秒/拍。

```text
B = 静息基准 + 每区块系数 × 加载区块数 + 每方块实体系数 × 方块实体数
W = Σ(每拍事件数 × 该类事件耗时)
整拍耗时 = B × T + W
估算满载 GT/s = 1000 / (B + W / T)
估算等效 Hz = 1000 / (B × T + W)
```

当 B × T 大于等于 W 时，标为 `static`，缩短周期通常更有效。W 较大时标为 `dynamic`，减少每拍更新可能胜过缩短周期。优化目标直接最小化整拍耗时，平局时优先降低峰值、方块数和体积。结构预选阶段尚无真实坐标，只能使用代理成本。

[GT 事件计数](../src/rededa/verify/cycle_activity.py)覆盖邻居调用、状态变化、铁轨更新、红石粉更新、红石粉邻居回调及比较器等方块实体变化。板钟只在停止时设置输入，启动后预热两拍并观测八拍。组合和手动板使用固定的八组数据。相对成本按同一组标定系数做归一化，整体等比例改变处理器速度不会改变结果。不同硬件仍可能对事件类别有不同相对开销。

## 实机证据

对于近存分簇的 PicoRV32，布局阶段先对 256 种水平偏移逐一计数，计入所有实际占用的 16×16 区块。分布式引脚模式只计算 die。区块原点使用向下取整，负坐标跨界也会增加加载成本。采纳快线必须提供 `--objective wallclock` 和正整数 `--max-peak-per-gt`。模型分数用于筛选待测方案。

在隔离的 Java 26.4 实例上按普通、快线、快线、普通的顺序，各运行 240 拍。每次测量中间停钟一整拍，再恢复运行。[比较程序](../examples/picorv32/compare_compact.py)核对两层布线的全部接点和折向、引脚图、激励、加载区块和预算。任一轮实测峰值越界即淘汰该方案。合并两次 RUN 总时间后按实际吞吐排序，平局保留原互连。均超限时不输出获胜布线。复现命令与边界见[分簇验收记录](next-eda-results.md)。

[Java 26.4 标定](../benchmarks/wallclock/README.md)包含 84、624、2,624 方块三档夹具的原始 CSV、每个操作的计时、校验摘要和复现命令。三档各 4,896 GT，分别测得约 5,930、4,436、2,347 GT/s。静止方块实体的独立开销在这批数据中无法分辨，非负拟合结果为零，活动时仍有单独的更新成本。

```powershell
minechip release build/clock-best --no-install --runs 2
minechip release build/clock-pads --no-install --runs 2
minechip verify build/clock-best build/clock-pads --rtl
minechip compare build/clock-pads build/clock-best --matched --html build/clock-comparison.html
```

板钟优先读取 `osc-wallclock.csv`，逐段合计实际运行时间，剔除明确的停钟间隔。手动测试取最后一次独立重载的 `reloaded_wallclock.csv`。服务器启动、造板和传送不计入运行速度。试验区间内的调度、垃圾回收和探针开销仍会影响实测。加速采用原版服务器冲刺，独立运行于测试世界，不修改玩家的全局设置。

### 留出电路核对

同一份四位异或 RTL 的两种布局都完成了两次 Java 26.4 独立加载，每轮各 257 组输入。两路估算均来自同一标定与固定八组 GT 负载，未用实测结果回填预测。

| 方案 | 方块 | T GT | 标称 Hz | 离线估算 Hz | 实测 GT/s | 本机等效 Hz |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| cut4d 矩阵 | 376 | 74 | 0.2703 | 144.67 | 7,294.92 | 98.58 |
| 4 个原生 XOR2 | 148 | 64 | 0.3125 | 186.30 | 7,041.32 | 110.02 |

两种布局中，原生 XOR2 的服务器每秒推进刻数略低，较短的采样间隔让其等效吞吐提高约 11.6%。本机实测与估算排序一致，绝对值存在差距。旧工程没有离线轨迹时，`source=java_activity` 表示使用实测事件数回算工作量，仍与实测耗时分栏。

### 69 格主干的短测与持续负载

两块 BCD 计数器采用同一 RTL、69 格距离、输入、回送路径和搜索预算。在短测后保持原版图、复位和使能不变，用独立 RTL 参考生成 240 个期望状态。每次从干净存档加载，运行 120 拍、停钟、再运行 120 拍。四个独立 JVM 按中继器、铁轨、铁轨、中继器的顺序启动。表中频率单位为 Hz。

| 时钟线 | 周期 GT | 标称 20 GT/s | 模型估算 | 原验收 24 拍 | 240 拍首测 | 240 拍复测 | 合并长测 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 中继器 | 268 | 0.0746 | 37.08 | 23.56 | 40.56 | 42.99 | 41.74 |
| 铁轨 | 160 | 0.1250 | 50.52 | 20.62 | 53.83 | 48.93 | 51.27 |

合并时用两次运行的总 GT 除以总墙钟秒数，再除以物理周期。持续负载下铁轨提升约 22.8%，两轮独立对照的排序均与模型一致。原验收的 24 拍短测出现反向排序，因此不应拿短时冲刺的单次读数推断长期吞吐。服务器 JIT、调度、探针和其他宿主负载均可能影响结果，此次实验未单独分离各自影响。以上短测、长测都没有参与三档拟合。

[短测汇总](../benchmarks/improvements/wallclock-trials.json)、[长测汇总](../benchmarks/wallclock/sustained.json)及[原始时间戳](../benchmarks/wallclock/trials.zip)可独立核对。第一条命令直接从仓库归档复算。第二条仅供保留了本地 Java 试验目录的用户追加长测，要求两个已签核且带复位的同源板钟工程。也可以在全新编译时使用 `--auto-edges 240` 延长实机测试。

```powershell
python -m tools.check_wallclock_trials
python -m tools.measure_wallclock build/clock-pads build/clock-best --edges 240 --out build/clock-sustained
```
