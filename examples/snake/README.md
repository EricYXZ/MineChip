# VexRiscv 贪吃蛇 · 16×16

[主板 RTL](board.sv)把一颗可更换固件的五级 VexRiscv、八个拉杆和 256 盏独立红石灯接在一起。开局蛇长 3，向右移动，吃到 29 个果实后长度达到 32，获胜停在最后一帧。撞墙或撞到自己也会停住。复位可以重新开局。

![Java 26.4 原版灯阵，出厂程序运行到第 36 拍](../../docs/images/snake-world.png)

图中一排四盏亮灯是刚吃到第一颗果实的蛇，下一颗果实出现在它的右下方。每个亮点对应一个实际方块。

**只想检查游戏逻辑时，先跑下面的离线测试。** 在仓库根目录执行，推荐 Python 3.11 以上版本。测试不启动游戏，也不做整机布线。

~~~powershell
uv sync --locked
uv run python -m examples.snake.machine --check
uv run python -m pytest -q tests/test_snake_board.py
~~~

`--check` 从 RTL 重新生成布尔网表，并逐字节核对[演示板的布尔参考网表](evidence/snake-machine.json)。[测试](../../tests/test_snake_board.py)只通过八个输入操纵这台机器。独立的参考模型用坐标队列存蛇身，每拍检查全部灯、头尾、长度、果实和 CPU 总线。

- 开启穿墙后，参考模型通过寻路在 3,172 个板钟上升沿内提交 223 步，吃到 29 个果实。它还刻意让新果实候选落在蛇身上，验证重新选点。
- 一次连续折返走遍全部 256 个格子，每盏灯都分别亮过和灭过。
- 换上只跳转或只初始化的两份对照程序，持续取指和拨动摇杆都不会让蛇移动。

这些数字来自布尔机。要判断某个实物版图是否通过 Minecraft 验收，请查看该工程的 `closure.json` 和相应游戏记录。

## 接线与程序

- **处理器**采用[上游 VexRiscv 派生核](cpu.py)，保留流水线、取指、访存等待、寄存器冒险和跳转刷新。MineChip 负责综合、物理实现和验证。此例只开放 x0 到 x3，允许 ADDI、ADD、限定地址的 LW 与 SW，以及页内四字节对齐的 JAL x0。[指令范围与上游核对照](evidence/cpu.md)列出具体限制。
- **程序存储**使用原版红石火把 ROM，64 个 32 位机器字，共 256 字节。2,048 个掩膜位置上，有火把表示 1，空位表示 0。PC 的第 2 至 7 位驱动字地址，32 根数据线把所选指令送回 CPU。读取过程不依赖命令、数据包或客户端。这个版本使用二值触点，尚未采用堆肥桶多电平存储。
- **游戏外设**负责方向判定、边界、蛇身、碰撞、果实和灯阵。出厂程序让 CPU 每步读取两个数，执行加法，然后写入新位置。外设只在收到位置写入后推进蛇身。果实选点可继续占用后续板钟。没有预存动画或逐帧刷新程序。
- **显示**按行编号，左上为 `led[0]`，右下为 `led[255]`。从操纵台看，横纵相邻灯中心都相距 2 格，发光区域宽高各 31 格。每个像素有独立寄存器，停钟后能保持画面。蛇头和果实亮度相同，开局连续的三格是蛇，孤立亮点是果实。

| CPU 访问 | 地址 | 作用 |
| --- | --- | --- |
| LW | `0x100` | 读当前蛇头的格号，格号为行号乘 16 再加列号 |
| LW | `0x104` | 采样方向和穿墙设置，读本次位移的低 8 位 |
| SW | `0x108` | 提交 CPU 相加所得的新格号，外设取低 8 位 |
| SW | `0x10C` | 初始化蛇身和第一颗果实 |

[出厂程序](snake.S)先写一次 `0x10C`，随后把四条步进指令展开 15 次再跳回。下面的循环是可单独汇编的最小例子。随附的[短程序](short.S)调换了两条加载指令的目标寄存器，每步都跳回。

~~~asm
    sw x0, 0x10c(x0)
loop:
    lw x1, 0x100(x0)
    lw x2, 0x104(x0)
    add x3, x1, x2
    sw x3, 0x108(x0)
    jal x0, loop
~~~

## 快速版与出厂版

[快速版](cached.S)在开局后只读一次 `0x100`，之后用 x1 保留蛇头，用 x2 读位移。低八位自然回绕。每次仍然要读真实摇杆端口、执行 ADD 并写 `0x108`。每轮展开 20 步，最后跳回方向读取。复位后会重新读取头位置。这个做法要求运行中只有 CPU 推进蛇头，不能由别的写端独立改位置。

[固件对照实验](firmware_study.py)枚举 6 种寄存器分配与两种 ADD 操作数次序。在同一组 223 次转向采样下，每次提交后逐一检查蛇头、尾、方向、长度、果实、状态和全部灯。先按总拍数选择，再按寄存器与 ROM 数据线翻转数之和、火把数选择。PC 位属于寄存器，单列展示，评分只计一次。

