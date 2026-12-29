# 早期 RedstoneEDA 后端

> 本文记录早期工艺。现在通过 `python -m minechip --legacy` 使用，默认工艺请看[项目主页](../README.md)。历史对照结果仅供参考。

早期工艺把 SystemVerilog RTL 映射为原版拉杆、红石粉、中继器、火把和灯。当前的 `--legacy` 默认执行综合、三维布局布线、静态检查、RTL 对照和离线导出。加 `--world` 才会启动 Java 26.4 测试并安装新存档。玩家打开验收存档后可以直接操作，无需编译器或测试模组。

打开全加器分层查看器（本机 `build/full_adder/index.html`） · 四位加法器（本机 `build/add4/index.html`） · 两位 ALU（本机 `build/alu/index.html`） · 计数器（本机 `build/counter/index.html`） · 综合对照数据（本机 `build/comparison.csv`）

打开 `index.html` 即可进入 MineChip 像素风查看器。点击端口名定位方块，组合电路可点击电平切换到对应的已采样向量。时序电路按原始顺序回放。游戏重载数据通过核对后，页面会同时列出 RTL 与实测输出，点击单元信号强度可在版图定位。末尾的回零样本单独标注。缺少回读或记录不一致时，页面只显示 RTL 预测。

游戏内的全加器，两层交叉布线与前置面板（本机 `build/full_adder/stack.png`）

## 直接玩

在 Minecraft Launcher 选择 **Codex MC Engineer 26.4**，进入单人游戏。四个新存档的名称都以 RedstoneEDA 开头。所有坐标按 X、Y、Z 排列。双击空格可在创造模式飞行。

| 世界 | 输入与读数 | 实机验证 |
| --- | --- | --- |
| full_adder（本机存档） | 面向面板，从左到右为 a、b、cin。上方两灯从左到右为 sum、cout。打开 a 和 b，关闭 cin，等约 3 秒，应只有 cout 亮。 | 两层、790 块、8 种输入（本机 `build/full_adder/reloaded.csv`） |
| add4（本机存档） | 输入在 X=5、Y=60，从 Z=0 到 −32 每隔 4 格一位。顺序为 a 的 0–3 位、b 的 0–3 位、cin。到 Y=126、Z=2 看灯，X 从 0 到 −16 为 sum 的 0–3 位和 cout。每组等约 9 秒。 | 11 层、7,649 块、512 种输入（本机 `build/add4/reloaded.csv`） |
| alu（本机存档） | X=5、Y=60，沿负 Z 依次为 a[0]、a[1]、b[0]、b[1]、op[0]、op[1]。op[1:0] 的 00、01、10、11 对应加、减、与、异或。约 5 秒后到 (0,90,2) 和 (−4,90,2) 读低位、高位。结果保留低两位。 | 五层、3,922 块、64 种输入（本机 `build/alu/reloaded.csv`） |
| counter（本机存档） | 时钟在 (9,62,8)，同步复位在 (5,64,−8)，使能在 (5,64,−12)。Q0、Q1 灯分别在 (5,64,2)、(5,64,−2)。保持 reset 关、打开 en。将 clk 由关拨到开，计数加一。拨回关再进行下一次，每次操作间隔约 5 秒。 | 两层逻辑与两位寄存器、914 块、16 种状态与控制输入组合、113 个采样点（本机 `build/counter/reloaded.csv`） |

这些等待时间按每秒 20 游戏刻估算。测试世界以原版 tick sprint 加速墙钟时间，每一步红石更新仍由游戏处理。避免连续快速拨动，火把可能熄灭。所有存档均从输入关闭开始。计数器的复位在上升沿生效。也可把各自构建目录中的同名 ZIP 解压到其他 Java 26.4 实例的 saves 目录。

三只输入拉杆和两盏输出灯的实机截图（本机 `build/full_adder/panel.png`）

## 从自己的 RTL 构建

在本项目目录打开 PowerShell。当前电脑已经具备依赖。把下面命令中的文件换成你的 RTL，默认顶层名等于文件名。

```powershell
# 在 MineChip 工程根目录执行
python -m minechip --legacy examples/full_adder.sv
```

