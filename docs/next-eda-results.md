# 同源 PicoRV32 下一阶段验收记录

> **后续试验**　本文保留 794,792 方块裸 die 的原始验收及当时的比较对象。最新的 9 层写入网格、六位铜灯和双排时钟走廊见[新版裸 die 的同批对照](stacked-results.md)。

**验收通过。** 同一套 RV32I RTL 的[分簇裸 die](../examples/picorv32/pico_board_clustered.minechip)在 Java 26.4 中通过 `CLOSED` 双轮回读和 [240 拍 ABBA 对照](../benchmarks/wallclock/picorv32/die/comparison.json)。最终布局使用受保护快线。CPU、寄存器堆、RAM、可原位换码的 ROM 和 34 个引脚全部在同一颗 die 上。

| 验收项 | 门槛 | 同批紧凑版 | 最终裸 die |
| --- | ---: | ---: | ---: |
| 电路方块 | ≤ 800,000 | 1,599,059 | **794,792** |
| Java 加载区块 | ≤ 450 | 829 | **398** |
| 满载等效墙钟 | ≥ 2.0 Hz | 0.879744 Hz | **2.934649 Hz** |
| 单 GT 变化峰值 | ≤ 7,268 | 7,268 | **2,239** |
| 主通路红石粉 | 0 | 0 | **0** |
| 实测锁线偏斜 | 0 GT | 0 GT | **0 GT** |

本轮按[立项文档](next-gen-eda-directions.md)第二节推进。原版和紧凑版使用相同的[板级 RTL](../examples/picorv32/pico_board.sv)、处理器和启动镜像。每份签核核对 1,779 个状态位与 24 个输出位。以下分开记录原始测量、综合中间结果和整板验收。

## 工程收尾

