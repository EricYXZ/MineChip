# PicoRV32 紧凑布局与同尺度渲染

[紧凑工程](../examples/picorv32/pico_board_compact.minechip) · [原版工程](../examples/picorv32/pico_board.minechip) · [程序、地址和操作说明](../examples/picorv32/README.md) · [架构方案](compact-eda-architecture.md)

## 比较范围

两个工程内嵌相同的 PicoRV32、启动程序和板级 RTL。32 位数据通路、31 个可写通用寄存器、64 × 32 位常量 ROM、8 × 32 位可执行 RAM 和字节使能均保留。原版与紧凑版使用相同的 1,779 个状态位和 24 个输出位，均在一次上升沿上推进相同的状态转移。测试程序可从 ROM 启动，也可通过拨杆写入 RAM 执行。

截图只选择 CPU 与内部时钟、RAM、ROM。纯 CPU 视图保留 1,465 个 CPU 状态位，加入 RAM 后共 1,721 位。ROM 由组合逻辑实现。其余 58 位板级状态、灯阵、操作台、外部时钟源和板外线路不会进入截图。共用的物理方块依次归入 CPU、RAM、ROM，各计一次。完整世界保留了运行和测试所需的端口，验收指标与模型统计分开列出。

## 图中模型的变化

两张总览图使用相同的正交视场和像素尺寸。新版模型少了 972,500 个方块。包围盒体积包含内部空气，方块数只计算实际存在的部件。

| 模型指标 | 原版 | 新版 | 降幅 |
| --- | ---: | ---: | ---: |
| CPU 方块 | 2,190,318 | 1,333,668 | 39.1% |
| 加入 RAM 增加的方块 | 254,783 | 149,805 | 41.2% |
| 加入 ROM 增加的方块 | 14,250 | 3,378 | 76.3% |
| 三者合计 | 2,459,351 | 1,486,851 | 39.5% |
| 尺寸 X × Y × Z | 640 × 146 × 585 | 453 × 110 × 445 | |
| 占地面积（格²） | 374,400 | 201,585 | 46.2% |
| 包围盒体积（格³） | 54,662,400 | 22,174,350 | 59.4% |
| 模型触及区块 | 1,476 | 812 | 45.0% |

纯 CPU 图沿 34 个输入位截断。加入存储时，模型追踪全部 32 位 RAM 读出和 ROM 的六根地址线。固定程序的常量位与共用逻辑不重复建模。旧版寄存器全部位于 Y=218，新版的 992 个寄存器堆位位于 Y=146，其余 729 个可见状态位位于 Y=182。内部时钟和回传图可以直接看到两种高度。

## 完整板卡的方块提取结果

| 物理指标 | 原版 | 新版 | 降幅 |
| --- | ---: | ---: | ---: |
| 尺寸 X × Y × Z | 640 × 155 × 605 | 453 × 119 × 463 | |
| 占地面积（格²） | 387,200 | 209,739 | 45.8% |
| 包围盒体积（格³） | 60,016,000 | 24,958,941 | 58.4% |
| 电路方块数 | 2,610,171 | 1,599,059 | 38.7% |
| 实机加载区块 | 1,504 | 829 | 44.9% |
| 水平走线（步） | 630,089 | 362,406 | 42.5% |
| 反馈延迟（红石刻） | 1,795 | 866 | 51.8% |
| 板载自动时钟周期（游戏刻） | 3,616 | 1,756 | 51.4% |
| 手动单步每段等待（游戏刻） | 4,710 | 2,578 | 45.3% |

自动时钟用 `closure.json` 中的 `clock.period_gt`。原版 20 TPS 下每周期 180.8 秒，新版 87.8 秒。手动单步使用独立的采样窗口，按 `timing.sample_gt` 分别等待数据、上升沿和下降沿稳定。新版时钟树连接 3,558 个锁定端点，静态偏斜为 0，建立裕量为 12 红石刻。

Java 26.4 先运行 31 拍，保持停钟一整拍，再运行 31 拍。两个连续区间内共测得 60 个相邻上升沿间隔，最短和最长均为 1,756 游戏刻。主从时钟到达时间共核对 220,596 对，最大偏斜为 0。实机加载区块取自 `fab_status.json`，包含运行整板所需的端口。存档回读还覆盖包围盒边界外一格，共扫描 870 个区块。静态图只统计所选方块实际触及的区块。

新旧版均为 `CLOSED`。两次独立加载各采样 181 次，每次读取全部状态位和输出。去掉随物理时序变化的采样时间戳后，两版的输入与实际观测值摘要完全一致。RAM 程序在第 48 拍写出 `0321`，第 60 拍写出 `0322`。

新版世界保持停钟时的初态。进入隔离生成的存档后等待所有区块加载，面向北侧操作台。上电运行 ROM 时保持其他拨杆关闭，只打开位于 `235 70 -18` 的 RUN。手动 STEP 位于 `230 70 -18`。程序和引脚功能与[原版说明](../examples/picorv32/README.md)相同，完整坐标以新板的 `pin-map.json` 为准。