无需写约束、网表、方块坐标或测试程序。若另加 `--world`，工具会依次启动两个隔离的本地 Java 客户端，先生成新世界并测试，再从磁盘重新载入副本复测。两轮都通过才复制到主实例的 saves 并输出 ZIP。同名存档会保留，新版本追加随机后缀。默认构建目录为 build/顶层名，已有报告时新建带后缀的目录。控制台给出实际路径。显式指定 --out 会在该目录写入同名构建文件。

```powershell
python -m minechip --legacy examples/counter.sv
python -m minechip --legacy examples/alu.sv --top alu --offline
python -m minechip --legacy examples/add4.sv --offline --engine yosys
python -m tools.benchmark
# 在首次游玩前检查四个交付存档与备份的字节是否一致
python -m tools.verify_release
python -m pytest -q
```

- 默认的 native 路径使用 Slang 解析及检查 SystemVerilog，自研代码完成位级展开、化简、子图覆盖、相位分配、工艺映射和物理优化。Icarus Verilog 独立运行原始 RTL 生成期望结果。Yosys 仅用于可选的组合对照路径。
- --offline 只做静态与逻辑验证，报告中的游戏状态为 NOT_RUN。--limit 默认 1024，允许 2 到 4096。组合输入超过上限时使用固定种子采样，包含全零和全一。时序设计要求状态和数据输入的完整转移表能装入上限。
- --panel auto 对两层、最终均为反相输出的组合实现自动附加前置面板。其他设计将拉杆放在底层，灯放在顶层或寄存器旁。--panel no 可去掉前置面板。
- 仅编译可信的本地 RTL。原始代码会交给 Icarus 执行。运行环境为 Python 3.13、[Python 依赖](../requirements.txt)、iverilog 和 vvp。实机配置见[环境说明](runtime.md)。离线编译不需要启动游戏。隔离实验目录留在 build/lab/placed* 与 build/lab/reloaded* 供诊断。

## RTL 支持范围

**组合逻辑**支持单文件、扁平模块、无符号 [N:0] 总线、连续赋值、网络初值、常量位选和部分选择、拼接、按位或归约逻辑、相等和不等、加减及条件选择。可参考 [ALU](../examples/alu.sv) 和 [四位加法器](../examples/add4.sv)。

**时序逻辑**支持一个上升沿时钟，一个 1–3 位寄存器输出总线，一条直接非阻塞赋值。使用三目运算表达同步复位和使能。状态从零出发，并要求所测状态能回到零。下面是[实测计数器](../examples/counter.sv)。

```systemverilog
module counter(input clk, input reset, input en, output logic [1:0] q);
    always_ff @(posedge clk)
        q <= reset ? 2'b00 : (en ? q + 2'd1 : q);
endmodule
```

当前不支持任意过程块、多时钟、异步复位、RAM、三态和 X/Z 逻辑。原生路径不做模块实例展开。可选 Yosys 路径能展开部分层次化组合代码，映射后仍需符合后端的单元限制。游戏测试范围保守限制在 X/Z 各 ±85、Y 59–319，实际还取决于区块加载、机器性能和测试时间。超范围会停止发布。测试通过只说明给定版本、方向和测试轨迹在稳定后读数正确，不保证脉冲、极限频率、任意更新次序或其他游戏版本。

## 红石工艺和实现

[工艺参数](../src/minechip/pdk/java26.json) 与 [几何生成](../src/rededa/pnr/layout.py) 共同定义标准单元。工艺文件提供规则、预算和单元配方名称，几何代码实现配方。可以用 --pdk 指定兼容的参数文件，例如调高 delay_rt 的优化权重。直接更改配方名称不会自动生成新几何。

