# 组合与时序硬宏互联

已有 `LAYOUT_PROVED` 或 `CLOSED` 的 Weave 周边引脚工程可以直接作硬宏。单线组合模式下，发送端的方块、引脚和禁布区保留原坐标。接收端整体旋转和平移，原输入拉杆位置改作链路末端，拉杆背后的接线方块和内部电路保留。存储阵列的原位增量流程见[存储宏交换视图](macro-export.md)。

## 复用和替换

以下命令把[请求合并器](../examples/links/request.sv)连到[可反相显示器](../examples/links/polarity.sv)。用 `--connect 发送端输出:接收端输入` 选择一对端口，`--link-span` 指发送中继器到接收接线方块的距离，允许 7 到 256 格。

```powershell
minechip examples/links/request.sv --mapper compound --effort fast --out build/request
minechip examples/links/polarity.sv --mapper compound --effort fast --out build/polarity
minechip link pack build/request --out build/request-lib
minechip link verify build/request-lib
minechip link build/request-lib build/polarity --connect req:req --link-span 69 --io pads --out build/link69-pads
minechip link build/request-lib build/polarity --connect req:req --link-span 69 --io rail --out build/link69-rail
minechip link verify build/link69-rail
minechip compare build/link69-pads build/link69-rail --matched --html build/link69-comparison.html
```

打开 `build/link69-comparison.html` 可切换基准、查看材料变化和墙钟负载。未连接板钟时，计量窗口表示手动采样吞吐量。标称频率按 20 GT/s 换算，相对代价按每拍的加权更新计算。满载实测单独列出，缺少记录时显示短横线。

打包可选。若要分享单文件，用 `minechip link pack build/request --out build/request.zip`。命令行可直接传入这个 ZIP，也可以在本地解压后从桌面「模板库 → 连接硬宏」打开目录。重验时使用 `minechip link verify build/request.zip`。

新工程保留两份可独立重放的证据，删除父工程后仍能复核。更换为[带静音的显示器](../examples/links/mute.sv)时，直接把原工程的 `masters/src` 作发送端。

```powershell
minechip examples/links/mute.sv --mapper compound --effort fast --out build/mute
minechip link build/link69-rail/masters/src build/mute --connect req:req --io rail --out build/muted
minechip simulate build/muted --inputs '{"src_a":1}' --gt
```

## 多文件、总线与多级连接

使用同一 Weave 工艺和原生 RedProof。打包时按每个模块独立归档编译单元、`include` 头文件、宏定义和参数。参考 RTL 按原有低位到高位顺序绑定，两条等宽总线可以使用不同的起始下标和方向。顶层未连接的引脚保留，加上实例名前缀，`a[0]` 展开为 `a_0`。拒绝同名冲突、重复驱动、总线位数不等、数据驱动时钟和宏间反馈环。

```powershell
minechip examples/links/wide_request.sv examples/links/any_bit.sv -P W=12 --mapper factor --effort fast --out build/wide
minechip link pack build/wide --out build/wide.zip
minechip link build/wide.zip build/polarity --connect req:req --io rail --out build/wide-linked
minechip link core=build/request display=build/polarity mute=build/mute --connect core.req:display.req --connect display.lamp:mute.req --link-span 8 --top request_chain --out build/three
```

`wide_request` 引用 [threshold.svh](../examples/links/threshold.svh) 和 [any_bit.sv](../examples/links/any_bit.sv)。两个模块合计有 13 个外部输入位。较宽的电路按单比特行走、全高和全低等定向轨迹进行 GT 预检，RedProof 仍覆盖全部二值输入。小型单线连接保留原有的完整定向转换遍历，宽度大于 10 时切换为定向样本。多线组合网络的遍历阈值为 6 位。

重复 `--connect` 可同时连接多组端口。省略实例名时依次使用 `src`、`dst`、`m2` 等。例如两片二位加法器可同时用 `--connect sum:a --connect cout:cin` 连接三条物理线。重复指定同一输出可驱动不同接收端。桌面「连接硬宏」可选择整条总线或单个引脚，并可添加硬宏、连线和复用布局。多级网络使用中继器和分层交叉通道，`--link-span` 是模块间的预留距离。实际延迟从体素逐位提取，见 `report.json` 的 `predicted.links`。

用 [12 位总线](../examples/links/bus12.sv) 在两个实例间同时传输十二条独立信号。预检覆盖 29 个样本，顶层有 14 个外部输入，12 个输出都通过等价证明。

