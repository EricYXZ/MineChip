# Pure Engineering 公开实物基准

**现有公开材料能回答三个问题。** 保存到磁盘的电路实际占多大空间，用了多少红石粉，以及我们独立设计的堆栈机是否能逐边复现公开的灯光记录。本文的外部资料查阅日期为 2026 年 12 月 27 日。

[官方项目页](https://www.pureengineering.com/projects/verilog-to-redstone-chip-compiler/) 公开了三个 Java 1.21.4 世界及一个证明包。本文没有在该页面、证明包或相应的 [Hackaday 项目](https://hackaday.io/project/207526-risc-v-in-minecraft) 中找到可供第三方对任意 RTL 重新编译的完整后端或命令行工具。因此，以下数据分为存档读数、发布方报告、独立 RTL 回放三类。全加器、四位加法器、ALU 和计数器没有可核实的竞品同源布局数据。

## 如何复现

在 MineChip 工程目录执行以下命令。需要 Python、NumPy、nbtlib、Icarus Verilog 以及 pytest。首次启用 `--fetch` 时从厂商公开下载端点获取约 22 MB 文件，缓存在 `build/peer_tmp/`，后续省略此开关即可离线审计。脚本校验每个 ZIP 的 SHA-256 以及证明包内全部 10 项摘要。它只读解析主世界 Anvil 区块与 JSON，既不解压安装存档，也不运行外部世界里的命令或数据包。

```powershell
python benchmarks/reference/audit.py --fetch
python benchmarks/reference/replay.py
python -m pytest benchmarks/reference -q
```

查看 [原始计数汇总](../benchmarks/reference/measurements.json)、[存档解析算法](../benchmarks/reference/audit.py)、[20 边输入与期望值](../benchmarks/reference/stack20.csv) 和 [回放校验器](../benchmarks/reference/replay.py)。归档摘要和清单边界可在汇总文件中复核。原始外部存档、厂商主网表、单元库及生成命令不随本工程分发。

## 公开存档实测

尺寸用 X × Y × Z，含端点。水平投影面积是 X × Z 的矩形，体积是三轴包围盒乘积。方块数是框中实际存在的方块，排除空气、泥土、草方块和基岩。测量保留布线支撑和器件，不将空格算成材料。前三代的封装和外设不同，不能拿整机与裸核直接排名。

| 范围 | X × Y × Z | 投影面积 | 包围盒体积 | 方块数 | 红石粉 | 中继器 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Part 1 一维基线堆栈机 | 676 × 6 × 109 | 73,684 | 442,104 | 100,906 | 16,014 | 2,405 |
| Part 1 二维堆栈机 | 97 × 18 × 107 | 10,379 | 186,822 | 22,268 | 5,721 | 646 |
| Part 1 三维堆栈机 | 65 × 42 × 67 | 4,355 | 182,910 | 15,191 | 4,907 | 584 |
| Part 1 SERV 裸核 | 211 × 318 × 131 | 27,641 | 8,789,838 | 572,659 | 246,236 | 22,961 |
| Part 2 五建筑整机 | 791 × 315 × 555 | 439,005 | 138,286,575 | 842,843 | 312,208 | 40,492 |
| Part 3 旁置旧塔 | 227 × 314 × 145 | 32,915 | 10,335,310 | 567,502 | 242,308 | 22,804 |
| Part 3 紧凑核，推定边界 | 129 × 94 × 91 | 11,739 | 1,103,466 | 206,126 | 85,125 | 7,442 |
| Part 3 运算园区，去掉对照塔 | 693 × 95 × 501 | 347,193 | 32,983,335 | 481,180 | 154,676 | 25,059 |

**Part 1。** 以[官方证明包](https://www.pureengineering.com/assets/downloads/redstone-chip-compiler-proof-bundle.zip)中的 showcase-manifest.json 为边界，在[公开展示世界](https://www.pureengineering.com/assets/downloads/redstone-chip-compiler-world-mc1.21.4.zip)中解码方块调色板。四个处理器的总块数与信号块数均吻合发布清单。三维堆栈机有 5,554 个信号方块，其中 4,907 个为红石粉，占 88.35%。其余为 584 个中继器、48 个火把、8 盏灯及 7 个拉杆。发布方另报 284 个布线中继器，此数仅覆盖布线，不能与包含标准单元内部的 584 个总数混用。

**底板影响。** 二维、三维堆栈机分别有一张 10,379 块、4,355 块的完整石板。若整张最低石板都扣除，分别还剩 11,889、10,836 块。这是偏向节省方块的敏感性口径，实际挖掉底板会让部分线路没有支撑。电路材料对比应同时展示原始数和扣板数。框外展示地面和本项目接口路牌都不计入核心尺寸。

**Part 2。** [独立计算机存档](https://www.pureengineering.com/assets/downloads/serv-riscv-standalone-mc1.21.4.zip)统计整个主世界的非地形方块。数字包括处理器之外的存储器、显示屏、时钟与连接。不能据此推导单颗 CPU 的功耗或更新次数。

**Part 3。** [Gen 3 紧凑计算机存档](https://www.pureengineering.com/assets/downloads/gen3-compact-sierpinski-mc1.21.4.zip)中包含一座旁置旧塔。其 X 区间为 1114 到 1340，计算机园区最东侧为 1090，中间有完整空气间隔。为推断紧凑裸核的边缘，先取全部玻璃的水平包围盒，以 Y = −60 的连续、无缺口石板为准向外扩展，到相邻一整行不再铺满石头时停止。得到 X = 768 至 896、Z = 0 至 90，最高方块为 Y = 33。这个边界包含整张石板与框内端口接线，排除了外接排线。旧塔与新核体积比为 9.366224，与项目页公布的 9.37 相符。旁置旧塔与 Part 1 展示世界的 CPU 尺寸不同。

Gen 3 紧凑框内可见 74,276 块玻璃、34,557 块石头、968 块平滑石台阶、3,146 个直立火把、564 个墙上火把及 48 盏灯。红石粉占 96,325 个信号方块的 88.37%。官网介绍了对比较器信号衰减的处理。本次固定版本的 Gen 3 主世界中没有计数到比较器、铜灯、动力铁轨或侦测器方块。编译器掌握的规则与某一存档实际使用的器件属于不同口径。静态红石粉数量也不能直接换算为游戏耗时、TPS 或方块邻居更新次数。

## 同一公开工作负载

[独立实现的 serial_stack.sv](../examples/reference/serial_stack.sv) 有两个两位槽位、进位、串行相位和两个有效位。按位移入数据，逐拍计算 ADD 或 NAND，空栈运算和满栈压入保持状态，复位优先。发布方的布局清单给出独立的主、从锁定控制端口，我们的 RTL 用一个上升沿定义一次状态提交。两种时钟实现不应按同一输入引脚数计费。

从[公开的 Java 1.21.4 记录](https://www.pureengineering.com/assets/downloads/night-cpu-proof-receipt.json)读取 20 次状态提交，先确认每次的公开二维、三维灯值均等于公开期望值，再与本地 CSV 的每一位比对。CSV 的 inputs 顺序为 reset、push、add、nand_op、literal，expected 按 q[0] 到 q[7] 排列，依次是顶槽两位、次槽两位、进位、相位、顶槽有效、次槽有效。位向量内部低位在前。

独立运行 Icarus 得到 **20/20 边，160/160 位**。同一条轨迹无法唯一确定私有 RTL 的所有行为，尤其是非法多操作码、未使用状态和操作中途更换指令。此结果只覆盖公开工作负载。对本项目自身的所有状态及下一状态，应另外查看提取电路与 RTL 的形式验证结果。

### Java 26.4 的 20 个实测上升沿

本项目 `build/v2/stack20` 已在游戏中独立载入两轮。每轮 **62 个采样点**，包含完整 20 次状态提交。每个上升沿的 8 盏灯与公开记录一致，分别通过 160/160 位核对。连同建立、保持、落沿和最终归零，每轮通过 496/496 个输出位核对。4,212 个电路方块的坐标和材料均能与回读文件对应。这里使用手动时钟的 20 沿工作负载，自运行时钟的独立测试未计入。

| 对照项目 | Pure Engineering Part 1 三维堆栈机 | 本项目 stack20 | 降幅 |
| --- | ---: | ---: | ---: |
| X × Y × Z | 65 × 42 × 67 | 29 × 54 × 31 | — |
| 水平投影 | 4,355 | 899 | 79.36% |
| 包围盒体积 | 182,910 | 48,546 | 73.46% |
| 材料总数 | 15,191 | 4,212 | 72.27% |
| 红石粉 | 4,907 | 0 | 100% |

本项目多用 12 格高度，减少了水平占地。即使从外部版本扣掉整张 4,355 格石板，剩余 10,836 个方块与本项目相比仍相差 6,624 块，本项目减少 61.13%。这组结果限定在同一公开工作负载。两边使用的 RTL、时钟接口和游戏版本不同，没有对外部版本做同环境邻居更新或 CPU 性能测量。

可查看[原始比较结果](../benchmarks/activity/stack20.json)与独立回放证据（本机 `benchmarks/activity/stack20.zip`）。后者只包含本项目 RTL、布局、测试报告、逐方块回读及两轮样本，已移除报告中的本地存档路径。它与[本项目 V1/V2 活动基准](activity.md)分开保存、分开检验。

若保留正式构建目录，可直接向回放器提供该目录。要求首行全部拉杆为零，每个上升沿前数据已建立，所有上升沿恰好覆盖完整公开序列，落沿与其余采样保持，最后拉杆全部恢复。回放器依赖实际读取的 observed 列，独立核对 8 盏灯、两轮样本和方块回读。第二条命令只使用归档证据。

```powershell
python benchmarks/reference/replay.py --game-dir build/v2/stack20 --out build/stack-comparison.json
python -m pytest -q benchmarks/activity -k stack20
```

## 可核查的大规模边界

[作者在 Hackaday 的配置说明](https://hackaday.io/project/207526-risc-v-in-minecraft)明确指出 Part 1 SERV 顶层为 serv_top，WITH_CSR = 0，149 个触发器，1,002 个组合门。证明包报告 298 个锁存器、1,371 条网、80 个布线平面、17,582 个跨层点，静态检查 0 错误。其端口清单与[上游 SERV 的单比特接口](https://github.com/olofk/serv/blob/f200eb2ed7b69ac1c6b8eddd47654522aeee5ce8/rtl/serv_top.v)相容。外部材料没有提供认证过的完整编译配置、相同版源树和可复现编译器。仅匹配端口或同一条指令轨迹，都不足以证明两份处理器完全相同。

外部数字是静态读档或厂商报告。我们没有在本比较中运行竞品游戏世界，也没有测量相同 Minecraft 版本、相同区块加载和相同输入下的竞品 CPU 时间。对跨产品的“更快”“更省服务器资源”保留判断。

## 本地 SERV 核心压缩实验

使用工程自带的 [SERV 源码](../examples/serv/rtl/serv_top.v)，上游提交为 [f200eb2](https://github.com/olofk/serv/tree/f200eb2ed7b69ac1c6b8eddd47654522aeee5ce8)。顶层为 `serv_top`，设置 `WITH_CSR=0`、`W=1`，保留 149 个状态位。这里的面积包含核心局部拉杆、输出灯、时钟和寄存器，未增加外部引脚排、运行板、机架或展示台。发布的带封装存档应以各自报告为准。

| 项目 | 本地折叠核心 | Part 3 紧凑框 | 相对外部框变化 |
| --- | ---: | ---: | ---: |
| X × Y × Z | 104 × 81 × 105 | 129 × 94 × 91 | — |
| 水平投影 | 10,920 | 11,739 | −6.98% |
| 包围盒体积 | 884,520 | 1,103,466 | −19.84% |
| 材料总数 | 99,988 | 206,126 | −51.49% |
| 红石粉 | 0 | 85,125 | −100% |
| 中继器 | 22,057 | 7,442 | +196.39% |

外部框按存档中的底板划定。即使扣除外部框底部整张 11,739 格石板，本地材料仍少 48.56%。本地实现还有 11,622 个侦测器、149 盏涂蜡铜灯、149 个比较器和 149 个铁活板门。中继器比外部核心多，服务器负载要靠对应版本和相同激励下的更新计数与耗时来判定。表格比较两种实体实现的几何和材料，不推断 Part 3 的私有 RTL、时钟协议或外围配置与本地完全一致。

### 从源代码复现

从工程根目录运行。需要可编译 C++17 的工具链，Windows 可使用已配置的 Ubuntu WSL 与 g++。记录环境使用 Ubuntu g++ 15.2.0 和 libstdc++。不同标准库对 `std::shuffle` 的实现可能不同，导致搜索轨迹和最终布局变化。该实验不启动 Minecraft、不下载代码，也不读取保存的路由。

```powershell
python benchmarks/reference/compact.py --profile area --check
```

[Python 调度](../benchmarks/reference/compact.py)从 RTL 建图，使用 `cut4d` 映射与 `balanced` 层分配。在 64 × 60 轨、13 列寄存器的初值上进行 28 轮连续压缩。每轮复用上一轮的位置关系，允许中途出现冲突。最终必须通过独立的逐轨冲突检查与方块级网表提取。局部可行解不代表全局最优。

[C++ 布线器](../src/rededa/native/compact.cpp)分别计算输入汇集平面与输出平面。两端之间存在空隙时，交接点滑动一格只需增加一个平面的位置成本，同时扣除另一平面释放的位置成本。同源负载与同一门的多个输入必须异轨。局部堵塞时还会同时交换两条轨道，重新评估受影响的所有直连段。如果总成本没有降低，就回滚本次交换。

结果位于 `build/reference/compact/`。其中 `steps.json` 记录每轮网格、种子、参数、冲突计数和导线长度，`route.json` 保留与网表指纹绑定的物理坐标，`metrics.json` 记录最终材料和提取结果。先重新生成调度再回读路由，最终方块由回读结果生成。`--check` 对照[实测摘要](../benchmarks/reference/compact_metrics.json)核验 17 个 RTL 文件的 SHA-256、按坐标排序的所有方块和状态的 SHA-256、材料、尺寸、提取节点数与静态延迟。本次独立提取为 33,082 个节点，数据稳定延迟为 408 RT。这项实验的证据范围到方块提取为止，RTL 等价证明和游戏验收要另看同一版本的正式交付报告。

### 闭环程序板

[程序板 RTL](../examples/board/serv_board.sv) 将指令 ROM、总线响应、可见输出和 SERV 放在同一个设计里。计数板增加一个完整的 32 位 x1 寄存器。它与灯效板执行不同程序，不能与外部独立处理器视为相同电路。下表仍使用局部端口和普通时钟干线，便于单独比较布局，不包含外接引脚排和自运行钟树。

| 顶层 | 状态位 | 网格 | X × Y × Z | 面积 | 体积 | 方块数 | 数据稳定延迟 |
| --- | ---: | ---: | --- | ---: | ---: | ---: | ---: |
| `serv_counter` | 200 | 52 × 53 | 104 × 89 × 111 | 11,544 | 1,027,416 | 123,462 | 437 RT |
| `serv_beacon` | 135 | 48 × 48 | 96 × 81 × 101 | 9,696 | 785,376 | 78,249 | 384 RT |

```powershell
python benchmarks/reference/compact.py --top serv_counter --check
python benchmarks/reference/compact.py --top serv_beacon --check
```

两条命令分别写入 `build/reference/serv_counter/` 与 `build/reference/serv_beacon/`。两者使用同一套 `cut4d` 映射、`balanced` 层分配与一层寄存器逃逸缓冲。起始网格、各轮参数和独立的方块摘要见[闭环配方](../benchmarks/reference/compact_boards.json)。配方不包含预制方块或门连线。仅做安装检查可用 `--profile quick` 代替 `--check`，该模式在第一个合法布局后停止。

对于其他 RTL，可在 Python 中调用 `benchmarks.reference.compact.refine(pack, target=(nx, nz))`。传入 `rededa.negotiated.Packed`，可携带冲突。函数保留原始对象，返回新对象。若指定网格没有收敛，默认抛出 `Congested`。仅在后接独立合法化器时使用 `allow_congested=True`，检查 `collisions` 和 `validate()` 后再生成方块。

### 把 200 位计数板缩到 52 × 51 轨

先按上文完成 `serv_counter` 的 52 × 53 轨构建，再从其 `route.json` 开始。当前版本使用[原生轨道区间求解器](native-legalizer.md)。下述次数和几何来自原先使用 MiniSat22 的历史实验，新求解器可能选择其他合法布线。

```powershell
python benchmarks/reference/compact.py --top serv_counter --narrow-from build/reference/serv_counter/route.json --check
```

[局部优化程序](../benchmarks/reference/narrow.py)先执行 7 轮压缩，再把第 9 层两组大扇出控制线在横向分开。保持两轮位置约束后放开，继续协商两轮。最后一对冲突位于第 10 层。为避免扰动整片，求解器只允许附近 570 个轨道和交接点变量移动，窗口以外的方块投影保持固定。63 次求解后全网格检查为零冲突。此过程不复制门，也不改变组合逻辑级数。

结果写到 `build/reference/serv_counter_narrow/`。其中 `steps.json` 是进入局部求解前的 11 轮，`window.json` 记录最后一步。独立提取得到 **104 × 89 × 107**、面积 11,128 格、体积 990,392 格、123,394 方块和 408 RT。相比上表的 52 × 53 版本，面积减少 416 格，数据稳定延迟估计减少 29 RT。这是单独的局部端口实验，不能沿用其他布局的等价性证明或游戏验收结论。