## 从逻辑到方块

1. [逻辑映射](../src/rededa/synth/compact_logic.py)从 RTL 的布尔图识别进位前缀，在六输入工艺约束内合并传播与生成项。固定 ROM 通过完整地址真值表合并同值项，保留默认地址行为。译码共享受逻辑层数和模块边界约束。
2. [寄存器调度](../src/rededa/pnr/compact_schedule.py)按读、写和保持支路识别阵列。[字线与位线](../src/rededa/pnr/word_lanes.py)在相邻正交层相遇。992 个寄存器堆状态位在第 16 层回传，其他 787 位在第 24 层回传。两层共用一个上升沿，[匹配的时钟树](../src/rededa/pnr/terrace.py)在下层补偿 18 红石刻。穿过下层的过孔避开锁存器和分相器。
3. [紧凑布线](../src/rededa/pnr/compact_route.py)以位片为初始位置，在碰撞集中处扩出局部通道。收集面与驱动面分别检查占用。联合移动中继轨道后，用最小割试探较小边界，重新布线并检查寄存器间距和端点。失败时保留上一份合法解。
4. [时序优化](../src/rededa/pnr/path_balance.py)按实际接点的两轴距离传播到达时间和剩余路径。[有向最小割](../src/rededa/pnr/delay_cut.py)移动整组接点，[局部修复](../src/rededa/pnr/critical_window.py)可以改变拥堵处的轨道顺序。每次候选移动都要重新验证。优化器内的路径估值不含全部建立时间。最终周期由实际方块提取和 Java 根时钟的连续边沿确定。
5. 这条流程保留无红石粉工艺和同步状态边界。选择性墙柱回传沿用现有独立提取规则。未采用模拟多值总线、分时缩窄数据通路或软件代执行。

## 用相同迭代上限比较布线

另做一组固定条件的对照，隔离初始网格与搜索轮数对结果的影响。两边均从 RTL 开始，固定 284 × 274 轨道、32 列寄存器、种子 17、端点窗口 1、549 轮协商上限和 64 拍翻转剖析，使用 `quiet` 目标。新版仍会执行自己的布局收紧和局部精修，所以这一组只对齐协商上限，不假设每轮耗时或计算量相同。

| 同条件布线 | 原版 | 紧凑算法 |
| --- | ---: | ---: |
| 逻辑门 | 13,758 | 12,084 |
| 物理布线层 | 34 | 24 |
| 轨道总数 | 83,579 | 54,819 |
| 无冲突网格 | 320 × 294 | 306 × 287 |
| 收集面与驱动面走线总步数 | 630,089 | 432,290 |

[同条件记录](../examples/picorv32/evidence/matched.json)中，原版重跑的全部接点、弯折方向和 1,779 个寄存器位置与原始归档一致。同上限下水平走线减少 31.4%。推荐的紧凑工程进一步使用 218 × 214 起始网格、端点窗口 3、2,865 轮协商上限和 `wallclock` 目标，最终网格为 227 × 223，走线 362,406 步。该计数按两个平面的实际线段分别求和，不含竖向传输、主时钟和板外面板。中间试验只验证布线合法性，游戏验收使用最终配置。

~~~powershell
uv run python -m examples.picorv32.compare_routes --baseline build/pico-before/route.json --out build/pico-matched
~~~

## 重建和验收

在仓库根目录使用[本地工具链](runtime.md)。为两个版本选用不同的空输出目录。使用 `--compact` 选择紧凑配置，省略它可以复现原版配置。

~~~powershell
uv run python -m examples.picorv32.prepare
uv run python -m examples.picorv32.qualify --icarus --out build/pico-rtl-checks
uv run python -m examples.picorv32.build --out build/pico-before --world
uv run python -m examples.picorv32.build --compact --out build/pico-after --world
uv run minechip verify build/pico-after --rtl
~~~

[上游对照记录](../examples/picorv32/evidence/rtl-checks.json)包括 62 拍 ROM 启动、60 拍 RAM 写入与执行、178 拍实时输入和 12 组指令程序的 1,632 拍。Icarus 仅用于独立对照未修改的上游源码。综合、原生布线、方块反提取和 RedProof 证明使用 MineChip 自有实现。对大规模紧凑网表，RedProof 会尝试证明内部信号的双向蕴含，每一步均从原子句归结并重放。校验覆盖全部 1,803 个端点，假设稳定二值电平、相同初始状态和每步一个同步上升沿。

省略 `--world` 可先完成离线阶段，再运行 `uv run minechip release build/pico-after --runs 2 --no-install`。两种用法都在隔离实验世界中操作。成品世界为输出目录中的 `pico_board.zip`，投影为 `exports/pico_board.litematic`。只需原生数据和模型时，可在构建前设置 `$env:MINECHIP_DESKTOP="1"`，跳过可选的 HTML 导出。