```powershell
minechip examples/links/bus12.sv --mapper factor --topology matrix --effort fast --out build/bus12
minechip link build/bus12 build/bus12 --connect result:payload --link-span 8 --out build/parallel12
minechip link verify build/parallel12
```

## 固定 CPU，更换外设

下面的 [4 位 CPU](../examples/links/nibble_cpu.sv) 有取立即数、加法、输出、跳转四条指令，共 10 位状态。用 `--macro logic` 将程序展开成固定逻辑。第一份工程把四位输出接到 [LED 面板](../examples/links/led_bank.sv)，第二份替换成 [反相面板](../examples/links/led_invert.sv)。

```powershell
minechip examples/links/nibble_cpu.sv --macro logic --mapper factor --clock-source external --topology matrix --effort fast --out build/cpu
minechip examples/links/led_bank.sv --mapper factor --topology matrix --effort fast --out build/panel
minechip examples/links/led_invert.sv --mapper factor --topology matrix --effort fast --out build/inverse
minechip link pack build/cpu --out build/cpu.zip
minechip link core=build/cpu.zip screen=build/panel --connect core.port:screen.data --link-span 8 --top cpu_board --out build/cpu1
minechip link core=build/cpu.zip screen=build/inverse --connect core.port:screen.data --link-span 8 --top cpu_board --out build/cpu2 --reuse build/cpu1
minechip link verify build/cpu2
```

完整装配允许一个时序核心和多个组合外设。固定核心的旋转为 R0、位移为零，原寄存器、时钟和支撑结构保持不变。`--reuse` 按实例名和签核摘要锁定未更改的物理宏，冲突会明确报错。整板重新提取 LVS、证明当前时刻输出和下一状态，并核对 GT 预检及 `parked-layout`。需要完整世界验收时对该版本运行 `minechip release`。

### 只构建改动区域

大核只需装配边界时，给首个实例指定已签核的核心，添加 `--overlay`。输出为实际外设和连线，可接至原板。外部写入可指向普通输入插座，例如额外增加 `ctrl=build/request` 及 `--connect ctrl.req:core.reset`。连接时仅将指定输入拉杆替换为接收中继器并增加下方支撑，要求原支撑位置空闲。核心输出直接读取强驱动灯，无须拆除原有方块。时钟与 RUN 端保持独立。

```powershell
minechip link core=build/cpu screen=build/panel --overlay --connect core.port:screen.data --link-span 8 --out build/ext1
minechip link core=build/cpu screen=build/inverse --overlay --connect core.port:screen.data --link-span 8 --reuse build/ext1 --out build/ext2
minechip link verify build/ext2
```

- `proofs/assembly.json` 给出基础版图、扩展板、真实端点和相对原板最小角的放置偏移。按 `proofs/delta.json` 的 `remove`、`install` 在原板坐标系内施工。导出的 Litematic 和 NBT 只包含扩展板，粘贴时保留原板并跳过空气。若需拆除拉杆，`layout.json` 的 `replaced` 列出原有方块。
- `proofs/fixture.json` 仅供验证。原有输出的任意取值作为独立输入，在接收插座处观察写入值。验证用开关和观察灯均不进入施工文件。实际跨宏走线和外围器件由 LVS 重新提取，RedProof 验证边界函数，GT 预检核对两侧探针。`conservative_sample_gt` 计入原核的签核稳定时间及外接路径预算，操作时应保持核心时钟可控。
- 首次装配重放原核证据。增量装配重算绑定文件的 SHA-256，核对固定核心及已验证的端口位置，复用原核证明，仅对新互联和外设求证。`link verify` 始终独立重放原核与新板两份证据。扩展板状态限定为 `BOUNDARY_PROVED`，不继承基础工程的实机状态。
- 4 位 CPU 两版扩展板与完整装配的外设体素逐块一致。核心的 12,522 块和外部的 1,513 块保留，移走 16 块并放入 12 块。加入外部复位后，实测离线生成的 1,767 个新增方块也与完整装配的位置和材料一致。

### 复用 VexRiscv 整核

使用完整、已验证的 `vex_snake` 编译目录。下面以便携版样例路径为例，两个外设沿用上面的构建。

```powershell
minechip link pack dist/MineChip/samples/snake --out build/snake.zip
minechip link cpu=dist/MineChip/samples/snake panel=build/polarity --overlay --connect 'cpu.led[0]:panel.req' --link-span 8 --top led_extension --out build/snake-io
minechip link cpu=build/snake-io/masters/cpu panel=build/mute --overlay --connect 'cpu.led[0]:panel.req' --link-span 8 --top led_extension --reuse build/snake-io --out build/snake-io2
minechip link verify build/snake-io2
```

