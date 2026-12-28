# 余烬井 · SERV 红石灯阵

本页记录 4×6 小板。当前主例程请看 [8×16 大屏与游戏内编程](README8.md)。

把两枚小拼块编进 CPU 的指令。第一枚先落到底部，第二枚再落到它旁边。两块在同一格相遇时保留亮灯。底行四格填满，处理器发出消行命令，上一行落下。底行有空格则维持画面。接着 CPU 跳回第一条指令，开始下一轮。

显示屏有 4 列、6 行。面向灯阵，左上角是 `led[0]`，右下角是 `led[23]`。下图每列是一个不同的写屏时刻。

~~~text
首次写屏   第一枚落地   第二枚下落   拼合     消行
#...       ....         ....         ....     ....
##..       ....         ....         ....     ....
....       ....         ..#.         ....     ....
....       ....         ..##         ....     ....
....       #...         #...         #.#.     ....
....       ##..         ##..         ####     #.#.
~~~

## 在游戏中写入两条指令

新建的世界使用出厂图案，全部开关关闭。直接打开 `RUN` 可自动执行。需要静置时关闭 `RUN`，并保持手动 `clk` 关闭。红石时钟一拍可能需要几十秒甚至更久。板钟和手动拨杆等待时间分别见该工程 `closure.json` 的 `timing.oscillator_gt` 和 `timing.sample_gt`。按 20 GT/s 换算的秒数只有在实际游戏速度达到该值时才成立。

**编程时先停钟。** 关 `RUN` 和手动 `clk`，等电路完全稳定。打开 `reset` 和 `prog`，再按表依次写四行。每次改动数据时手动 `clk` 保持关闭。拨好一行后等足一次手动采样间隔，再打开 `clk`，等稳定后关回，再等稳定。一次上升沿只写一行。数字 1 表示打开，0 表示关闭。

| 要写的行 | slot[0] | slot[1] | 出厂 nibble[0]→[3] | 镜像挑战 nibble[0]→[3] |
| --- | ---: | ---: | --- | --- |
| A 上行 | 0 | 0 | 1 0 0 0 | 0 0 0 1 |
| A 下行 | 1 | 0 | 1 1 0 0 | 0 0 1 1 |
| B 上行 | 0 | 1 | 0 0 1 0 | 0 1 0 0 |
| B 下行 | 1 | 1 | 0 0 1 1 | 1 1 0 0 |

关掉 `prog`，把 `slot` 和 `nibble` 全关，保留 `reset`。按照相同的等待规则再给一次完整手动时钟脉冲。随后关 `reset`，等稳定，开 `RUN`。普通复位会清屏并将程序计数器复位，已经写入的图案会保留。要还原出厂图案，重新写入表中对应的四行。

每枚拼块占 8 位。上行是低四位，下行是高四位，每行左起权重为 1、2、4、8。例如 `0x31` 的上行点亮第 1 格，下行点亮前 2 格。可以尝试以下玩法。

- 出厂程序 `A=0x31`、`B=0xC4`，消行后底部留下第 1、3 格。
- 镜像挑战 `A=0xC8`、`B=0x32`，消行后底部留下第 2、4 格。
- 缺口测试 `A=0x11`、`B=0x22`，底行只亮前两格，消行命令保持画面。

## 离线回放与编程助手

[回放生成器](replay.py)把两组逐拍轨迹、灯阵、指令和拨杆表打包成一个本地 HTML 文件。打开后无需联网，也不会启动游戏。选择“自定义拼块”可以直接点亮格子，下载对应的写入单。网页只生成操作步骤，不会改动存档。

~~~powershell
uv run python examples/falling/replay.py --compact --out build/ember/results/ember.html
~~~

上述命令生成 Icarus 版。已有通过发布验收的世界时，改用下方命令，将最后一次手动重载与自动板钟记录对齐到同一个回放界面。把 `build/ember/board` 换成对应的签核工程目录。

~~~powershell
uv run python examples/falling/replay.py --project build/ember/board --game --out build/ember/results/ember.html
~~~

图案来源随当前拍更新。“游戏实测”表示灯值和状态来自游戏内探针。“RTL 仿真”表示该拍只显示 Icarus 的记录。取指和串行写回由 RTL 探针获取，游戏没有直接采集这些总线。“本地预测”依据固定指令和节拍计算用户新图案的变化，不显示伪造的 Q 或串行写回。播放速度只影响网页展示。

若已用 `minechip photo` 的 `--clocked` 模式拍摄，加入 `--frames` 将原始 PNG 一同嵌入 HTML。可复制这一个文件到另一台机器离线打开。

~~~powershell
uv run python examples/falling/replay.py --project build/ember/board --game --frames build/ember/results/frames --out build/ember/results/album.html
~~~

相册目录需有 `photo-capture.json`、`photo-views.json` 和清单内的全部原图。导出前核对世界归档与每张图的 SHA-256、文件名、尺寸、字节数、拍照顺序、板钟周期、采样时间和 24 位灯值。相机和游戏验收分别运行在独立副本，前者连续运行，后者中途停钟再恢复。两组时间按上升沿和采样延迟对齐。只有出厂程序有实拍视图。灯值没有变化的中间拍沿用最近一张同图案照片并显示原始拍号。点照片可放大并保存原图，切回“网格”可查看单灯位号和坐标。

