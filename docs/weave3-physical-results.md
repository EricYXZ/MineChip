# Weave 3 三维底座验收记录

> 完整回放需先[恢复历史计时包](../benchmarks/wallclock/README.md#历史计时包)。当前源码保留汇总和校验值。

[物理底座方案](weave3-physical-breakthrough.md)的正式 B 板由默认入口直接冷编译。PicoRV32 占 **144 个加载区块、545,726 个方块**，外框 **191 × 284 × 207 格**。Java 26.4 两轮持续运行合并为 **5.277672 等效 Hz**，每拍 **521,769.66 次邻居调用**。相同机器和输入下，吞吐较旧 stacked 板提高 69.36%，邻居调用减少 37.75%。

[完整数值和证据摘要](../benchmarks/wallclock/picorv32/weave3/comparison.json) · [冷编译清单](../benchmarks/wallclock/picorv32/weave3/cold/cold.json) · [四轮计时](../benchmarks/wallclock/picorv32/weave3/campaign/measurements.json) · [盲测记录](../benchmarks/wallclock/picorv32/weave3/flash/flash.json) · [离线重放器](../tools/weave3_replay.py)

![相同比例正交斜视，左侧为旧 stacked 基线，右侧为本次默认冷编译的 PicoRV32](../benchmarks/wallclock/picorv32/weave3/views/die-oblique.png)

## 同一份冷编译结果贯穿验收

Phase 0 在 `5c1cf3f` 独立固化去特化基线。全量测试 3,406 项通过，137 项因可选夹具缺失或运行环境未启用而跳过。通用化审计覆盖 254 个文件，违规为零。文档、Ruff、桌面 Release 和暂存区审计均通过。

Phase 1 的[单板实验](weave3-microbench.md)和斜向链补测分别保存在 `c8e7786` 与 `0f97ecf`。8、16、32 位字门控和受保护的下行墙柱在正反两种顺序均胜出。L=4/8/12 的短粉加标靶、受保护水平铁轨、4-bit Hex 和斜向火把链被淘汰。墙柱需要额外支撑、单调发端与可恢复的已知初相，使用范围限于满足协议的下行路径。

Phase 2 在 `27d4284` 更换[布线、调度与独立反提](weave3-mesh.md)。跨设计冷编译暴露的窄外框时钟环、存储端口恢复和独立寄存器组调度问题分别在 `c74bdb6`、`15dd8d3` 修复。随后从空目录重新跑完全部设计。PicoRV32 的 `layout.json`、`route.json`、`physical.json`、`osc.json` 和 `place.mcfunction` 与第六版默认冷编译逐字节一致。

Phase 3 每个设计使用新的进程和空目录。命令只带源文件及 `--out`，由公开的 `minechip` 入口选择顶层、物理选项和网格。SERV 跨目录传入 15 个源文件，包含顶层和 14 个依赖。其余 7 项各给一个入口。没有输入检查点或外框，也没有用冷编译后的搜索结果替换测试板。PicoRV32 本次冷编译用时 252.551 秒。冷编译记录保留当时的 `LAYOUT_PROVED`，发布结果另列在各工程的 `closure.json`。

[第二次冷编译](../benchmarks/wallclock/picorv32/weave3/cold/repeat.json)将 `PYTHONHASHSEED` 从 0 改为 2026，另开八个空目录。全部完成后才打开第一批签核文件，比对各工程实际生成的版图、物理图、放置命令、引脚、路线、振荡器和 ROM 映射。44 份文件的 SHA-256 全部一致，PicoRV32 用时 250.170 秒。第二批全程有 175 个外部负载采样区间。两批的 RedProof 耗时会变化，单独核对证明结论、RTL 及物理图摘要。

另做[整板重命名实验](../benchmarks/wallclock/picorv32/weave3/identity.json)。从解析树取得 247 个标识符，用种子 9503 重命名全部声明和引用，同时更换 3 个源文件名。反向替换能逐字节恢复输入。默认冷编译后，排序比较每一块的 X、Y、Z 和完整方块状态，545,726 块全部相同，几何摘要为 `0ea8eea7d2b882f28c1144e23f0737009c38159269f332f816ce18299df286a7`。含网名的版图与物理图文件摘要会改变。两份独立证明的覆盖位数、时序、材料、分支和投影指标均保持一致。重命名副本验证至 `LAYOUT_PROVED`，Java 测量使用原名冷编译板。

| RTL 与类别 | 外框 X × Y × Z | 方块 | RedProof 位数 | 每次重载的样本 |
| --- | ---: | ---: | ---: | ---: |
| `alu` 组合逻辑 | 18 × 38 × 13 | 753 | 2 | 65 |
| `traffic_lights` 顺序控制 | 25 × 38 × 49 | 1,906 | 15 | 193 |
| `inline_memory` 推断存储 | 35 × 70 × 55 | 4,518 | 20 | 198 |
| `generated_banks` 多存储体 | 69 × 98 × 75 | 13,152 | 63 | 214 |
| `micro8s` 微控制器 | 79 × 288 × 95 | 129,142 | 148 | 193 |
| `serv_falling_compact` 位串行处理器 | 124 × 122 × 142 | 151,403 | 284 | 193 |
| `vex_well8` 流水处理器 | 153 × 150 × 174 | 251,828 | 511 | 193 |
| `pico_board` PicoRV32 | 191 × 284 × 207 | 545,726 | 1,803 | 193 |

八个工程全部通过两次独立重载，状态均为 `CLOSED`。重新执行 `minechip verify --rtl` 后八项均为 `PASS`，没有跳过的工程。按表中行序，[发布及换码的单机负载记录](../benchmarks/wallclock/picorv32/weave3/campaign/publication.json)分别覆盖 23、31、32、36、56、46、63、111 个发布采样区间，换码另有 17 个区间，均通过洁净度检查。所有世界 ZIP 留在构建目录，未安装到玩家存档。

VexRiscv 的[签核范围](../benchmarks/wallclock/picorv32/weave3/cold/vex_well8/closure.json)要求上电时 Q 全零。归纳证明使用 176 个相位，最后 82 个相位形成循环。原状态 2,053 位与输出 128 位的证明覆盖 2,181 位，投影为 383 位状态与 128 位输出后，再对实物检查 511 位。该结论不能推广到任意初始状态。

两类存储分别覆盖全部 16 位和 60 位的双向写翻转与读出。第三次装载只读 34 个样本，无写入、无时钟边沿，分别保留 7 个和 34 个置位。PicoRV32 另对开放指令插口证明 1,809 位，指令输入的 32 位均为自由变量。常规 1,803 位包含 1,779 位 Q 与 24 位输出。

## 实物和布线

A 为[上一代 stacked 实物](stacked-results.md)。这里的 B 与[首轮失败候选](weave3-results.md)分开记录。每个数都对应完整裸片，包含底部存储、外部触点、时钟、支撑和所有返回通路。

验收器核对 A 的[已发布签核](../examples/picorv32/evidence/stacked/signoff.json)、物理图、存档方块快照、路由、版图和板钟周期，防止换一块更慢的板作分母。另作完整工程复核时，当前版 `minechip verify --rtl` 在 A 的旧离线活动预测上报 `forecast differs from extracted activity`。产生这份旧预测的工具按信号名及字典序生成激励，去特化之后按端口次序生成激励。保留原文件，用 `a47487e` 的验证器重新证明 A、逐块读回 716,419 块并核对两轮各 181 个样本，结果为 `PASS`。两板的正式 240 拍实测均用当前工具从原始遥测重算，不使用旧预测值。

| 指标 | A | B | 变化 |
| --- | ---: | ---: | ---: |
| 加载区块 | 336 | 144 | −57.14% |
| 方块 | 716,419 | 545,726 | −23.83% |
| X × Y × Z | 305 × 201 × 307 | 191 × 284 × 207 | 高度增加 83 格 |
| 水平包围面积 | 93,635 | 39,537 | −57.78% |
| 体积 | 18,820,635 | 11,228,508 | −40.34% |
| 板钟周期 | 1,292 GT | 888 GT | −31.27% |
| 中继器方块 | 170,534 | 113,326 | −33.55% |
| 反提图 `BUF + NOT` | 235,621 / 252,138 | 185,170 / 201,880 | 数量 −21.41% |
| `BUF + NOT` 占比 | 93.45% | 91.72% | −1.73 个百分点 |
| 脉冲源 / 门控位 | 8 / 1,254 | 41 / 1,518 | 多覆盖 264 位 |
| 每 16 格投影均衡度 | 78.4478% | 85.1264% | +6.68 个百分点 |
| 离群率 / 实测接收端偏斜 | 0% / 0 GT | 0% / 0 GT | 保持为零 |

B 的 144 是 Java 实际加载并确认可执行方块刻的区块列数。矩形外框横跨 12 × 13 列，施工说明用一条矩形加载命令覆盖 156 列，其中 12 列没有电路。两种计数均包含北侧的控制触点。

两层可写存储和一层程序 ROM 共用水平空间。计算区允许同面沿 X 和 Z 转向，也可以沿同一列连续升高。调度省去 15,448 个无计算过层转接，抬高 264 个 Q 的发射位置。独立反提数出 12,916 个分支、18,609 个水平转向和 4,991 块墙。连续单扇出直立火把达到三级及以上的上行列有 5,518 根，另有 3,654 根两级列。上行列要计反相和延迟。局部水平线仍有短距中继，三种短粉和铁轨都未取得可以替换它们的实测收益。转发节点占比仍高，主要改善来自转发总量和翻转活动下降。

7 个共享使能控制 33 条八位锁存带，另有 2 路存储脉冲和 6 路翻转单元脉冲。B 每 240 拍记录 9,840 个合格源脉冲、40,152 次实际开窗和 3,225 次门控位变化。各源按到存储单元的路程错开发射，源端时间跨度为 222 GT。最终收端的主从锁、锁间离散度和门控开窗偏斜均为 0 GT。时钟插入 207 RT，反馈 429 RT，读出 432 RT，建立裕量 15 RT。

[几何评分](../src/rededa/pnr/die_shape.py)从整板最低点向上每 16 格取一段，投影计数为每段去重后的 X/Z 坐标数。均衡度等于 1 减去各段相对均值的绝对偏差总和除以全部投影计数的两倍。B 有 18 段，含最上面不满 16 格的一段。计数范围为 2,876 至 13,961，底部仍有存储层之间的空隙。85.1264% 衡量各段投影的均衡程度，整盒体素占用率为 4.8602%。

## 洁净单机 ABBA

A、B 的三份 RTL 源文件摘要集合、展开的参考图和启动程序一致。自动解析引起文件顺序变化，拼接源码摘要随之改变。两板的独立手动重载每轮分别为 181 和 193 个样本。持续运行统一使用 240 拍，8 位数据输入及手动时钟保持低电平，RUN 单独控制。每轮运行 120 拍后暂停至少一个完整板钟，再恢复 120 拍。四轮均对照同一份逐拍 RTL 状态与输出。

| 顺序 | 板 | 计时 GT | 墙钟秒数 | GT/s | 等效 Hz | 邻居调用总数 |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | A | 310,330 | 76.8201075 | 4,039.70 | 3.126701 | 201,174,778 |
| 2 | B | 213,730 | 45.8702292 | 4,659.45 | 5.247127 | 125,224,718 |
| 3 | B | 213,730 | 45.3392821 | 4,714.01 | 5.308574 | 125,224,718 |
| 4 | A | 310,330 | 77.3359256 | 4,012.75 | 3.105846 | 201,174,778 |

[主机记录与整组裁决](../benchmarks/wallclock/picorv32/weave3/campaign/attempts.json)显示第一组即通过。启动前检查其他编译、测试、JVM 和可用内存，测试中每 3 秒记录一次外部 CPU 负载，四轮共 118 个采样区间。同板速度按两轮最大值除以最小值减一，直接比较原始游戏刻和纳秒计数构成的分数。A 波动 0.6715%，B 波动 1.1711%。任一轮受污染或同板波动超过 10% 时，整组保留为无效，四轮一起重跑。

| 两轮合并 | A | B |
| --- | ---: | ---: |
| 游戏刻 / 秒 | 4,026.18 | 4,686.57 |
| 满载等效 Hz | 3.116239 | 5.277672 |
| 每拍邻居调用 | 838,228.24 | 521,769.66 |
| 每拍状态变化 | 58,045.04 | 37,898.38 |
| 单 GT 状态变化峰值 | 2,221 | 1,591 |

等效 Hz 按两轮所有 RUN 段的合计游戏刻除以实耗秒数，再除以对应板钟周期。保留计时内的慢帧与 JVM 停顿。计数从采集时已记录摘要的 `wallclock.csv` 逐 GT 累加，再逐段核对 `activity.csv` 的邻居调用、变化量、变化峰值和末次变化时刻。发布时 B 的 24 拍短测为 4.1326 等效 Hz，未混入长测。成绩适用于本机加速运行的 Java 探针。在常速 20 TPS 下，一拍仍需 888 GT，即 44.4 秒，约 0.02252 Hz。

## 原位烧录与正交三视图

从 B 的已签核世界副本烧录 [ram.S](../examples/picorv32/ram.S)。4 个程序字加 60 个 NOP，2,048 个触点中仅 378 个掩膜位变化。重新读取存档后，在不给 Java 参考结果的条件下仅操作 RUN。进程退出后重建带新程序的 RTL，逐拍核对全部 Q、输出、ROM 地址、读数与采样时刻。40 拍内对 `0x200` 的三次写入为第 13 拍 `0x321`、第 25 拍 `0x322`、第 37 拍 `0x323`。路由、布局、CPU 和插口证明均绑定到原板。

[掩膜变化明细](../benchmarks/wallclock/picorv32/weave3/flash/changes.json)中有 299 位从 1 变为 0，79 位从 0 变为 1。换码后火把净减少 220 支，共 545,506 块。性能表使用启动程序原板的 545,726 块。两个世界中，手动时钟位于 `(95, 40, -16)`，RUN 位于 `(100, 40, -16)`。

[渲染清单](../benchmarks/wallclock/picorv32/weave3/views/die-pair.json)记录世界快照、相机矩阵、分辨率及图像摘要。每张图左 A 右 B，共用正交相机，比例为每格 3.125 像素，每像素采样 16 次。没有为突出结构单独裁切或缩放。

![完整俯视对照](../benchmarks/wallclock/picorv32/weave3/views/die-plan.png)

![完整正立面对照](../benchmarks/wallclock/picorv32/weave3/views/die-elevation.png)

## 复核与重新采集

已归档的四个 `take-*.zip` 只包含遥测和验证所需文件。下面的重放使用本地 RTL，重新核对四轮共 960 拍的物理状态、锁线、开窗、计时和活动表，并检查八个冷编译签核摘要、盲测与图片。无需启动游戏。世界文件和完整方块表只在本机签核时重读。

```powershell
uv run python -m tools.weave3_replay
```

若保留了 A 的完整发布工程，可用独立源码目录复核它的历史离线预测。这里仅给该次验证进程选择归档源码，完成后恢复原环境。需要包含该提交的 Git 历史。

```powershell
$old = 'build/stacked-verifier-a47487e'
git archive --format=zip --output="$old.zip" a47487e -- src pyproject.toml
Expand-Archive -LiteralPath "$old.zip" -DestinationPath $old
$previous = $env:PYTHONPATH
try {
    $env:PYTHONPATH = (Resolve-Path -LiteralPath "$old/src").Path
    & .venv/Scripts/python.exe -X utf8 -m minechip verify --rtl --json build/gen3/final
} finally {
    $env:PYTHONPATH = $previous
}
```

重新采集需要[Java 运行环境](runtime.md)、独占的测量时间和已签核的旧 stacked 板 A。A 要连同对应的干净实验室存档保留，重建方法见[旧板复现](stacked-results.md#复现)。以下命令从仓库根目录运行，新建的目录应当为空。使用 `--no-install` 保留玩家已有存档。各次发布和 ABBA 期间不要并发运行编译、压缩或测试任务。

```powershell
$py = '.venv/Scripts/python.exe'
$a = 'build/gen3/final'
$d = 'build/weave3-repeat'
$b = "$d/cold-run/pico_board"
$env:PYTHONHASHSEED = '0'
& $py -m tools.weave3_cold --out "$d/cold-run"
$cases = Get-Content -Raw -Encoding utf8 "$d/cold-run/cold.json" | ConvertFrom-Json
foreach ($case in $cases) {
    $board = Join-Path "$d/cold-run" $case.top
    & $py -m tools.quiet_host "$d/release-$($case.top).host.json" release $board --no-install --runs 2
    if ($LASTEXITCODE -ne 0) { throw "Release failed for $board" }
    & $py -m minechip verify $board --rtl
    if ($LASTEXITCODE -ne 0) { throw "Verification failed for $board" }
}
& $py -m tools.measure_wallclock $a $b --out "$d/abba" --edges 240
& $py -m tools.quiet_host "$d/blind-flash.host.json" flash $b examples/picorv32/ram.S --out "$d/burn" --world --check 40
& $py -m examples.picorv32.verify_flash "$d/burn"
& $py -m tools.pico_render.die_pair $a $b --out "$d/views"
& $py -m tools.weave3_acceptance $a $b "$d/abba" "$d/burn" "$d/views" --out "$d/acceptance.json"
$env:PYTHONHASHSEED = '2026'
& $py -m tools.weave3_cold --out "$d/cold-repeat" --repeat-of "$d/cold-run"
& $py -m tools.weave3_replay --out "$d/portable" --repeat "$d/cold-repeat/repeat.json" --hosts $d --pack $a $b "$d/abba" "$d/burn" "$d/views"
$env:PYTHONHASHSEED = '0'
& $py -m tools.weave3_identity $b --out "$d/renamed" --seed 9503
& $py -m tools.weave3_identity $b --out "$d/renamed" --seed 9503 --replay
```