| 同一局从上电到获胜 | 出厂版 | 快速版 |
| --- | ---: | ---: |
| 板钟上升沿 | 3,172 | 2,719 |
| 原始 RTL 的 685 个寄存器稳定值翻转次数 | 78,611 | 62,078 |
| 其中 6 位字地址的翻转次数 | 1,873 | 1,411 |
| 32 位 ROM 数据稳定值翻转次数 | 5,935 | 4,949 |
| 写入 ROM 的火把 | 438 | 435 |

这些是[离线对照](evidence/firmware.json)的结果，未计传播毛刺、邻居更新或计算机功耗。复算所有候选用 `uv run python -m examples.snake.firmware_study --check`。在桌面端从「模板库」加载演示板后，可在「实体 ROM 烧录」中汇编快速版，检查机器字与火把位置。出厂程序更适合观察每一步的完整读写握手。

## 离线生成与换固件

已经有通过物理检查的 `vex_snake` 工程时，可直接把下面的 `$board` 改为它的路径，跳过构建。新建工程需要可用的 C++17 工具链和空输出目录。整机布局布线较耗时，建议单独运行。

~~~powershell
$board = "build/snake-example"
uv run python -m examples.snake.build --out $board
uv run minechip export $board --verify
~~~

`LAYOUT_PROVED` 表示离线物理检查通过。先看 `exports/vex_snake.litematic`，其次是 `exports/vex_snake.nbt`。大结构另有 `exports/vex_snake-structures.zip` 分片。世界 ZIP 在后续单独生成。投影粘贴、坐标和上电注意事项见[实现格式说明](../../docs/implementation.md)。

已有板子时，换程序只改 ROM 触点，保留 CPU 和布线。第一次烧录请给出新输出目录。第二次省略源文件即可复核这一份结果。

~~~powershell
$burn = "build/snake-short"
uv run minechip flash $board examples/snake/short.S --out $burn
uv run minechip flash $board --out $burn
uv run minechip export $board --burn $burn --verify
~~~

支持 `.S`、`.asm`、每行一个八位十六进制字的 `.hex` 或 `.mem`，以及小端 `.bin`。允许 1 至 64 字，不足部分补 NOP。烧录前检查每个机器字，物理取指端还会把非法字转为 NOP。输出目录内的 `firmware/program.hex`、`firmware/program.bin` 与 `firmware/snake.lst` 可用于和 `firmware/snake.S` 中的程序逐条对照。更换输入文件时，输出目录仍统一用 `snake.S` 保存这次实际烧录的指令源码。

如要在游戏里手工改一个机器位，先在**副本**上停钟，确认 STEP 关闭并等待电路稳定。读取副本对应的 `program-rom.json`，第 `i` 个字的第 `b` 位坐标为 `(x - 2*(i+1), y + 5, data_z[b])`。字索引 0 至 63，位号 0 至 31，低位从 0 开始。只改该处红石火把，保留承托块、上方方块和信号线。按版图坐标搬移过电路时，需加上相同的平移量。改好后先复位，再启动。手改的世界已偏离原签核文件，正式复核请使用烧录器另导出副本。

## 在游戏内操作

原版世界可直接拨动实体拉杆。发行样例的出生点在 `(145, 65, −67)` 附近。面向屏幕走向左前方的台阶，在 `(162, 69, −38)` 附近打开 `(162, 70, −34)` 处的 RUN。保持 STEP 关闭。[操纵台坐标](evidence/layout.md)按原版图原点给出。开始时所有灯熄灭，CPU 在第 7 拍完成开局。

停钟后调整方向，等信号稳定再运行，方向会在 CPU 下次读取 `0x104` 时采样。每次最多选一个方向，全部关闭会沿用上一次行进方向。禁止直接掉头，允许进入本次移动刚好腾出的尾格。

| 拉杆 | 用法 |
| --- | --- |
| RUN、STEP | 连续板钟、单拍。单步时先关 RUN，等信号稳定再开 STEP，等稳定再关 STEP，再等稳定。发行板每次保守留 2,464 GT，20 GT/s 下约 123 秒 |
| RESET | 保持至少一个板钟上升沿，再关闭。后续由固件初始化屏幕 |
| PAUSE | 阻塞 CPU 数据总线。已开始的果实选点仍能结束。长期暂停请关 RUN |
| UP、RIGHT、DOWN、LEFT | 上、右、下、左 |
| WRAP | 开启后由对边进入，关闭后越界会结束游戏 |
| SEED | 关闭时首果在第 8 列第 7 行，开启时在第 6 列第 5 行，均从 0 开始。进食时还会按当前开关选择后续序列 |

以下命令需要先按[运行环境指南](../../docs/runtime.md)配置 Java 版与隔离测试环境。只有尚未实机验收的工程才需要执行 `release`。它会启动游戏做验收，`--no-install` 保留现有单人存档。通过后确认 `closure.json` 为 `CLOSED`，再运行交互副本。

