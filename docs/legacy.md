# 早期 RedstoneEDA 后端档案

> 旧粉线矩阵和阶梯反馈编译器已退役。新 RTL 统一使用 [Weave 3](weave3-general-architecture.md)。这里的坐标、向量与实机数据仅适用于当时交付的存档。

早期工艺使用拉杆、红石粉、中继器、火把和灯。已有版图仍可通过[离线查看器](../src/rededa/export/legacy.py)回放，已有世界可用 [Anvil 审计器](../src/rededa/export/anvil.py)核对材料、坐标和静态状态。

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

## 用当前编译器构建和复核

在仓库根目录运行以下命令。前两条把同一批原始 RTL 交给当前底座。基准脚本在同一物理规则和输入向量下对比两种自研映射，每次在 `build/benchmark/` 下建立独立目录，保存版图及 `comparison.csv`。离线复核脚本重新构建四个示例，执行独立 LVS、RedProof 和时序检查。

```powershell
python -m minechip examples/full_adder.sv
python -m minechip examples/counter.sv
python -m tools.benchmark
python -m tools.verify_release
```

如果本机保留了完整历史证据及对应世界 ZIP，可以追加目录，例如 `python -m tools.verify_release build/full_adder`。脚本会用当前 RTL 重建的独立提取图逐条复核旧向量，并校验两轮 Java 读数与 ZIP 中的实体方块。指定 `--installed` 还会对照已安装的世界。历史输入、布局和验证记录只读，离线复核不会签发新的 Java 成绩。

## 历史工艺

旧后端将同时存活的信号排在相隔四格的正交轨道上，逐级交换 X/Z 方向，每级上升六格。玻璃阶梯负责上行，主从中继器的反馈则经石英阶梯下降。组合逻辑曾用 [15 格红石粉检查器](../src/rededa/verify/check.py)复核。新工艺的时序和引脚规则见[实现说明](implementation.md)。

## 早期综合对照

下表记录当时关闭附加面板后，在同一粉线底座上的测量。每项依次为自研映射和 Yosys 0.67 加 ABC 的历史结果。1 RT 等于 2 游戏刻。这些数值不适用于当前的原生映射基准。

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
