# MineChip 红石 EDA · Windows x64

完整解压 `MineChip-win-x64.zip`，双击 `MineChip.exe`。保留随附的 DLL、`runtime` 目录和包中已有的 `samples` 目录。应用使用原生 WPF 窗口，工作台采用 Minecraft Java 版背包风格的灰石浮雕按键、像素图标和深色工作区。

## 从空工程生成电路

1. 普通启动进入空工程。拖入一组 `.sv` 或 `.v` 文件，选择顶层模块。也可点「新建 RTL」，或打开底部「全加器」「BCD 计数器」等模板的副本。
2. 在「RTL」调整源文件顺序、逻辑映射、布局布线、板载红石环振和物理预算。按 `Ctrl+Enter` 综合与布线，`Ctrl+J` 查看构建输出。
3. 在三维「版图」按材质或功能检查方块、剖切逻辑层。在「引脚」定位拉杆与红石灯，在「材料」统计占用区块并导出 CSV。
4. 在「仿真」驱动物理网表，拨动拉杆或推进板钟，检查稳定灯态。「波形」可在本次试验台记录、离线参考和实机采样之间切换，「签核」列出红石工艺规则、连接、延迟与等价证明。1 红石刻（RT）等于 2 游戏刻（GT）。
5. 从「导出版图」另存 Litematica 投影、Java 结构 NBT 和大型结构的分片包。独立世界 ZIP 需要另行完成实机验收。

**保存未编译的设计。** 在「工作台」或「RTL」点「保存工程」（`Ctrl+Alt+S`），将全部源码的当前内容、顺序、顶层和设置写入 `.minechip`。用 `Ctrl+O` 或拖放重开。在保存类型中选「便携工程」，可一起打包小型头文件、ROM 初值和 CSV 激励。普通快照仍需保留依赖和相对目录结构。`Ctrl+S` 仅保存当前源文件。要查看已编译的方块版图和签核证据，请打开对应工程目录。

离线编译使用随包提供的 Python 和两个 Windows x64 原生布线器，无需另装 Python、.NET SDK、WSL 或 Minecraft。实机验收另需 [Java 26.4 本机实验环境](../docs/runtime.md)。

在「模板库」选择 `event_bank` 可以分别拨动两路时钟，选择「模拟锁存器」可试验 0 到 15 的强度保持。点「连接硬宏」可复用两个已证明的组合逻辑工程。具体步骤见[便携版说明](PORTABLE.md)。

## 工作区和启动方式

```powershell
.\MineChip.exe --workspace "D:\MineChipWork"
.\MineChip.exe --open ".\design\top.sv"
```

`--open` 接受 `.minechip`、工程目录、RTL 源文件、投影或结构 NBT 等本机路径。每次编译和烧录在工作区 `build/desktop-projects` 下独立保存，RTL 历史可按工程对比和清理。按 `Ctrl+B` 查看工程列表，`Ctrl+K` 搜索工程，`Ctrl+N` 返回新的空工程。工作区、窗口大小和最近工程记录在当前账户的 `%LOCALAPPDATA%\MineChip\desktop.json`。

在源码仓库双击 [MineChip.cmd](../MineChip.cmd) 和 `minechip desktop` 在同步依赖后使用相同的启动路径。启动器比较便携包与 Release 构建时间。桌面源码比所有构建都新且已安装 .NET SDK 时，会先重新构建。使用 `MineChip.cmd --print-path` 可检查路径。首次从源码编译请准备 `uv sync --locked` 和 C++17 编译器。

- [桌面操作指南](../docs/studio.md)提供两份 RTL 的计数器实例、拉杆仿真和同步复位步骤。
- [构建与复验](BUILD.md)说明如何打包原生窗口、编译后端和布线器。
- [投影与 NBT](../docs/implementation.md)说明坐标、初态和分片放置方法。
- 若包含系统级参考工程，可在「模板库」末尾打开 [VexRiscv CPU 演示板](../examples/snake/README.md)，检查取指总线、实体 ROM 和红石灯阵。