第一次看演示只需开 RUN。查看“操作说明”了解首帧的实际等待估算。“拨杆编程 → 游戏内写入步骤”按设置输入、打开手动时钟、关闭手动时钟逐步引导，每步都需要等待足够的游戏刻。网页不会自动拨动开关或监测游戏是否暂停。

## CPU 实际运行了什么

处理器使用[上游 SERV RTL](../serv/rtl/serv_top.v)，[固定源清单](../frontend/evidence/serv-source.json)绑定 17 个原始文件，许可见 [ISC](../serv/LICENSE)。默认每拍串行处理 4 位，指令和寄存器宽度均为 32 位。板卡提供硬连零的 x0、一个完整的可读写 x1、指令存储和显示外设。没有通用 RAM 或完整的通用寄存器堆。编程范围为 PC 0 与 PC 40 两条 ADDI 的 8 位立即数，其他指令固定，不能直接装载任意 RISC-V 二进制。

一轮固件共有 22 条指令。ADDI 载入图案，SLLI 将 x1 左移 4 位，SW 从真实数据总线提交新的 24 位画面。最后的 JAL 使程序计数器跳回零。屏幕使用静态寄存器保持，只有有效的 SW 和复位改变灯阵。没有逐帧图片存储，也没有额外的扫描时钟。

| MMIO 地址 | 软件操作 | 显示外设行为 |
| --- | --- | --- |
| 0x100 | sw x1,256(x0) | 用低 24 位刷新全屏 |
| 0x108 | sw x1,264(x0) | 写屏并记住底部两行 |
| 0x104 | sw x1,260(x0) | 将第二枚拼块和已记住的两行按位或 |
| 0x10C | sw x0,268(x0) | 仅当底行全亮时消行 |

从全零状态启动，W=4 时首轮写屏在第 22、59、96、133、170、199、236、273、310、347、366 拍。第 413 拍重新显示第一枚。第 1 拍包含上电复位。编程对照轨迹在处理器运行之前先写四次，再执行一次普通复位，因此首次写屏在总计第 26 拍。JSON 里的 `edge` 从 0 计数。

## 重放、验证和比较

在仓库根目录执行。需要项目依赖、Icarus Verilog 和 vvp。各条命令均不启动 Minecraft。

~~~powershell
uv run python examples/falling/generate.py --out build/ember/boot
uv run python examples/falling/generate.py --patch 0xC8 0x32 --out build/ember/programmed
uv run python examples/falling/compare.py --out build/ember/comparison.json
uv run python -m pytest -q tests/test_falling_cpu.py tests/test_falling_cpu_audit.py tests/test_falling_replay.py
~~~

若要生成物理版图，使用[板级编译脚本](build.py)，准备好 C++17 编译器并给每个工程使用不同的空目录。该步骤涉及大规模布局布线和物理提取，建议逐项执行。

~~~powershell
uv run python -m examples.falling.build --out build/ember/board
uv run python examples/falling/audit.py build/ember/board
uv run python examples/falling/replay.py --project build/ember/board --out build/ember/results/board.html
~~~

区分两种比较。编译脚本的 `--baseline` 保留轻量板 RTL，对比普通列回送与优化后的物理实现。`--original` 选择原始板级 RTL，用来比较下表的逻辑实现。两类结果应分别标注工艺映射、排程及采用的后端选项。

[生成器](generate.py)产生汇编、机器码、输入、逐拍状态、取指和 MMIO 记录。它用 Icarus 实际执行 RTL，逐拍对照独立指令模型与综合前端，支持 `--width 1` 和 `--compact`。[基线板](serv_falling.sv)和[轻量板](serv_falling_compact.sv)均使用真实寄存器端口与相同 MMIO 地址译码。轻量板按指令奇偶槽共享 ROM 解码，缩窄串行计数器，并把灯阵的保持、刷新、消行合并为互斥选择。比较报告里的门数、层宽和扇出是布线前指标，实际周期与游戏负载要从物理结果和实测获取。

[比较器](compare.py)在已展开的两张布尔图上自主合并相同子图。不同的输出和下一状态逐一建立局部真值表，将共享边界看作任意独立输入。无法直接证明时展开边界以恢复信号之间的依赖，达到搜索上限就报未证明。W=4 的轻量版省去计数器最高两位，检查器还证明这两位从零开始始终为零。这个补充检查保留物理签核与实机验收。

下表在同一 W=4、并行 case、cut4d 映射、balanced 排程下计算。两版均为 22 层。比较器逐项检查 286 个端点，其中 204 个结构相同，另 82 个使用局部真值表，最大边界 12 位。

| 布线前指标 | 基线板 | 轻量板 |
| --- | ---: | ---: |
| 状态位 | 262 | 260 |
| 布尔逻辑节点 | 1,828 | 1,693 |
| 映射门数 | 2,158 | 1,993 |
| 单层峰值槽位 | 542 | 516 |
| 投影扇出峰值 | 41 | 35 |

已有完整编译目录时，可运行 `uv run python examples/falling/audit.py <工程目录>`。它重新执行两组 Icarus 试验，核对寄存器顺序、可见灯阵坐标、自动运行和改写程序后的手动试验。加 `--game` 会强制要求 CLOSED 以及与实测 CSV 一致的采样。默认要求自动执行到第二轮首帧，手动执行到改写后的首次写屏。短轨迹只能用 `--partial` 做前缀核对。仍需 `minechip verify <工程目录> --rtl` 对整个发布归档复核。
