# MineChip

**面向 Minecraft Java 26.4 / 26.4.1 的红石 EDA。用 SystemVerilog 或 Verilog 描述电路，生成能在原版世界中搭建的方块版图。**

[快速开始](#快速开始) · [macOS 与 Codex MCP](docs/macos-mcp.md) · [桌面工作台](docs/studio.md) · [RTL 支持范围](docs/rtl.md) · [红石工艺](docs/physical.md) · [物理约束](docs/constraints.md) · [墙钟优化](docs/wallclock.md) · [流水线](docs/pipeline.md) · [存储宏](docs/memory-pdk.md) · [等价验证](docs/equivalence.md) · [逐刻预检](docs/gt-preview.md) · [Hex 信号强度](docs/hex.md) · [独立时钟](docs/events.md) · [硬宏互联](docs/logic-links.md) · [本轮优化与验证](docs/optimization-results.md) · [时序优化实测](docs/feedback-optimization.md) · [投影与 NBT](docs/implementation.md)

![MineChip 空工程工作台，左侧添加 RTL 源文件，右侧选择顶层、优化目标和时钟源](docs/images/eda-workbench.png)

MineChip 从 RTL 推导组合逻辑、寄存器和存储阵列，在三维网格中放置红石单元并连接引脚。中继器分配时钟，侦测器列或墙柱把信号送回不同高度的逻辑层，拉杆和红石灯充当输入与输出。布局以方块和区块计量，时序以红石刻（RT）和游戏刻（GT）计量，1 RT 等于 2 GT。

**默认编译与签核使用 MineChip HDL 和 RedProof。** 项目自主实现所支持 RTL 子集的解析、综合、存储推断、映射、布局布线、时序、参考求值和等价证明。原生模式遇到未支持的语义会停止。Slang、Yosys、ABC 和 Z3 供显式对照与历史复核使用。[算法来源及验证边界](docs/redstone-algorithms.md)列出了仍需扩展的能力。

## 快速开始

### macOS 与 Codex

按[安装说明](docs/macos-mcp.md)配置好 Python 3.11+ 和 `minechip[mcp]` 后，运行 `minechip minecraft setup --codex`。新开 Codex 会话，输入「用 minecraft_start 打开游戏，读取玩家位置，在附近空地放一盏通电的红石灯」。支持 Java 26.4.1，默认新建独立的单人创造世界。也可以直接放置已编译的组合电路，拨动拉杆并读取输出灯。

### Windows 工作台

完整解压 [Windows x64 便携包](desktop/README.md)，双击 `MineChip.exe`。程序在本机 WPF 窗口中打开**空工程**。工作台采用 Java 版背包式灰石浮雕按键、像素图标和深色编辑区。离线编译、仿真和导出无需启动 Minecraft。

1. **选择源码和顶层。** 拖入一个或多个 `.sv`、`.v` 文件，在右侧确认顶层模块。也可点「新建 RTL」写一个模块，或从底部打开「BCD 计数器」的副本。
2. **综合与布线。** 在「RTL」页调整编译顺序、红石映射、时钟和方块预算。计数器可选「板载红石环振」和「快速」，按 `Ctrl+Enter` 生成版图。每次编译都保留独立记录，按 `Ctrl+B` 打开「构建历史与对比」。
3. **检查实物。** 在「版图」切换材质与功能配色，沿 Y 轴剖切。在「引脚」双击信号定位到方块，在「材料」查看用量、跨区块范围并导出 CSV。
4. **验证电路。** 在「仿真」拨动输入拉杆或推进板钟，在「波形」检查已记录的采样，再到「签核」核对物理规则、连接、延迟与逻辑等价性。
5. **导出施工文件。** 在「导出版图」保存 Litematica 投影、Java 结构 NBT 和需要时生成的分片包。需要独立世界时，再做实机验收。

**设计还没写完也能保存。** 添加 RTL 后，点「保存工程」或按 `Ctrl+Alt+S`，把当前源码、编译顺序、顶层和设置写入一个 `.minechip` 文件。下次直接拖入工作台即可继续编辑。在保存对话框选择「便携工程」还可内嵌头文件、ROM 初值和 CSV 激励，详见[工程快照与依赖](docs/studio.md#保存工程与外部依赖)。

![由 RTL 编译得到的三维红石版图，按方块材质显示引脚、布线和多层逻辑](docs/images/eda-layout.png)

可以直接将[双文件计数器工程](examples/clocked/counter_panel.minechip)拖到工作台，按 `Ctrl+Enter` 生成带四盏输出灯的 [BCD 计数器](examples/clocked/bcd_counter.sv)。在「仿真」保持 `reset=0`，先推进 4 拍再推进 1 拍，`q[3:0]` 应为 `0101`。拉高 `reset` 后再给 1 拍，四盏灯应全部熄灭。试验台可查看稳定电平、预演逐刻更新与高亮通电器件。存盘重载和实际游戏行为另由实机验收覆盖。[多文件示例与桌面操作](docs/studio.md)

## 从源码运行

推荐使用 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)。默认离线流程需要支持 C++17 的 g++ 或 clang++。Windows 也可使用 Ubuntu WSL 中的 g++。如需独立的 RTL 对照仿真，请安装 Icarus Verilog。

```powershell
git clone https://github.com/EricYXZ/MineChip.git
cd MineChip
uv sync --locked --no-dev
uv run --no-dev minechip pdk
```

Windows 上首次运行可双击 [MineChip.cmd](MineChip.cmd)。缺少现成窗口时，启动器会调用 .NET 8 SDK 构建。之后可用 `uv run --no-dev minechip desktop` 打开工作台，详见 [Windows 构建说明](desktop/BUILD.md)。也可直接在命令行编译。

```powershell
uv run minechip examples/clocked/bcd_counter.sv --clock-source ring --effort fast --out build/bcd
uv run minechip export build/bcd --verify
uv run minechip signoff build/bcd
```

**默认先导出 Litematica 投影，接着导出原版结构 NBT，世界存档按需生成。** 产物在 `build/bcd/exports/`，附有 `construction.txt` 加载指引与备料表。任一轴超过 48 格时还会生成分片、坐标表及一键拼装数据包。用 `minechip export --list-targets` 查看版本能力，`--at X Y Z`、`--rotate 90` 和 `--replace` 可调整放置坐标、朝向与色块。离线生成无需启动游戏。详见[坐标、上电与格式验证](docs/implementation.md)。

在桌面端打开 `build/bcd` 检查多层版图，在「签核」或 `closure.json` 查看验证范围。再次运行时请换一个空的输出目录，或省略 `--out` 自动分配。使用 pip 的安装方法见[从源码生成世界](docs/reproduce.md)。

从[五个常用外设模板](docs/peripherals.md)开始搭建。可在[标准单元图鉴](docs/cells.md)查看原生全加器与选择器，也可以[导入自定义物理单元](docs/community-pdk.md)或[复用上一次构建的存储宏](docs/macro-export.md)。

### 独立时钟、信号强度与硬宏

工作台的「模板库」可直接试用多时钟和模拟电路。打开 `event_bank` 编译后，在「仿真」中分别触发两路时钟，或同时推钟。在「模拟锁存器」写入 12 后关闭使能，再改变输入，比较器会保持读数。「GT 波形」显示最近一次操作中边沿、侧锁和输出的变化时刻。

```powershell
uv run minechip events examples/clocked/event_bank.sv --out build/domains
uv run minechip simulate build/domains --inputs '[{"rst_n":1},{"d":3,"en":1},{"clk_a":1},{"clk_b":1}]' --gt
uv run minechip hex examples/hex/hex_display.json --out build/levels
uv run minechip signoff build/levels --reprove
```

[硬宏互联](docs/logic-links.md)可以打包为 ZIP 并连接其他外设。普通单时钟设计可用[时钟主干](docs/input-lines.md)在 7 到 256 格距离内选择中继器或动力铁轨。速度和活动量都可用 `minechip compare` 对照。

### 按墙钟吞吐选择布线

```powershell
uv run minechip examples/clocked/bcd_counter.sv --clock-source ring --cycle capture --clock-span 69 --return-path wall --effort fast --objective wallclock --out build/clock-plan
uv run minechip examples/macros/rtl/dual_port_ram.sv --pipeline-stages 2 --out build/ram-read
uv run minechip hex examples/hex/hex_wrap.sv --out build/strength
```

[墙钟目标](docs/wallclock.md)在真实候选上预测每拍工作量和常加载区块代价，未指定时钟主干材料时比较中继器与铁轨。可用 `--max-peak-per-gt` 限制一次游戏刻内的方块变化。报告分别列出标称速度、离线估算和本机冲刺实测。桌面工作台和离线对比页保留像素风格。

### 生成独立世界

先准备本机 Java Edition 26.4、Fabric Loader 0.20.1、对应的 Fabric API、JDK 25 和 PowerShell 7。游戏目录与实例分开时，请按[环境配置](docs/runtime.md)指定路径。仅编译可信的本地 RTL。

```powershell
uv run minechip doctor
uv run minechip prepare
uv run minechip release build/bcd --no-install
uv run minechip verify build/bcd --rtl
```

`--no-install` 会生成可导入的世界 ZIP，保留现有存档。可用 `uv run minechip install build/bcd` 对已验收工程重新核对 RTL、证明及世界后安装新存档。从 RTL 一步生成可导入的地图时用 `uv run minechip examples/clocked/shift_lights.sv --world`。要直接新增单人世界可改用 `--install`。桌面端「导出版图 → 实机验收并生成世界」只生成独立的世界 ZIP。

### 如何读懂签核结果

| 状态 | 已经检查的内容 |
| --- | --- |
| `LAYOUT_PROVED` | 从方块提取的物理连接、引脚及受支持逻辑模型的等价性。尚未在游戏中实测 |
| `CLOSED` | 通过要求的实机测试、磁盘回读与证据检查。具体向量、时钟边沿和存储覆盖以报告为准 |

形式验证使用受支持的二值 RTL 语义。单时钟时序证明比较输出与下一状态，独立时钟证明检查各域的单步事件，Hex 按四位强度证明。红石更新顺序、暂态与实际存盘行为另由游戏测试覆盖。完整边界见 [RTL 支持范围](docs/rtl.md)、[形式证明](docs/equivalence.md)和[实机验证](docs/verification-lab.md)。

## 从哪个设计开始

| 设计 | 可以观察什么 |
| --- | --- |
| [全加器](examples/full_adder.sv) | 三个输入经过组合逻辑，同时驱动两盏输出灯 |
| [BCD 计数器](examples/clocked/bcd_counter.sv) | 片上振荡器、时钟分配和状态反馈 |
| [13 × 7 SRAM](examples/memory/sram/odd_sram.sv) | 非二次幂深度、无效地址与物理字线 |
| [数字回放](examples/macros/rtl/digit_history.sv) | [字形 ROM 与双读端口 SRAM](docs/digit-history.md) 在同一版图中协作 |
| [行为级处理器](examples/processor/behavioral_cpu.sv) | [自动推断存储与逐指令复核](docs/behavioral-check.md) |
| [ROM 对照实验](docs/vex-well.md#堆肥桶是否更紧凑) | 以同一套指令比较火把与堆肥桶存储的占地、时延和更新量 |
| [SERV 板卡](examples/board/serv_board.sv) | [32 位位串行 RISC-V 核与片上固件](docs/board-rtl.md) |
| [PicoRV32 默认入口](examples/picorv32/pico_board.sv) | [Weave 3 冷编译、Java 26.4 实测与三视图](docs/weave3-physical-results.md) · [三维布线与存储层](docs/weave3-mesh.md) · [原语筛选](docs/weave3-microbench.md) |
| [PicoRV32 裸 die](examples/picorv32/pico_board_clustered.minechip) | [立体布线与同机位实板对照](docs/stacked-results.md) · [原始基线](docs/next-eda-results.md) · [墙钟与峰值裁决](docs/wallclock.md) |
| [PicoRV32 紧凑版](examples/picorv32/pico_board_compact.minechip) · [原版](examples/picorv32/pico_board.minechip) | [32 位处理器、RAM 与启动 ROM](examples/picorv32/README.md) · [分层布线与 240 拍 ABBA 对照](docs/compact-picorv32.md) |
| [VexRiscv 系统级演示板](examples/snake/board.sv) | 模板库末尾的 [CPU 贪吃蛇参考工程](examples/snake/README.md)，可追踪取指总线、64 × 32 位火把 ROM 和 256 盏红石灯的连线 |

![MineChip 实体引脚与操作区](docs/images/cabinet.png)

## 自定义红石工艺与宏

`uv run minechip pdk` 从[工艺规则](src/minechip/pdk/weave26.json)和[母版清单](src/minechip/pdk/library.json)生成 27 个标准单元视图与 15 个参考存储宏。以下命令生成另一个规格的双读单写 SRAM。

```powershell
uv run minechip macro sram_2r1w --name rf13 --depth 13 --width 7 --out build/rf13
uv run minechip pdk --check
```

进一步阅读[标准单元](docs/cells.md)、[存储推断](docs/arrayinfer.md)、[宏接入](docs/macro-rtl.md)、[布线优化](docs/native-refine.md)与[引脚验证](docs/verify.md)。

## 工程与数据

仓库提供编译器、设计台、工艺定义、RTL 例程、文档及回归测试所需的输入。游戏客户端、个人配置、存档、构建目录和完整实测包均保留在本机。截图展示的是已经生成的工程，新克隆的工程库初始为空。

- [开发与测试](CONTRIBUTING.md)说明源码目录、环境、打包和发布检查。
- [本机构建物](docs/artifacts.md)列出生成文件的位置与检查方法。
- [第三方资源](THIRD_PARTY_NOTICES.md)列出字体、SERV、PicoRV32、VexRiscv 和 LiteX 等资源及相应许可。

MineChip 是独立社区项目，与 Mojang Studios 及 Microsoft 无隶属或背书关系。