~~~powershell
uv run minechip doctor
uv run minechip prepare
uv run minechip release $board --no-install
uv run minechip verify $board --rtl
uv run minechip snake $board --rate 200
~~~

已安装游戏依赖且主板通过验收时，也可从源码工作区双击 [Play-Snake.cmd](Play-Snake.cmd) 打开单独的键盘控制副本。交互副本中，F6 开始或停钟，方向键转向，F7 走一个板钟，F8 复位。`/snake wrap` 切换穿墙，`/snake seed` 切换果实序列，`/snake neutral` 清空方向。辅助控制器操作实体开关并限制快进速度。F6 连续运行，控制器每 256 拍在完整脉冲后自动续跑。离开游戏窗口会暂停。连续六拍的全部寄存器、灯阵与 ROM 总线都无变化时，控制器请求停钟。F8 复位后用 F6 重新开始。关掉交互副本不会改写工程母版。

要玩刚才的短程序，可在同一已验收工程上给烧录结果追加世界副本。

~~~powershell
uv run minechip flash $board --out $burn --world
uv run minechip snake $board --burn $burn --rate 200
~~~

## 时间、负载与复核

[同预算对照与实物坐标](evidence/layout.md)记录完整 16×16 硬件。默认实现有 795,060 个方块，板钟周期 1,796 GT。每秒 20 GT 时，一个板钟约 89.8 秒，普通一步约 20 分 57 秒。在 [Windows 工作台](../../docs/studio.md) 中可查看实体引脚、时序、材料清单和实测波形。原版世界用于观察真实器件和取指。

一个 CPU 板钟通常跨越许多游戏刻。出厂固件在无等待的布尔机上第 7 拍初始化屏幕，第 21 拍首次移动，随后通常间隔 14 拍，每 15 步跳回多 3 拍。快速版首步同样在第 21 拍，随后间隔 12 拍，每 20 步跳回多 3 拍。短程序普通步间隔为 17 拍。暂停、转向停钟和果实重试可能拉长等待时间。

- 在具体工程的 `closure.json` 查询 `clock.period_gt`。以每秒实际处理的游戏刻数为分母，出厂程序普通移动耗时约为 `14 × period_gt ÷ 实际 GT/s` 秒，快速版将 14 改为 12。原版正常速度通常为 20 GT/s。限速值是上限，机器无法达到时会更慢。
- 暂停、撞墙或获胜后，请关 RUN，避免时钟空转。发行存档会保持 472 个区块加载，长期不用请保存并退出世界。单贴投影或 NBT 时需自行保证完整电路均处于可运行区块中。控制器的 `--rate` 可选 200 至 2400 GT/s，默认 600，建议从 200 起步。保持单个游戏副本运行，避免同时做布线和游戏验收。时钟停住后无需扫描刷新灯阵。
- 需要实机证据时，下面第一条命令会在隔离副本上按有限序列拨动拉杆，保存 ROM 读数、寄存器和灯状态。第二条只复查已有记录。自定义 `--sequence` 的时长单位是板钟上升沿，例如 `22:idle,8:pause,14:down`。

~~~powershell
$audit = "build/snake-trial"
uv run minechip snake $board --check --rate 200 --out $audit
uv run minechip snake $board --verify $audit
~~~

### 完整一局的实机回归

下面第一条命令在独立存档里运行 3,201 个板钟上升沿，可能持续数小时。第二条只复查已有证据。请选择新的证据目录，勿同时运行多个游戏副本。

~~~powershell
uv run python -m examples.snake.victory $board --out build/snake-win --rate 1200
uv run python -m examples.snake.victory $board --verify build/snake-win
~~~

[完整输入](victory.py)由[独立队列模型](../../tests/test_snake_board.py)寻路得到。它只包含拨杆组合和保持拍数，复核时每一拍均对照电路的 616 个寄存器、256 盏灯、物理地址和 32 位 ROM 数据。验收要求单次启动连续移动 223 步，吃到 29 个果实，在第 3,172 拍获胜，随后观察 22 拍停留，再复位并重新开局。复核时若任何接口数据或时序不匹配，不能报告通过。测试不切换世界，保持同一局的状态，每次换方向前先排空一个完整脉冲并停钟。它验证了分段操纵的接口协议，F6 的实时按键、切出窗口和自动续跑另行测试。

测试快速版时先在同一主板上创建烧录副本。这里以 2,719 拍结束一局，再等 22 拍验证获胜画面保持，最后停钟。不会安装存档。

~~~powershell
$fast = "build/snake-fast"
uv run minechip flash $board examples/snake/cached.S --out $fast --world --check 96
uv run python -m examples.snake.victory $board --burn $fast --out build/snake-fast-win --rate 1200
uv run python -m examples.snake.victory $board --burn $fast --verify build/snake-fast-win
~~~
