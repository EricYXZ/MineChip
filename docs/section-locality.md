# 垂直区块段局部性试验

本试验检验[算法与游戏特性方案](algorithm-ppa-and-mc-innovations.md)中的一个假设。保持逐块连接、时钟周期和实际加载区块不变，仅移动整板的纵向位置，让更多高频切换集中于少数 16 × 16 × 16 区块段。结论仅对这颗计数器、这条 69 格铁轨主干、本机 Java 26.4 和下述负载成立。PicoRV32 的系统级实测另见[同源验收](next-eda-results.md)。

## 选择位置

[定位器](../src/rededa/pnr/section_locality.py)在真实方块上重建网络，保持数据输入为低，启动 RUN，预热两拍后观察 40 个完整周期。每个器件的电平翻转给所在区块段记一次。计数只用于选择位置，不与 Java 的全部方块状态写入次数混算。

设第 i 个区块段的翻转数为 nᵢ。用 (Σ nᵢ)² / Σ nᵢ² 表示等负载下的有效区块段数。如果两个区块段各接收一半翻转，指标为 2。如果所有翻转都在一段内，指标为 1。穷举 16 个平移余数，以有效段数最小者为 B，同分取最小位移。各余数优先尝试上移，超过高度上限时改用同余的下移量，跳过仍超界者。选择过程完全不看后续 JVM 计时。

| 项目 | A 原板 | B 热点集中 |
| --- | ---: | ---: |
| 最低 Y | 61 | 72 |
| 电路方块 | 1,324 | 1,324 |
| Java 实际加载区块 | 9 | 9 |
| 尺寸 X × Y × Z | 19 × 41 × 81 | 19 × 41 × 81 |
| 板钟周期 | 160 GT | 160 GT |
| GT 预检电平翻转 | 21,576 | 21,576 |
| 发生翻转的区块段 | 13 | 13 |
| 最忙一段的翻转 | 3,640 | 5,544 |
| 有效区块段数 | 9.0332 | 7.3001 |

两个候选都使用裸板模式，避免装饰底座改变受检方块数。B 只沿 Y 轴平移 11 格。验证器逐一核对方块类型、朝向、状态、坐标和引脚，比较完整布线、工艺、输入序列与原始 RTL 摘要。两块板在相同的 9 个区块中使用同样的 1,324 个建造命令和采样点。实际区块数取自 Java 加载票，单独计算区块段局部性。

## 如何判定

先做 ABBA，再把两条命令参数对调做 BAAB。每个字母都代表一次新的 Java 实例，从同一设计的未驱动母本重新加载。各次运行先复位并启动，连续 120 拍后停钟，至少保持 160 GT，再运行 120 拍。标称 20 GT/s 下两板都是 0.125 Hz。

合并结果使用同一方案的有效 GT 总数除以墙钟总秒数，再除以 160。有效区间包括服务端调度及停顿，明确停钟的间隔不计入。四组相邻的 A/B 对照均显示 B 更快才标记一致收益。这个规则只检验方向一致性，不代表统计显著性。

每块板在 Java 26.4 中完成两轮独立重载，每轮核对 262 组稳定输入、输出与真实寄存器。两块板的初始状态、轨道接点、时钟根和锁线都用独立物理网表校验。八次持续测量共 1,920 拍，逐项复验 15,360 对主从锁时间戳，并核对时钟主干每个侦测器脉冲。手动加载样本、24 拍功能验收与 240 拍持续测量分开统计。

## Java 26.4 持续负载结果

八次完整 RUN 合并后，A 为 **57.2809 Hz**、0.10911 MSPT，B 为 **55.9961 Hz**、0.11161 MSPT，B 的频率变化为 **-2.24%**。相邻四组的频率变化分别为 +0.74%、+0.23%、-4.24%、-5.84%，方向不一致，因此本轮**不采用**垂直热点集中作为默认选优规则。

| 顺序 | 布局 | 有效 GT | 有效秒数 | MSPT | 满载等效 Hz | 单 GT 变化峰值 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| ABBA 第 1 轮 | A | 38,460 | 4.204010 | 0.10931 | 57.1776 | 133 |
| ABBA 第 2 轮 | B | 38,460 | 4.172956 | 0.10850 | 57.6031 | 133 |
| ABBA 第 3 轮 | B | 38,460 | 4.489485 | 0.11673 | 53.5418 | 133 |
| ABBA 第 4 轮 | A | 38,460 | 4.499873 | 0.11700 | 53.4182 | 133 |
| BAAB 第 1 轮 | B | 38,460 | 4.408115 | 0.11462 | 54.5301 | 133 |
| BAAB 第 2 轮 | A | 38,460 | 4.221133 | 0.10975 | 56.9456 | 133 |
| BAAB 第 3 轮 | A | 38,460 | 3.860680 | 0.10038 | 62.2624 | 133 |
| BAAB 第 4 轮 | B | 38,460 | 4.100294 | 0.10661 | 58.6238 | 133 |

各次实测均为 134,244 次方块变化、2,522,808 次邻居回调、47,520 次铁轨变化。单 GT 峰值 133，主通路红石粉和实测锁线偏斜均为 0。每次核对 2,892 个观察器脉冲，开头的复位边沿计入脉冲校验，满载频率只统计有效 RUN 区间。

Java 探针带坐标的观测点每轮记录 17,092 条变化，所跨区块段从 8 降到 7。其中减少的一段只包含 4 次 RUN 拉杆切换。其余未逐点监听的器件只计入整体活动统计。GT 定位器计算的有效区块段数与 JVM 实际脏段、缓存缺失和内存流量含义不同。即使整体电平更集中，也不能直接据此宣称服务端提速。

## 复现实验

```powershell
$common = @("examples/clocked/bcd_counter.sv","--effort","fast","--clock-source","ring","--clock-span","69","--clock-line","rail","--cycle","capture","--objective","wallclock","--return-path","wall","--bare")
minechip @common --base 72 --out build/section/A
python -m tools.section_trial --plan build/section/A
minechip @common --base 83 --out build/section/B
minechip release build/section/A --runs 2 --no-install
minechip release build/section/B --runs 2 --no-install
minechip verify build/section/A build/section/B --rtl --reprove
python -m tools.measure_wallclock build/section/A build/section/B --edges 240 --out build/section/abba
python -m tools.measure_wallclock build/section/B build/section/A --edges 240 --out build/section/baab
python -m tools.section_trial --pack build/section/A build/section/B build/section/abba build/section/baab --out build/section/record
```

从仓库运行 `python -m tools.section_trial` 可直接复验[原始记录](../benchmarks/wallclock/section/evidence.zip)及[汇总](../benchmarks/wallclock/section/trial.json)。复验从原始 [BCD 源码](../examples/clocked/bcd_counter.sv) 与归档布局重做独立方块级 LVS、8 个端点的 RedProof、手动输入回读、观察器脉冲、锁线与逐拍状态检查，并重算两段持续运行的实测耗时。原始世界包保存在本地，归档只含验证数据，不含玩家存档。核对世界包时须在有原始工程的机器上使用上述 `minechip verify`。
