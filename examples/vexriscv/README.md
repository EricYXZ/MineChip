# VexRiscv 双井板 · 8 × 16

这块板用 [VexRiscv](https://github.com/SpinalHDL/VexRiscv) 的五级流水线核执行与 [SERV 双井板](../falling/README8.md) 相同的 35 条指令。两边使用相同的 8 个数据拨杆、独立时钟和 128 个灯输出。VexRiscv 保留 32 × 32 位双读单写寄存器堆，取指和数据访问分别走两条 Wishbone 总线。

出厂程序从上电到下一轮首帧需要 **94 个上升沿**。第 12 拍首次点亮左井，第 40 拍左井落地，第 54 拍点亮右井，第 82 拍底行填满，第 84 拍消行。每次移动都来自 CPU 的字写入。页面中的拍数描述 RTL 执行，实际游戏耗时取决于具体版图和时钟。这个目录的记录没有测量 Java 负载，也没有证明整个 CPU 对任意程序都等价。

## 快速复现

在仓库根目录使用项目支持的 Python 版本。默认路径只用标准库和仓库内的自研 HDL 代码。无需安装外部模拟器，也不会启动游戏。

~~~powershell
python -I -S examples/vexriscv/prepare.py
python -I -S examples/vexriscv/generate.py --out build/vex/boot
python -I -S examples/vexriscv/generate.py --patch 0xFC 0xF3 --out build/vex/programmed
python -I -S examples/vexriscv/generate.py --patch 0xE1 0xF8 --steer 1 --out build/vex/gap
python -I -S examples/vexriscv/compare.py --out build/vex/comparison.json
~~~

`--stores 1` 在第一笔实际屏幕写入后停止。默认 `--stores 32` 包括下一轮第一帧。拨杆表及上行镜像规则见 [双井编程指南](../falling/README8.md#用拨杆编程)。VexRiscv 的时序单独计算，四个写入沿加一个复位沿后，还需 11 个自动上升沿才出现首帧，共 16 拍。改写回放到下一轮首帧共 98 拍。SERV 的试玩入口和时钟参数只适用于其对应世界。

### 离线回放与编程助手

[回放生成器](replay.py)输出单个 HTML，浏览器打开后不需要服务器或网络。下列第一条命令直接执行两套原生 RTL 流程，生成出厂与改写程序的回放。第二条用于已有的正式版图，额外核对保留状态、面板坐标、手动输入和自动采样计划。

~~~powershell
python -I -S examples/vexriscv/replay.py --out build/vex/preview.html
python -I -S examples/vexriscv/replay.py --project build/ember/vex8 --out build/vex/layout.html
~~~

打开网页后点播放可从上电开始。按方向键逐拍走，按 Shift 和方向键跳到相邻写屏，点小灯阵直接跳到该帧。网格始终显示 128 盏灯。点灯格能查看编号，已绑定版图时还能查看方块坐标。

选择 **改写程序 → 拼块编程** 可复制 `/well play FC F3`。这条命令只在启用了 MineChip 控制台的 VexRiscv 试玩副本里有效。网页不会自动发命令。可以先用 `/well rate 600` 降低快进上限，观察结束后用 `/well pause` 停钟。普通存档请下载拨杆表，按本板手动采样间隔操作。

编辑任一拼块会切入本地预测。预测沿用实际改写程序的写屏节拍，不显示虚构的取指、提交、RF 或 Q。临时镜像按钮只翻转上行。复制的一键命令直接写入镜像后的图案。若想保留已有指令，停钟后单独使用 `/well mirror left`、`right`、`both` 或 `off`，再执行 `/well run`。效果在相应的下一次 ADDI 取指时生效。

### 绑定游戏证据

已有 `CLOSED` 工程可增加 `--game`。下方示例假设 `build/vex/player` 包含试玩副本的 `play-status.json` 和 `player-lamps.csv`，`build/vex/frames` 包含相机记录与原始 PNG。没有附加证据时分别省略 `--console`、`--frames` 及其路径。可选的 `--audit-out` 需要新文件名。

~~~powershell
python -I -S examples/vexriscv/replay.py --project build/ember/vex8 --game --console build/vex/player --frames build/vex/frames --out build/vex/game.html --audit-out build/vex/audit.json
~~~

| 页面标记 | 实际核对范围 |
| --- | --- |
| 原生 RTL | 默认两段分别 94、98 拍。CPU 内部总线事件始终来自原生 RTL |
| 实测灯与 Q | 自动验收全部 94 拍。改写程序前 16 拍逐一核对所有加载记录，每次含 48 个稳定采样 |
| 实测灯值 | 试玩副本在五个手动脉冲后采集 93 拍灯值，与手动验收重叠 11 拍。额外 82 拍的 Q 翻转仍来自 RTL |
| 游戏实拍 | 只对应出厂程序。核对归档摘要、每张原图哈希、时钟延迟、变灯编号和完整灯字。两次运行的游戏刻起点可以不同 |

网页在“硬件与验收”中区分完整 CPU 状态和投影后保留的 Q。映射按名字逐拍核对，额外用投影后的 RTL 复算每个 D 和输出。证据模式只读取项目自己的 `phase/state-map.json`。有相位证明的项目还会检查已签核的证明摘要、轨迹文件和源文件绑定。可通过 `from examples.vexriscv.replay import audit` 调用 `audit(project, game=True, console=folder)` 获取相同结果。需要完整的逻辑证明重放时另行执行工程的 `minechip verify --rtl`。

### 观察什么

| 文件 | 用法 |
| --- | --- |
| `simulation.log` | 逐条查看实际的取指、写回级提交、寄存器写入、总线写入与灯值。记录中的边沿编号从 0 开始 |
| `edges.json`、`edges.csv` | 查看按输入位号排列的拨杆、上升沿前后 2,053 个 Q 和 128 盏灯。向量字符串左端是第 0 位 |
| `summary.json` | 查看观测到的完整 32 位 PC、指令和 MMIO 数据，按名字排列的状态表、日志哈希及上游对照范围 |
| `program.S`、`program.hex`、`switches.hex` | 复核当前指令、编码和低位优先的实际开关序列 |

出厂记录中有 43 次真实取指，36 条指令到达写回级并提交，5 次寄存器写入中有 1 次是上电清零 x0。跳转指令位于 PC 136。流水线会继续读取 PC 140、144、148，随后跳转清掉这三次预取。这些地址只出现在 `FETCH` 中。`RETIRE` 来自 `writeBack_arbitration_isFiring`，`RF` 直接来自寄存器堆实际写使能、地址及数据。屏幕写入的时刻可能早于同一条 SW 到达写回级。

## 自研执行与独立对照

[观察器](observe.py)在临时副本中增加只读输出，恢复物理综合会剪掉的总线高位和写回级信号。自研 [RTL 参考解释器](../../src/rededa/frontend/reference_rtl_native.py)只接收拨杆序列，在每个上升沿之前读取有效事务，再同时提交所有 D。保留额外 88 位观测状态后，参考模型包含 2,141 个 Q。自研 [综合前端](../../src/rededa/frontend/native_hdl.py)另行展开未加探针的板级 RTL，按名称对照原有 2,053 个 Q 和每个灯输出。观察器不读取固件参考结果。

运行结束后，[检查程序](generate.py)才使用两种板共享的指令编码及双井模型核对提交顺序、寄存器值、字节使能、总线地址、完整写数据和图案。屏幕地址依次为 `0x100` 装入左井、`0x104` 左井下落、`0x108` 装入右井、`0x10C` 右井下落、`0x110` 尝试共同消行。Wishbone 的字地址由板级逻辑恢复为字节地址。只接受四个字节同时有效的写入。

[上游四态记录](evidence/icarus.txt)来自未经修改的 `VexRiscv_Min.v`、同一份[板级适配器](vex_well8.sv)和[外部测试台](bench_original.sv)。测试台在上电时将存储元件初始化为零，随后只施加拨杆与时钟。有效控制或事务含未知值时立即失败。归档保留全部事件行，仅去除模拟器最后一行带本机路径的退出信息。

| 程序 | 上行镜像 | 拍数 | 屏幕结果 |
| --- | --- | ---: | --- |
| 出厂 F3 / FC | 无 | 94 | 消行后底行为 C3 |
| 改写 FC / F3 | 无 | 98 | 消行后底行为 3C |
| 改写 E1 / F8 | 左井 | 98 | 底行 FE，保留缺口 |
| 改写 FF / FF | 双井 | 98 | 消行后底行仍全亮 |
| 改写 00 / 00 | 无 | 98 | 屏幕全灭，仍有 32 次写入 |

五组共 486 拍。每组的 43 次取指、36 次提交、所有寄存器写入、32 次 MMIO 写入和每拍输入与灯值均逐行核对。其他图案仅做本地 RTL 与指令检查，`upstream_recording` 为 `null`。两个原生模型之间的 Q 对照和四态记录中对外可观测行为的对照各有独立范围。

安装 Icarus 和 vvp 的环境可以选择 `--icarus` 现场编译原始四态源码并重新核对上游记录。当前实测使用 Ubuntu 下的 Icarus。部分 Windows 12.0 开发版会在读入上游文件时触发 `StringHeap.cc` 断言，遇到这种情况可在已有 Linux 环境执行下列第一条命令。默认路径不需要这项外部工具。

~~~sh
python3 -I -S examples/vexriscv/compare.py --icarus
uv run python -m pytest -q tests/test_vex_board.py
~~~

## 源码、许可与两态适配

原始 [LiteX 生成文件](https://github.com/litex-hub/pythondata-cpu-vexriscv/blob/642ecfed1c84460555d6d803d660cc60cfc1ecb6/pythondata_cpu_vexriscv/verilog/VexRiscv_Min.v) 按字节保存在 [upstream](upstream/VexRiscv_Min.v)。包版本固定在 `642ecfed1c84460555d6d803d660cc60cfc1ecb6`，Git blob 为 `bd1a6593708c73841eb95d763fd38b5f68b1ca7c`。文件头保留 SpinalHDL 1.9.4 与原始生成标记。[生成选项](https://github.com/litex-hub/pythondata-cpu-vexriscv/blob/642ecfed1c84460555d6d803d660cc60cfc1ecb6/pythondata_cpu_vexriscv/verilog/Makefile#L28-L29)关闭了指令和数据缓存、乘除法、旁路及预测。[生成器](https://github.com/litex-hub/pythondata-cpu-vexriscv/blob/642ecfed1c84460555d6d803d660cc60cfc1ecb6/pythondata_cpu_vexriscv/verilog/src/main/scala/vexriscv/GenCoreDefault.scala#L31)默认关闭压缩指令。

VexRiscv 的版权归 Spinal HDL 贡献者所有，保留 [VexRiscv MIT 许可](upstream/LICENSE.VexRiscv) 和 [LiteX 数据包 MIT 许可](upstream/LICENSE.LiteX)。对应的上游文件为 [VexRiscv LICENSE](https://github.com/SpinalHDL/VexRiscv/blob/5f0c7a7faf6b65c907a93be6e3723e297d37ee71/LICENSE) 与 [pythondata-cpu-vexriscv LICENSE](https://github.com/litex-hub/pythondata-cpu-vexriscv/blob/642ecfed1c84460555d6d803d660cc60cfc1ecb6/LICENSE)。开源 CPU 是待测设计，板级外设、原生求值及核对逻辑属于 MineChip 工程。

[准备程序](prepare.py)先校验原件、两个许可证和适配器，再验证[两态版本](VexRiscv_redstone.v)能逐字节复现。只改动以下八行。

| 原件行号 | 明确的硬件选择 |
| --- | --- |
| 541 | 无压缩指令配置中未驱动的 `isRvc` 标志固定为零 |
| 977 | 去掉 FPGA RAM 提示，保留 32 × 32 位寄存器堆及读写逻辑 |
| 2080、2306、2896、2907、2990、3240 | 将 CSR 跳转、异常、陷阱向量和只读取指端的写数据这六个显式 X 默认值选择为零 |

这些两态选择不会被当作上游原始语义。五组对照覆盖当前程序可观察行为。若扩展异常处理、特权指令、总线错误或改变配置，需要重新验证相关行为。

~~~powershell
python -I -S examples/vexriscv/prepare.py --out build/vex/reproduced.v
~~~

综合时使用 `from examples.vexriscv.prepare import sources, TOP, DEFINES`。有序输入是 `VexRiscv_redstone.v`、`vex_well8.sv`，顶层 `vex_well8`，定义 `SYNTHESIS`，无需参数覆盖。上游四态原件只用于核对。示例的原生检查采用 `adder="kogge-stone"` 和 `case_style="parallel"`。
