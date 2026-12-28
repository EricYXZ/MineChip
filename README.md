# MineChip

**用 SystemVerilog 设计可在 Minecraft Java 26.4 中运行的红石芯片。**

[快速开始](#快速开始) · [设计台](docs/studio.md) · [红石工艺](docs/physical.md) · [存储宏](docs/memory-pdk.md) · [等价验证](docs/equivalence.md) · [工程结构](CONTRIBUTING.md)

![MineChip 设计台中的处理器版图与实测波形](docs/images/overview.png)

MineChip 从 RTL 推导组合逻辑、寄存器与存储阵列，生成带核心区、实体引脚和时钟分配网络的多层方块版图。经过形式证明后，工具可以启动隔离的本机客户端，在世界里放置方块、切换输入、读取输出，再重载存档复测。交付的电路靠原版器件运行，游玩时无需测试模组或命令方块。

## 快速开始

推荐使用 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/)。离线编译需要 Yosys 及支持 C++17 的 g++ 或 clang++。Windows 也可使用 Ubuntu WSL 中的 g++。如需独立的 RTL 对照仿真，请安装 Icarus Verilog。

```powershell
git clone https://github.com/EricYXZ/MineChip.git
cd MineChip
uv sync --locked
uv run minechip pdk
uv run minechip studio
```

Windows 可双击 `MineChip.cmd`。设计台只监听本机地址。选择 **新建设计 → bcd_counter**，按 `Ctrl + Enter` 完成离线编译。也可以在命令行生成同一类电路。

```powershell
uv run minechip examples/clocked/bcd_counter.sv --clock-source ring --effort fast --offline --out build/bcd
uv run minechip signoff build/bcd
```

打开 `build/bcd/index.html` 查看多层版图，在 `closure.json` 查看签核范围。再次运行时请换一个空的输出目录，或省略 `--out` 自动分配。使用 pip 的安装方法见[从源码生成世界](docs/reproduce.md)。

### 生成游戏世界

先准备本机 Java Edition 26.4、Fabric Loader 0.20.1、对应的 Fabric API、JDK 25 和 PowerShell 7。游戏目录与实例分开时，请按[环境配置](docs/runtime.md)指定路径。仅编译可信的本地 RTL。

```powershell
uv run minechip doctor
uv run minechip prepare
uv run minechip release build/bcd --no-install
uv run minechip verify build/bcd --rtl
```

`--no-install` 会生成可导入的世界 ZIP，保留现有存档。要从 RTL 一步完成编译、实测与安装，可直接运行 `uv run minechip examples/clocked/shift_lights.sv`。设计台中的 **生成并安装到 MC** 也走这条流程。

### 如何读懂签核结果

| 状态 | 已经检查的内容 |
| --- | --- |
| `LAYOUT_PROVED` | 从方块提取的物理连接、引脚及受支持逻辑模型的等价性。尚未在游戏中实测 |
| `CLOSED` | 通过要求的实机测试、磁盘回读与证据检查。具体向量、时钟边沿和存储覆盖以报告为准 |

形式验证使用受支持的二值 RTL 语义。单时钟时序证明比较输出与下一状态。红石更新顺序、暂态与实际存盘行为另由游戏测试覆盖。完整边界见 [RTL 支持范围](docs/rtl.md)、[形式证明](docs/equivalence.md)和[实机验证](docs/verification-lab.md)。

## 从哪个设计开始

| 设计 | 可以观察什么 |
| --- | --- |
| [全加器](examples/full_adder.sv) | 三个输入经过组合逻辑，同时驱动两盏输出灯 |
| [BCD 计数器](examples/clocked/bcd_counter.sv) | 片上振荡器、时钟分配和状态反馈 |
| [13 × 7 SRAM](examples/memory/sram/odd_sram.sv) | 非二次幂深度、无效地址与物理字线 |
| [数字回放](examples/macros/rtl/digit_history.sv) | [字形 ROM 与双读端口 SRAM](docs/digit-history.md) 在同一版图中协作 |
| [行为级处理器](examples/processor/behavioral_cpu.sv) | [自动推断存储与逐指令复核](docs/behavioral-check.md) |
| [SERV 板卡](examples/board/serv_board.sv) | [32 位位串行 RISC-V 核与片上固件](docs/board-rtl.md) |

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
- [第三方资源](THIRD_PARTY_NOTICES.md)列出字体、SERV 及相应许可。

MineChip 是独立社区项目，与 Mojang Studios 及 Microsoft 无隶属或背书关系。