用 `--compact --floorplan build/pico-after/route.json` 可在另一个空目录重放紧凑布线。网表、时序分层、回传高度和逐个接点都要重新校验。不同编译器的重新搜索可能选择不同的合法解。

## 3D 对照图

从通过签核的 Java 存档读取停钟状态。逐方块验证模型展开结果，按未缩放的游戏坐标建模。比较视图共用同一组正交相机、材质、灯光与采样数。近景透视仅用于观察器件，不能用来估算尺寸。

下例使用 Blender 5.3、Cycles、Playwright 和本机 Chrome。相同的命令可以把两次 `--device OPTIX` 都换成 `--device CPU`。若已安装 Playwright 的 Chromium，可省略 `--channel chrome`。

~~~powershell
uv run python -m tools.pico_render.geometry build/pico-before build/pico-images/before
uv run python -m tools.pico_render.geometry build/pico-after build/pico-images/after
blender -b --factory-startup --python-exit-code 1 -P tools/pico_render/scene.py -- build/pico-images/before --build --render 1,2,3,5,6,9,10 --device OPTIX --samples 26
blender -b --factory-startup --python-exit-code 1 -P tools/pico_render/scene.py -- build/pico-images/after --reference build/pico-images/before --build --render 1,2,3,4,5,6,7,8,9,10 --device OPTIX --samples 26
uv run --extra browser python -m tools.pico_render.plates build/pico-images --channel chrome
~~~

两份 Blender 场景和各机位的静态 PNG 可独立打开。压缩包另含相机参数、模型统计和逐文件摘要。

## 持续墙钟试验

两份已通过 `CLOSED` 的存档在 Java 26.4 中完成了四次独立 240 拍重载。下表来自[逐轮归档](../benchmarks/wallclock/picorv32/compact/comparison.json)，与前文短测分开。每次中间停钟一整拍，恢复后继续。四次均为 0 错误、0 GT 锁线偏斜，共核对 3,415,680 对主从锁时间戳。

| 顺序 | 版本 | 有效 GT | 有效秒数 | 满载等效 Hz | 单 GT 方块变化峰值 |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 | 原版 A | 867,896 | 622.300064 | 0.385691 | 7,180 |
| 2 | 紧凑版 B | 422,376 | 266.561214 | 0.902356 | 7,268 |
| 3 | 紧凑版 B | 422,376 | 260.936136 | 0.921808 | 7,268 |
| 4 | 原版 A | 867,896 | 579.672094 | 0.414054 | 7,180 |

按有效 GT 和耗时汇总，原版 **0.399369 Hz**，紧凑版 **0.911978 Hz**，提升 **2.283545 倍**。每拍平均方块变化从 145,240 降至 117,321。紧凑版单刻峰值增加了 88 次，下一阶段同时约束峰值和持续吞吐。

在源码目录执行 `uv run python -m tools.pico_trials` 可离线重算。脚本按字节拼回各份 CSV，验证原始摘要、完整的启停波形、逐拍 Q 和灯、两次实测合并值与本地 RTL。原始时间戳保存在 [A1](../benchmarks/wallclock/picorv32/compact/take-0.zip)、[B1](../benchmarks/wallclock/picorv32/compact/take-1.zip)、[B2](../benchmarks/wallclock/picorv32/compact/take-2.zip)、[A2](../benchmarks/wallclock/picorv32/compact/take-3.zip) 中。它们不含游戏世界。重新生成全部物理证据需要下述两个构建和对应的独立重载存档。

保留两次验收的干净世界。在同一台机器上按旧、新、新、旧的顺序分别重载。每次分两个 RUN 段，中间停钟一整拍，检查所有 Q 位和灯输出。测量连续游戏刻的起始时间差，计入 RUN 段内的垃圾回收与服务器开销，排除两段间故意停钟的时间。每个版本的等效频率用两次有效游戏刻数之和除以实测秒数之和，再除以板钟周期。它是处理器周期数每秒，和每秒完成的指令数有区别。原版 20 TPS 下的周期时长另按游戏刻数除以 20 计算。

~~~powershell
uv run python -m tools.measure_wallclock build/pico-before build/pico-after --edges 240 --out build/pico-abba
uv run python -m examples.picorv32.compare_compact build/pico-before build/pico-after --render build/pico-images --measurements build/pico-abba --out build/pico-comparison.json
uv run python -m tools.pico_trials --out build/pico-evidence --pack build/pico-comparison.json build/pico-before build/pico-after
~~~

比较脚本重算各段的实际时间和活动量，逐个检查时钟波形、锁存到达时刻、停钟保持值及重新启动后的结果。它还核对原始输入、工艺、归档摘要、接点、手动测试结果和渲染来源。只比较已验收板卡时可以省略 `--render` 和 `--measurements`。