1. [RTL 展开](../src/rededa/frontend/rtl.py) 把总线拆成低位在前的有向图，保留取反极性，折叠常量并共享公共子表达式。
2. [综合与映射](../src/rededa/synth/__init__.py) 枚举 2–4 输入切割，求局部真值表的积项覆盖，比较正相和反相输出。候选方案进入真实布线，再按方块数、包围盒体积和红石刻延迟加权选择。每个设计的候选结果都能在 candidates.json 中复查。
3. [布局布线](../src/rededa/pnr/layout.py) 把同时存活的信号分到间距 4 格的轨道，逐层交替 X/Z 方向。每级抬升 6 格，由分发线、上行接点、汇集线和折返输出组成。无接点的交叉线隔层越过。UP3 用玻璃托粉爬升 3 格，INV_UP3 用中继器和火把柱恢复并取反。多个接点在同一条汇集线上实现或逻辑。长线补中继器。正相直通也占用实际空间。
4. [寄存器与反馈](../src/rededa/synth/sequential.py) 用受侧向锁定的中继器构成主从存储单元。时钟树用反相分支控制两排锁。返回路径采用实心石英阶梯和恢复器。Java 版玻璃只适合这套设计的上行段。下降入口误用玻璃曾让计数器无法写入，现有回归测试会破坏该位置并验证工具能拒绝。
5. [静态检查](../src/rededa/verify/check.py) 检查方块冲突、支撑、意外侧锁、粉线强度和环路。由方块位置与朝向反向搜索驱动端，按照 15 格粉线预算提取组合网络，和独立 RTL 仿真比较。估计延迟按中继器和火把累加，另给灯熄灭留余量。时序设计在 Q/D 处切开，另查反馈阶梯与锁定点，完整闭环依靠实机测试。查看器的关键路径虚线依次连接延迟元件，并非逐格粉线轨迹。
6. [实机测试](../src/minechip/lab/java/eda/Probe.java) 使用原版命令一次性放置方块，之后只操作真实拉杆和采样方块。计数器的每个可达状态与输入组合通过拉杆序列到达，时钟高电平时还会翻转数据检查保持。工具逐项比对灯与 RTL，回读电路材料、方向与延迟属性，清除测试玩家数据，再复制并重载。测试模组不进入发布世界。主存档禁止命令方块。

采用的机制参考 [垂直传输](https://minecraft.wiki/w/Redstone_circuits/Transmission)、[红石粉](https://minecraft.wiki/w/Redstone_Wire) 与 [红石元件](https://minecraft.wiki/w/Redstone_components)。墙柱配侦测器适合传递更新事件，这套电平逻辑选用玻璃梯、火把柱和实心阶梯。

## 综合对照

复现脚本（本机 `benchmark.py`） 对同一 RTL、同一真值表、同一物理后端关闭附加面板后比较。基线为 Yosys 0.67 的 synth -flatten -noabc 后接 abc -g OR,NOR。表中每组数按“自研 / Yosys”排列。延迟是静态估算，RT 为红石刻，1 RT 等于 2 游戏刻。这里的基准只比较这五个设计以及这一种基线映射。

| 设计 | 逻辑层 | 电路方块 | 延迟 RT |
| --- | --- | --- | --- |
| 一位全加器 | 2 / 5 | 684 / 1,136 | 17 / 25 |
| 两位加法器 | 7 / 7 | 2,107 / 3,221 | 41 / 40 |
| 四位加法器 | 11 / 11 | 7,649 / 12,463 | 72 / 82 |
| 两位 ALU | 5 / 7 | 3,922 / 5,506 | 38 / 45 |
| 选择与归约 | 4 / 5 | 1,949 / 2,871 | 31 / 29 |

五项方块数都较少，三项延迟较低。全加器增加面板后为 790 块、18 RT。电路计数包含布线支撑，不含标牌和装饰地面。

## 产物与排查

| 文件 | 用途 |
| --- | --- |
| index.html | 离线查看单层、3D、关键路径与输入输出。游戏通过后可查重载时各单元的实际信号。页面切换已测样本，不会遥控游戏。 |
| input.sv、tb.sv、vectors.json | 原始 RTL、Icarus 测试台和输入输出。时序设计另有 transitions.json。 |
| process.json、netlist.json、candidates.json | 工艺快照、带极性的网表与候选代价。 |
| layout.json、place.mcfunction | 世界坐标、材料、单元、接点和施工命令。施工文件使用绝对坐标，只适合空白测试世界。 |
| report.json、readback.txt | 静态延迟、覆盖率、游戏状态与实机方块回读。 |
| placed.csv、reloaded.csv | 首次与重载实测。各字符串按界面端口顺序排列，总线低位在前。末行额外恢复初始输入。cell_power_hex 为单元输出粉线强度。 |
| 顶层名.zip | 复测通过后生成的原版存档备份。 |

如果游戏测试失败，先看对应 CSV 的第一个 FAIL，再按控制台给出的 lab 子目录检查 game.log 和 readback.txt。离线通过不会被记作实机通过。查看器使用随附的 [Geist 字体许可](../src/minechip/web/Geist-LICENSE.txt)。