两版 Java 26.4 的四轮持续对照共 960 拍，合并吞吐分别为 0.399369 和 0.911978 Hz。两版均完成原始波形、逐拍状态和物理图重放，见[明细和复验命令](compact-picorv32.md#持续墙钟试验)。后续同条件对比采用持续测量基线。单刻变化峰值为原版 7,180、紧凑版 7,268。

[编译缓存](../src/rededa/synth/toolchain.py)将编译进程的工作目录固定在持久缓存中。每次构建只在自己的临时子目录内写入源文件和待发布二进制文件。编译成功后原子发布，清理时仅对 Windows 共享冲突 32 和文件锁冲突 33 有限重试。重试耗尽、权限拒绝、编译失败或清理路径不匹配均会报告错误。[故障注入测试](../tests/test_toolchain_cleanup.py)覆盖临时锁、持续锁、真实拒绝和退出清理。

Windows 下清除进程内的预编译路由器环境变量后，连续启动 6 个独立 pytest 进程，每次使用新临时缓存编译原生路由器。`tests/test_compact_route.py` 每轮通过 15 项，合计 90 项，未出现清理失败。

收尾阶段运行全套测试，3,197 项通过、137 项跳过。`ruff check`、`tools.check_docs`、`tools.check_repository` 和 Windows 桌面端 Release 编译通过，编译器报告 0 警告、0 错误。另按仓库发布规则检查了当时工作树中 133 份已修改或新增文件，覆盖四个原始记录压缩包。

```powershell
Remove-Item Env:MINECHIP_PORTABLE_ROUTERS -ErrorAction SilentlyContinue
foreach ($i in 1..6) {
    uv run python -m pytest -q tests/test_compact_route.py
    if ($LASTEXITCODE) { throw "第 $i 次冷启动失败" }
}
```

## 存储边界

[结构识别](../src/rededa/synth/storage_cut.py)检查完整的逐字译码、每位写入与保持选择器和单一读归约。读地址和写地址按各行的带符号逻辑恢复。只有在非整字覆盖分支能逐位证明地址相等时才将读改写折成局部掩码。写入与读取都从沿前状态计算，未写位保持旧值。寄存器堆不生成 x0 的存储单元。

在原始 RTL 上识别到 31×32 的寄存器堆、8×32 的四路写使能 RAM 和 64×32 的程序 ROM。主网格保留 531 个状态位。独立端口网格包含 85 个输出，覆盖两组读地址、写地址、写使能及数据。分割前后用 2,048 组任意状态、输入和自由固件数据位交叉检查，见[重接测试](../tests/test_storage_cut.py)。该测试是开发期检查，完整物理签核另行列示。

## 多簇与时钟

[分簇调度](../src/rededa/pnr/clustered.py)先按字计算门级最早到达层，再按共享门和可兼容的捕获高度合并。各簇的 D 落点、穿越禁区和时钟分支均按实际高度生成。统计簇内边时只统计两端都是组合门的有向边，每条边计一次，排除输入、状态启动点与中继复制。最终统计以合法化后的整板为准。

## 第一阶段整板记录

这次使用相同程序和相同端口顺序，RTL 摘要为 `997be330979e9d7a2947b642cec3715630787646ca9b4562b1b78958b9fa4366`。第一版分簇板已取得 Java 26.4 `CLOSED`。本阶段验证两个独立存储阵列和程序插座。独立铜灯状态位将在后续板卡验证。

| 项目 | 紧凑版 | 第一版分簇板 |
| --- | ---: | ---: |
| 电路方块 | 1,599,059 | 970,446 |
| Java 实际加载区块 | 829 | 387 |
| 板钟周期 GT | 1,756 | 1,904 |
| 时钟插入 GT | 796 | 402 |
| 主通路红石粉 | 0 | 0 |
| 主从锁线偏斜 GT | 0 | 0 |

分簇板 9 个逻辑簇的 13,074 条组合门间连线中有 12,302 条留在簇内。计算网格的 531 个寄存器分布在第 6、12、18、24 层。写端网格为 11 层。主网格在布线后识别了 408 个减法比较器复合单元，局部替换减少 3,974 个方块。受保护的时钟互连使用 417 格铁轨，20 条关键 Q 回传使用墙柱。

独立 LVS 从实际方块重建电路，RedProof 证明 1,803 个整板端点。独立寄存器堆、RAM 证明分别覆盖 1,024 和 288 个端点。再把 32 条 ROM 读线全部作为自由变量，连同 6 条地址探针共证明 1,809 个端点。签核时把单元证书重新绑定到整板坐标，并校验全部 2,048 个可编程触点装满时的时序。

生成存档独立读回 970,446 个方块，两轮重载各通过 181 组手动观测。62 拍自动时钟独立核对 65,844 对主从锁时间戳和 77,376 个存储位写窗口。288 次选通中有 44 次数据变化。各选通窗口宽 8 GT，开窗偏斜 0 GT。两颗脉冲源因局部树延迟不同而错时发射，签核比较实际存储端到达时刻。短测满载等效 2.3954 Hz，峰值 2,244 次变化/GT。

第一版物理图摘要为 `0d6a7c53f536a110151484ce000ea5b7a65a5d5e05e8c766312d1cefeb3ea86e`，世界包摘要为 `17a998d8d20bdba92adf3ca31465292af9debe3ec8f67898d0eab0a8bf04d746`。

### 第一版持续运行

[逐轮对照记录](../examples/picorv32/evidence/clustered-first.json)使用新测的紧凑版 A 和第一版分簇板 B。按实际 RUN 区间总 GT 和总耗时合并，同一组 ABBA 的持续速度从 **0.887192 Hz 提高到 2.529603 Hz**，为原来的 **2.8512 倍**。四次重载各检查 240 拍，包含停钟保持和恢复。独立回放核对了原始时间戳、逐拍 RTL、各加载区块数、主从锁、写窗口与取指。两次 B 的每次运行均采样了 299,520 个存储位窗口，开窗 1,312 次，写入导致 160 次实际位翻转，开窗偏斜和主从锁偏斜均为 0 GT。

| 顺序 | 版本 | 有效 GT | 有效秒数 | 满载等效 Hz | 峰值变化/GT |
| --- | --- | ---: | ---: | ---: | ---: |
| 1 | 紧凑版 A | 422,376 | 273.815358 | 0.878450 | 7,268 |
| 2 | 第一版 B | 457,280 | 96.520604 | 2.488257 | 2,244 |
| 3 | 第一版 B | 457,280 | 93.365383 | 2.572346 | 2,244 |
| 4 | 紧凑版 A | 422,376 | 268.418897 | 0.896111 | 7,268 |

两张板的水平布线步数分别为 362,406 和 199,485，每拍平均变化量为 117,321 和 58,967。分簇板单拍 GT 数增加了 8.4%，但区块减少 442 个，每秒可推进的游戏刻数从 1,558 增至 4,816。第一版仍超出 800,000 方块上限 170,446 个。此组对照同时变更了多个结构，不能单独归因于快线。

### 原位换固件

在第一版已签核的硬件上用 [ram.S](../examples/picorv32/ram.S) 替换启动镜像。烧录器只在原 ROM 坐标上修改 378 个触点，重读 2,048 位，未重做综合、布局和布线。保留签核母本，另存修改后的世界。校验时从母本重作掩码补丁，重新比较整个世界包摘要，拒绝触点之外的改动。

Java 观测程序只拿到坐标和时刻。先保存原始读数，退出后才用冻结的独立参考模型比较每拍 1,779 个 Q、24 个输出、6 位地址和 32 位数据。40 拍盲测全部通过，直接读取 `led[15:0]`，在第 13、25、37 拍分别得到 `0321`、`0322`、`0323`。这项换码功能试验不用于报送持续吞吐。

## 第二阶段裸 die

新分簇工程以一颗独立 die 为签核单位。保留原始 SystemVerilog 的信号名称和顺序。每个输出在对应 Q 接点旁直接接单刻中继器，前方留空，按布线位置提供接线方向。数据入口、单步与 RUN 接点保留实际电气功能。无需把 24 个输出绕回同一面。生成物不包含红石灯阵、装饰平台或独立查看器。[引脚表](../examples/picorv32/evidence/die/pin-map.json)列出接点与驱动，[物理外框](../examples/picorv32/evidence/die/floorplan.json)列出核心、外框和端口。历史对照使用原先签核的版本。

### 物理结构与证据

| 同源启动镜像 | 紧凑版 | 普通互连 die | 受保护快线 die |
| --- | ---: | ---: | ---: |
| 电路方块 | 1,599,059 | 790,644 | 794,792 |
| Java 实际加载区块 | 829 | 398 | 398 |
| 尺寸 X × Y × Z | 453 × 119 × 463 | 331 × 226 × 327 | 331 × 226 × 327 |
| 占地 | 209,739 | 108,237 | 108,237 |
| 包围盒体积 | 24,958,941 | 24,461,562 | 24,461,562 |
| 水平布线步数 | 362,406 | 159,422 | 159,422 |
| 时钟周期 GT | 1,756 | 1,776 | 1,464 |
| 插入延迟 GT | 796 | 556 | 426 |
| 反馈建立余量 RT | 12 | 13 | 13 |
| 最小反馈保持余量 RT | 71 | 52 | 52 |
| 红石粉 | 0 | 0 | 0 |

裸 die 将寄存器堆和 RAM 贴在计算层下方。与紧凑版相比，受保护快线 die 减少了 50.30% 的电路方块、51.99% 的加载区块和 48.39% 的占地。代价是高度从 119 增至 226，包围盒体积仅下降 1.99%。计数覆盖全部电路方块及引脚。紧凑版保留原有显示接口，因此分开报告同一裸 die 上的互连对照。

* **存储与门控。** 992 位寄存器堆占 58,323 个方块，256 位四字节写使能 RAM 占 15,198 个方块。只有命中写译码和字节使能的位才开窗。两块阵列各自从实际坐标反提取并用 RedProof 验证 1,024 和 288 个端点。
* **铜灯状态位。** 从 `D = !Q & run` 自动得到精确激励 `T = Q | run`，在同源 RTL 的 `cursor[0]` 上落下一颗 51 方块的独立 TFFE，另证 2 个端点。签核统计 530 个主从寄存器、1,248 个局部门控存储位和 1 个铜灯状态位，总数仍为 1,779。读出与跨层复制用的铜灯不计为新增功能状态。
* **算术与簇。** [门级共享](../src/rededa/synth/cluster_logic.py)按逐位连接和互斥条件识别可合并的算术锥。主网格 4,785 个门，写端网格 585 个门。8 个逻辑簇内保留 9,112 / 9,763 条组合门间连线，占 93.33%。第 6、12、18、24 层分别接收 60、165、167、138 个寄存器。全部 3,589 条穿过中间寄存器层的连接均已检查，没有侵入禁区。布线后物理替换了 279 个减法比较器复合单元，局部净省 2,137 个方块。
* **分级互连。** 以 166 × 159、28 列起排。两层布线各有 146,342 和 13,080 步。原生路由器从头复跑得到相同的坐标、转向和引脚。搜索全部 256 个区块相位，沿 Z 平移 8 格，将 409 个加载区块降到 398 个。快线使用 460 格铁轨与 16 条墙柱回传。仅允许从停钟为低的时钟或已捕获的 Q 经独立、无重汇聚的驱动链发射。[互连检查](../src/rededa/verify/fast_trunk.py)从方块反查每个发射点及邻轨隔离。
* **引脚。** 8 个数据输入、1 个单步时钟、1 个 RUN 和 24 个中继器输出合计 34 个电气接口。23 路输出直接取 Q，另一路从正极性回传分支取值。检查包含装配方向、支撑、输出前方的可用空间、侧锁、强驱动和到实际存储端的极性。

快线版已通过 Java 26.4 `CLOSED`，另用 `minechip verify --rtl` 从源码重证。自动启动 62 拍，检查 65,720 对主从锁时间戳、77,438 个门控窗口和 186 个源脉冲。实测主从锁和门控开窗偏斜均为 0 GT，各写窗口宽度为 8 GT。两次独立重载各通过 181 组观测。全 2,048 触点时序上界检查为 943 RT，保持余量 52 RT。独立物理图摘要为 `aed5d4e0a39ea02f0d3e9eb1d998053b5cf77e25d374fa782a5b01cf90e5f25e`。

普通互连版同样通过 Java 26.4 `CLOSED`、62 拍自动核验和两轮各 181 组独立加载，0 GT 偏斜。独立物理图摘要为 `768a768fd4c9ece17947351b1dc3aa20161b647a07897a2833ab6ec52d35007e`。两种互连的引脚表逐字节一致。快线多用 4,148 个方块，换取 312 GT 的周期缩短。是否采用由下面的实测对照决定。

核对[普通互连回执](../examples/picorv32/evidence/die/dc-closure.json)及[静态签核](../examples/picorv32/evidence/die/dc-signoff.json)、[快线回执](../examples/picorv32/evidence/die/closure.json)及[静态签核](../examples/picorv32/evidence/die/signoff.json)时，可用回执的 `signoff_sha256` 检查对应的签核文件，再用 `bindings` 检查固件、物理图、路由和证明记录。两种互连在每次手动加载的观测中均记录到 `cursor[0]` 实际翻转 32 次。连续启动程序不切换编程游标，写门控的持续数据与手动编程记录分开统计。

### 裸 die 免重布烧录

在已签核的快线版上，把 4 条新指令和 60 个 NOP 装入原来的 64 个字。原地址、数据连接、时序和布局保持不变。实际增加 79 个火把、移除 299 个火把，修改 26 个区块中的 378 个触点。原世界包和烧录副本各有独立摘要。烧录工具验证母本签核及 ROM 开放端口证明，按坐标写入副本，再从区块文件回读全部 2,048 位。

[烧录记录](../examples/picorv32/evidence/flash/flash.json)、[触点差异](../examples/picorv32/evidence/flash/changes.json)、[实际取指](../examples/picorv32/evidence/flash/rom-reads.csv)和[Java 盲测](../examples/picorv32/evidence/flash/raw-trace.csv)可离线复验。两种验证均得到第 13、25、37 拍分别向地址 `0x200` 写入 `0x0321`、`0x0322`、`0x0323`。烧录时不调用综合器或布线器。独立复验在采样完成后另行用新镜像展开 RTL，比较 40 拍的取指、完整 Q 和 24 路输出。

```powershell
uv run python -m examples.picorv32.verify_flash
uv run minechip flash build/pico-fast examples/picorv32/ram.S --out build/pico-burn --world --check 40
uv run minechip flash build/pico-fast --out build/pico-burn
```

### 按相同条件重建

以下命令均使用空输出目录。使用[分簇工程](../examples/picorv32/pico_board_clustered.minechip)或命令行时，原始 RTL、端口顺序、手动写入程序、停钟和恢复条件均保持一致。新建的实验世界和测试副本保存在工作区，命令不安装到玩家存档。

```powershell
uv run python -m examples.picorv32.build --clustered --out build/pico-seed
uv run python -m examples.picorv32.die_routes build/pico-seed/route.json --out build/pico-pair
uv run python -m examples.picorv32.build --clustered --floorplan build/pico-pair/dc.json --world --runs 2 --out build/pico-dc
uv run python -m examples.picorv32.build --clustered --floorplan build/pico-pair/fast.json --world --runs 2 --out build/pico-fast
uv run python -m tools.measure_wallclock build/pico-dc build/pico-fast --edges 240 --out build/pico-trunks
uv run python -m examples.picorv32.compare_compact build/pico-dc build/pico-fast --measurements build/pico-trunks --out build/trunks.json --select-route build/selected.json
uv run python -m tools.pico_trials --out build/trunks-raw --pack build/trunks.json build/pico-dc build/pico-fast
```

对比脚本先验证原始签核、镜像、全部双层布线、引脚和两次加载记录，再检查实测结果。两版都使用 `--objective wallclock --max-peak-per-gt 7268`。峰值预算取自收尾阶段紧凑版的实测上限。两次 240 拍合并吞吐更高且通过单刻上限，才允许用快线替代普通互连。原始布线路径摘要为 `990aa86fd67de3bd5dceec05dd5f65e9ee258f8a9d0cc7ed1ec3421c29f90fc0`，只排除互连选择字段。

### 互连实测裁决

[同布线 ABBA 原始记录与选择结果](../benchmarks/wallclock/picorv32/interconnect/comparison.json)中，除干线和回传实现外，两个候选的布线、引脚、程序、初态、峰值上限和 398 个加载区块全部相同。两者都通过 `CLOSED`。每轮各 240 拍，中间停钟，再核对恢复后的 120 拍。四轮共检查 1,017,600 对主从锁时间戳和 1,199,040 个门控窗口，锁线、开窗实测偏斜均为 0 GT。

| 顺序与时间戳 | 周期 GT | 有效 GT | 有效秒数 | 满载等效 Hz | 峰值变化/GT |
| --- | ---: | ---: | ---: | ---: | ---: |
| [普通 A1](../benchmarks/wallclock/picorv32/interconnect/take-0.zip) | 1,776 | 426,372 | 82.640257 | 2.905053 | 2,201 |
| [快线 B1](../benchmarks/wallclock/picorv32/interconnect/take-1.zip) | 1,464 | 351,416 | 76.338888 | 3.144377 | 2,239 |
| [快线 B2](../benchmarks/wallclock/picorv32/interconnect/take-2.zip) | 1,464 | 351,416 | 79.647726 | 3.013749 | 2,239 |
| [普通 A2](../benchmarks/wallclock/picorv32/interconnect/take-3.zip) | 1,776 | 426,372 | 79.747408 | 3.010434 | 2,201 |

**采用快线。** 合并实测从 2.956805 Hz 升至 3.077678 Hz，净增 4.09%。按板钟周期单独推算的加速幅度为 21.31%。实测每拍平均变化从 57,768 增至 58,725，峰值增加 38，仍低于 7,268 的预算。该结论仅覆盖本机、该布局和指定激励。原始记录还保留了两种互连的引脚表和通道坐标，离线重放可输出获胜布线。

```powershell
uv run python -m tools.pico_trials --out benchmarks/wallclock/picorv32/interconnect --selected-route build/winning.json
uv run python -m examples.picorv32.build --clustered --floorplan build/winning.json --out build/pico-die --world --runs 2
uv run minechip verify build/pico-die --rtl
```

## 紧凑版与最终裸 die 的同批实测

| 顺序与原始记录 | 周期 GT | 有效 GT | 有效秒数 | 满载等效 Hz | 峰值变化/GT |
| --- | ---: | ---: | ---: | ---: | ---: |
| [紧凑版 A1](../benchmarks/wallclock/picorv32/die/take-0.zip) | 1,756 | 422,376 | 273.593885 | 0.879161 | 7,268 |
| [裸 die B1](../benchmarks/wallclock/picorv32/die/take-1.zip) | 1,464 | 351,416 | 83.926717 | 2.860093 | 2,239 |
| [裸 die B2](../benchmarks/wallclock/picorv32/die/take-2.zip) | 1,464 | 351,416 | 79.662379 | 3.013195 | 2,239 |
| [紧凑版 A2](../benchmarks/wallclock/picorv32/die/take-3.zip) | 1,756 | 422,376 | 273.231410 | 0.880327 | 7,268 |

四轮共 960 拍，逐拍核对 1,779 个状态位和 24 个输出，共检查 2,216,640 对锁信号和 599,520 个门控窗口。全部运行零错误、零偏斜。两个裸 die 轮次各有 1,312 次开窗和 160 次实际写变化。每拍平均方块变化由 117,321 降到 58,725，峰值降幅 69.19%。合并持续吞吐为紧凑版的 **3.3358 倍**。

合并时分别以各版本有效 GT 总数除以有效秒数之和，再除以各自的真实板钟周期。上表和互连试验使用独立重载，故同一裸 die 在两批中分别测得 2.934649 和 3.077678 Hz。验收采用本表同批记录，不拼接跨批最快值。在原版 20 TPS 下，1,464 GT 仍需 73.2 秒，满载等效 Hz 是实验主机全速推进时的周期吞吐。

```powershell
uv run python -m tools.pico_trials --out benchmarks/wallclock/picorv32/die
uv run python -m tools.measure_wallclock build/pico-after build/pico-die --edges 240 --out build/pico-final-abba
uv run python -m examples.picorv32.compare_compact build/pico-after build/pico-die --measurements build/pico-final-abba --out build/pico-final.json
uv run python -m tools.pico_trials --out build/pico-final-evidence --pack build/pico-final.json build/pico-after build/pico-die
```

第一条命令仅需仓库内的原始数据。实机重测需要保留[紧凑版](compact-picorv32.md#重建和验收)和裸 die 的已签核工程及各自未运行过的实验室存档副本。

## 验收边界

分簇裸 die 的全量回归通过 3,293 项，跳过 137 项。最新原生路由器在 Windows 上另做 6 次独立冷编译，每次 `tests/test_compact_route.py` 的 15 项全通过。Ruff、文档和仓库检查通过，桌面端 Release 编译为 0 警告、0 错误。

本轮验收对象为同源 PicoRV32 及已签核的物理几何。数值不外推到其他 RTL、硬件主机或固件负载。立项文档第三节的可选实验未启动。
