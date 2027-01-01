# PicoRV32 裸 die 的版图与墙钟对照

> 完整回放需先[恢复历史计时包](../benchmarks/wallclock/README.md#历史计时包)。当前源码保留汇总和校验值。

本次使用[原有 RV32I 设计](../examples/picorv32/pico_board.sv)、同一份启动程序、同一份手动写入序列和相同的 Java 26.4 实验设置。A 是[上一轮 398 区块的裸 die](next-eda-results.md)，B 是本轮选用的九层写入网格。二者都用受保护铁轨和墙柱快线。比较反映整套架构改动的共同效果，无法将收益全部归给某一种器件。

## 物理结果

新版少加载 62 个区块，减少 78,373 个方块，体积下降 23.06%，周期缩短 11.75%。这四项仍没有达到[原始进阶目标](algorithm-ppa-and-mc-innovations.md)。

| 指标 | A 旧版 | B 新版 | 进阶目标 |
| --- | ---: | ---: | ---: |
| 加载区块 | 398 | 336 | ≤ 240 |
| 电路方块 | 794,792 | 716,419 | ≤ 550,000 |
| 宽 × 高 × 深 | 331 × 226 × 327 | 305 × 201 × 307 | 高 320–360 |
| 包围盒体积 | 24,461,562 | 18,820,635 | ≤ 12,000,000 |
| 板钟周期 | 1,464 GT | 1,292 GT | ≤ 1,050 GT |
| 时钟插入 | 426 GT | 370 GT | 保持零偏斜 |
| 反馈延迟 | 719 RT | 633 RT | 越低越好 |
| 主网格铜灯状态位 | 1 / 531 | 6 / 531 | 扩大替换范围 |
| 计算网格、写入网格层数 | 24、11 | 24、9 | 减少信号转发 |
| 中继器 | 192,215 | 170,534 | 减少 |
| 实体提取节点 | 279,375 | 252,138 | 减少 |
| BUF、NOT | 177,343、84,655 | 156,058、79,563 | 减少 |
| BUF 与 NOT 占比 | 93.78% | 93.45% | 降低 |
| 主通路红石粉 | 0 | 0 | 0 |

板钟采用实物振荡器两次上升沿间的 GT。工程总览中另有供外部激励使用的稳定取样间隔，不能用它除游戏刻率。一个 RT 为两个 GT。新的 633 RT 反馈路径仍要保留捕获余量，所得半周期为 323 RT。写入窗口宽 4 RT。

## 同机满载墙钟

[四次独立加载的签核、逐轮计时与裁决](../benchmarks/wallclock/picorv32/stacked/comparison.json)使用 A、B、B、A 的顺序。每次都从相应的干净存档启动，运行 120 拍，停钟一整周期，再运行 120 拍。共观察 960 拍。计时按 RUN 区间内真实经过的 GT 和纳秒合并，保留运行中的垃圾回收停顿。排除刻意停钟和 JVM 启动时间。已暂停后台的第二轮 pytest，在四轮结束后才恢复。

| 顺序 | 板 | 加载区块 | 周期 GT | RUN 区间 GT | 耗时 s | 等效 Hz | 单 GT 峰值 |
| ---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | A | 398 | 1,464 | 351,416 | 83.957 | 2.859079 | 2,239 |
| 2 | B | 336 | 1,292 | 310,330 | 78.978 | 3.041289 | 2,221 |
| 3 | B | 336 | 1,292 | 310,330 | 81.978 | 2.929958 | 2,221 |
| 4 | A | 398 | 1,464 | 351,416 | 78.154 | 3.071335 | 2,239 |

| 合并指标 | A | B |
| --- | ---: | ---: |
| 满载等效 Hz | 2.961409 | 2.984585 |
| 加速 GT/s | 4,335.50 | 3,856.08 |
| 每拍耗时 ms | 337.68 | 335.05 |
| 每拍方块状态变化 | 58,725.2 | 58,045.0 |
| 每拍邻居调用 | 836,693.9 | 838,228.2 |
| 单 GT 最高变化数 | 2,239 | 2,221 |

同批合并变化为 **+0.78%**。峰值上限为每 GT 7,268 次方块变化。B 在峰值上限内获得更高的合并吞吐，按本次墙钟规则选中 B。旧表中的 2.934649 Hz 来自另一次试验，本轮百分比只使用上表的同批 A 和 B。新版未达到 4.5–5.0 Hz 的进阶目标。

将第一次 B 与前面的 A 配对，第二次 B 与后面的 A 配对，变化分别为 +6.37% 和 -4.60%。只有两次配对，数据只说明这台机器在本次负载下的表现。板钟周期缩短 11.75%，但每秒能推进多少 GT 也受服务器运行负载影响，二者需分开读。

四轮合计核对 1,012,800 对锁线时间戳和 1,201,440 个门控观测窗口。主从锁和开窗偏斜均为 0 GT，门宽为 8 GT。每轮 240 次实际取指均与同源 RTL 匹配。用 `uv run python -m tools.pico_trials --out benchmarks/wallclock/picorv32/stacked` 可直接回放四包原始数据，无需重启游戏。

## 同机位观察

三个视图均为左 A、右 B。斜视图右侧可看到旧版伸出主体的蓝色回路线，新版把相关支路收在铜灯接点附近。立面图中间的竖向通道变短，左右两块存储阵列仍可辨认。点击图片可放大。每个视图在两侧使用同一组正交相机轴、相同的每格 3.125 像素和相同光照，只把两颗芯片的包围盒中心对齐。[渲染器](../tools/pico_render/die_pair.py)读取 Java 自身保存的区块，复核 ZIP 及逐坐标快照摘要，再按方块状态生成三维几何。每像素取 16 个深度样本。玻璃采用不透明色标，便于辨读支撑面。没有裁掉毛刺、隐藏底层、拼接线路或添加外壳。

![同一斜上方视角下的裸 die 左右对照](https://raw.githubusercontent.com/EricYXZ/MineChip/e4a96d94b2a1256cda698c2fcda4ef680b860fc0/docs/images/stacked/die-oblique.png)

![沿 Z 轴观察跨层间距与空腔](https://raw.githubusercontent.com/EricYXZ/MineChip/e4a96d94b2a1256cda698c2fcda4ef680b860fc0/docs/images/stacked/die-elevation.png)

![沿 Y 轴观察顶部寄存器和总线走向](https://raw.githubusercontent.com/EricYXZ/MineChip/e4a96d94b2a1256cda698c2fcda4ef680b860fc0/docs/images/stacked/die-plan.png)

[相机轴和图像摘要](images/stacked/die-pair.json) · [新旧三维几何、模块逐项数据和门数](../examples/picorv32/evidence/stacked/shape.json)

| 实体几何指标 | A | B |
| --- | ---: | ---: |
| XZ 长宽比 | 1.0122 | 1.0066 |
| 包围盒内方块占比 | 3.249% | 3.807% |
| XZ 投影覆盖率 | 61.60% | 62.24% |
| XY 投影覆盖率 | 55.60% | 58.62% |
| ZY 投影覆盖率 | 41.27% | 47.88% |
| 内部全空的 8³ 小格 | 6,105 | 3,674 |
| 最长连续内部空档 | 17 个小格 | 13 个小格 |
| 窄突出区内的方块数 | 334 | 0 |
| 离群突出率 | 0.0420% | 0% |
| 跨层投影均衡度 | 70.58% | 78.45% |
| 同一 XZ 柱上的最大回传方块数 | 167 | 143 |
| 存储宏矩形度 | 63.50% | 63.50% |
| 捕获层寄存器簇矩形度 | 18.29% | 19.76% |
| 24 路输出所在的 Z 平面数 | 10 | 8 |

[计量算法](../src/rededa/pnr/die_shape.py)从整片最小 X、Z 坐标开始，每 8×8 格划一个格子。在最大四邻接投影中，每个完整占用的 2×2 格子方阵都归入主体。主体外再容许一格正交邻接余量，余下窄条中的实际方块数除以全片方块数，就是离群突出率。该指标能检出投影中远离主体的细线，不保证每层都呈理想矩形。旧板的 334 个离群方块包括 202 个存储时钟方块和 132 个信号方块。中间版仍有 168 个时钟方块在外侧。把较远支路的横段内移 8 格并按实体线路重新平衡延迟后，这一计数降至零。

对内部空腔另做三维检查。把全片分成 8×8×8 的小格，对每根 XZ 柱只考察最低与最高有方块的小格之间的部分。两端以外的空气不计，整格为空才计入空档。新版的内部空格减少 39.82%，仍有连续 13 个小格的竖向空档。

自下而上每 16 格取一层，统计各层不同 XZ 坐标数。跨层均衡度等于 1 减去各层占用量相对均值的绝对差之和除以两倍总量，最上方不足 16 格的部分也计算。宏矩形度按 ROM、RAM 和寄存器堆实际投影面积之和除以各自矩形面积之和。寄存器簇按捕获高度和逻辑簇分组，在 8×6 的实际接点格上计算同一比率。选优先保留墙钟成本，成本相等时优先选择突出少、外形紧凑、跨层均衡且模块更规整的方案。签核时重新读取全部方块并核对计分。

## 独立验证与程序换写

布线、轨道约束求解、方块提取和 RedProof 均使用 MineChip 自研实现。源程序等价证明覆盖全部 1,779 个状态位和 24 个输出，共 1,803 位。另把 ROM 的 32 个读出端口全部开放为任意输入，通过 1,809 位插口证明，并在 2,048 个触点全部装满时定板钟。新布局可以从 RTL 冷启动，或读取[原始路线文件](../examples/picorv32/evidence/stacked/route.json)回放。重新构造后逐个比对了 716,419 个方块的坐标、方块状态、网络标签、用途和外形统计。

[双轮回读与整机签核](../examples/picorv32/evidence/stacked/closure.json) · [物理签核](../examples/picorv32/evidence/stacked/signoff.json) · [外框与实例](../examples/picorv32/evidence/stacked/floorplan.json) · [34 口接线表](../examples/picorv32/evidence/stacked/pin-map.json)

Java 26.4 从空白世界放置后独立读回全部方块。两份重新载入的副本分别检查 181 组稳定样本。上电运行 31 拍后停钟，保持 1,292 GT，再恢复 31 拍。62 拍全部通过，检查了 496 个来自 8 条脉冲源的脉冲，1,254 位门控存储中共开窗 288 次，发生 44 次位变化。1,254 位由 1,248 个阵列存储位和 6 个铜灯触发器组成。锁线及门控的最坏偏斜均为 0 GT。

在已签核存档的副本上用 [ram.S](../examples/picorv32/ram.S) 换入 4 条指令和 60 个 NOP。保留原布局、布线与时钟，25 个区块内增加 79 个火把、移除 299 个，回读 64 × 32 位。盲测监视器只获得接点坐标和采样时刻。在采样之后单独展开新程序的 RTL，40 拍逐位核对取指、1,779 位状态和 24 路输出。第 13、25、37 拍依次向地址 `0x200` 写入 `0x0321`、`0x0322`、`0x0323`。

[换码凭据](../examples/picorv32/evidence/stacked/flash/flash.json) · [触点差分](../examples/picorv32/evidence/stacked/flash/changes.json) · [全 ROM 回读](../examples/picorv32/evidence/stacked/flash/readback.json) · [实际取指](../examples/picorv32/evidence/stacked/flash/rom-reads.csv) · [40 拍原始采样](../examples/picorv32/evidence/stacked/flash/raw-trace.csv)

## 六条主线的实现边界

1. **立体叠放。** 两个存储宏共用读出高度，计算寄存器分布在第 6、12、18、24 层，计算与写入首层间距收至 82 格。成品高度为 201 格。这次实际收益来自压缩层距和缩小平面，尚未把 ALU 与控制簇重排成 320–360 格高的独立多层计算芯片。
2. **原生复合逻辑。** 映射时找到 124 个复合切分，包括 81 个 MUX2、31 个 XNOR2、1 个半加器以及 11 个其他组合。431 个预选转角中，233 个经过实际邻接、极性和延迟检查后使用减法比较器，节约 1,851 块。复合切分和物理转角是不同统计口径。详见[映射与局部绕线实验](cluster-native-cuts.md)。
3. **铜灯和写门控。** 六个 `cursor` 位均按激励方程生成真实触发器。另识别出 19 组共 264 位共享写使能，独立字单元通过 LVS，接回计算切片的 549 个端点通过 RedProof。后者仍是[门控切片实验](../examples/picorv32/evidence/gated-words.json)，没有把 264 位记入本次整机收益。
4. **时钟与关键路径。** 从实际存储解码、读出、回传和捕获算到达时间，按 8、4、0 格收紧预留。路径重排与局部整数求解修好 7 处墙柱顶端阻塞。525 处候选均有合法空间，最终只在决定反馈时限的 16 处使用墙柱。详见[布线步骤及冷重建摘要](stacked-decks.md)。
5. **存储端口和区块阶梯。** 联合重排有固定读写端点的两层网格，折叠仅负责转发的 182 条末端中继。写入路线从 13,080 步升至 14,031 步，但计算路线从 146,342 步降至 123,332 步。扫描全部 256 种平移相位后，加载范围从 349 区块缩至 336。额外三轮局部切割虽可再减方块，却多占两区块，故保留 336 区块版。
6. **外形与收口。** 输入、时钟和 RUN 都在 Z = −12 的北面，24 个输出仍是分布式短接点。[单排输出](../examples/picorv32/evidence/output-row-1.json)和[双排输出](../examples/picorv32/evidence/output-row-2.json)均通过独立 LVS 及 34 口检查，反馈分别为 772 和 697 RT。它们是可选实验。主板未实现全部输出同面，也未消除所有内部空腔，存储模块矩形度未变。

## 游戏特性实验

[区块段局部性](section-locality.md)采用同一块 1,324 方块、9 区块、160 GT 的计数板，只改变 Y 方向的 16 格相位。两组均通过两轮冷读，ABBA 及反向 BAAB 合计 1,920 拍。有效热点段数从 9.03 降至 7.30，实测合并频率却从 57.280914 降至 55.996063 Hz，下降 2.24%。不将这项策略设为默认。该试验不能外推到所有 PicoRV32 负载。

## 复现

下面的命令使用空输出目录。A 从[基线重建步骤](next-eda-results.md#按相同条件重建)取得，这里沿用该步骤中的 `build/pico-fast`。必须保留与工程签核摘要匹配的干净实验室存档。B 可用下列第一条命令从已归档的坐标重建。若要重新搜索布线，先执行[冷启动布线](stacked-decks.md)，再使用 `--clustered --floorplan <route.json>`。自动测试不会安装到玩家存档。

```powershell
uv run python -m examples.picorv32.build --stacked --out build/stacked --world --runs 2
uv run python -m examples.picorv32.shape_report build/pico-fast build/stacked --out build/geometry.json
uv run python -m tools.pico_render.die_pair build/pico-fast build/stacked --out build/die-pair
uv run python -m minechip flash build/stacked examples/picorv32/ram.S --out build/stacked-burn --world --check 40
uv run python -m examples.picorv32.verify_flash build/stacked-burn
uv run python -m tools.measure_wallclock build/pico-fast build/stacked --edges 240 --out build/stacked-abba
uv run python -m examples.picorv32.compare_compact build/pico-fast build/stacked --architecture --measurements build/stacked-abba --out build/stacked-result.json
uv run python -m tools.pico_trials --out build/stacked-trials --pack build/stacked-result.json build/pico-fast build/stacked
```

可在无游戏环境运行 `uv run python -m examples.picorv32.verify_flash examples/picorv32/evidence/stacked/flash` 回放盲烧结果，或运行 `uv run python -m tools.section_trial` 重算区块段对照。

测量模式 `--architecture` 允许两颗芯片采用不同的布线和引脚坐标。它同时核对源 RTL、程序、输入激励、工艺、墙钟模型、运行模式、峰值上限和签核摘要。原有的同布线互连对照仍要求除互连本身以外的物理条件一致。