本地复核保留 795,060 个核心方块、616 个状态位和 256 个输出，重放 872 位原始 RedProof。第一版增加 482 块，边界延迟 159 RT。第二版增加 455 块，153 RT。换版保留外设和线路中的 356 块，拆除 126 块、安装 99 块。两版均通过边界验证。大核不重建内部布线索引，使用原签核绑定的体素与物理图，逐一核对周边插座、方向和电气隔离。每个原始硬宏的归档文件上限为 512 MiB、体素上限为 200 万，ZIP 解包上限为 768 MiB。

## 可复核的边界

- [打包器](../src/rededa/export/logic_link.py)保存 `abstract.json`、`macro.lef`、`macro.lib`、`macro.blackbox.v`、`outline.svg` 和 `bom.csv`。时间弧来自各输入至输出实际通过的器件。Liberty 按标称 20 GT/s 表示，1 RT 等于 100,000,000 ns。重验会重新生成每个视图并按字节比较。
- [装配器](../src/rededa/pnr/logic_link.py)核对签核摘要、原始 RTL、引脚朝向、支撑和禁布区，重放两个主单元的 RedProof 证据。主单元内部不再布局布线或重新搜索证明。新顶层重新提取连接、检查时序，并用实例化原模块的 RTL 证明整片输出。查看 `report.json` 的 `incremental` 和 `layout.json` 的 `masters`。
- [提取与预检](../src/rededa/verify/logic_link.py)检查物理连接，按输入宽度选择定向转换轨迹，并在同一条 GT 时间线上复核输出和两个边界探针。每次只改一个拉杆，然后至少等待 `period_gt` 游戏刻。使用铁轨时，发送端须上电为低且每个输入到发送端的全部路径极性一致。混合极性、异步毛刺源或上电为高请用中继器。已签核的 XOR 可作铁轨接收端。
- 打开工程中的 `index.html` 可查看两端禁布区、三维关键路径、波形及施工图。实测后可在波形列表选择「跨宏连线」，对照发送端和接收端。两个主单元的实机状态不会自动延续到新顶层。

## Java 26.4 实测

```powershell
minechip release build/link69-pads --runs 2 --no-install
minechip release build/link69-rail --runs 2 --no-install
minechip verify build/link69-pads build/link69-rail --rtl --reprove
minechip compare build/link69-pads build/link69-rail --matched
```

以下完整顶层都通过两次 Java 26.4 重载与独立重验，活动统计取第二轮。GT 一列是每次测试的稳定等待时间。

| 验收工程 | 方块 | 延迟 RT | 等待 GT | 样本 | 预测变化 / 峰值 | 实测变化 / 峰值 | 邻居调用 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 多文件、头文件、W=12 | 493 | 42 | 112 | 2 × 79 | 4,322 / 20 | 4,426 / 20 | 101,812 |
| 三宏串联 | 357 | 117 | 262 | 2 × 65 | 3,068 / 2 | 3,132 / 2 | 35,592 |
| 双加法器，三条跨宏线 | 1,516 | 163 | 354 | 2 × 15 | 2,656 / 7 | 2,670 / 7 | 58,488 |
| CPU 与正相面板 | 14,051 | 216 | 460 | 2 × 27 | 25,680 / 109 | 26,170 / 112 | 477,408 |
| CPU 与反相面板 | 14,047 | 216 | 460 | 2 × 27 | 25,736 / 109 | 26,226 / 112 | 478,704 |

两份 69 格对照工程均为 `CLOSED`，尺寸 76 × 6 × 7 格，占 6 个区块，复用 48 个原有方块。相同顶层 RTL 和输入轨迹，每轮 25 个样本，含初态及全部 24 个单拉杆定向转换。静态延迟包含两端逻辑。下表实测取第二轮重载。

| 线路 | 方块 | 链路 RT | 整板 RT | 等待 GT | GT 预测变化 / 峰值 | 实测变化 / 峰值 | 邻居调用 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 中继器 | 152 | 34 | 44 | 116 | 450 / 2 | 474 / 2 | 4,236 |
| 铁轨链 | 173 | 7 | 17 | 64 | 1,082 / 20 | 1,114 / 20 | 22,396 |

铁轨方案缩短了 27 RT，代价是多 21 个方块和更多邻居调用。每轮 8 次实际连线翻转都核对了 6 个侦测器的 2 GT 脉宽、铜灯状态及读出，发送到接收为 14 GT。中继器路径为 68 GT。预测不统计外部拉杆本身的变化，铜灯预测按亮灭计次，实机会额外记录铜灯断电。
