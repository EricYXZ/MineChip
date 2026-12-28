# Java 26.4 实机验证与拍摄

[执行脚本](../src/minechip/lab/run.ps1) · [加载与施工](../src/minechip/lab/java/eda/LabPlan.java) · [测试状态机](../src/minechip/lab/java/eda/Harness.java) · [计量器](../src/minechip/lab/java/eda/Meter.java) · [拍摄](../src/minechip/lab/java/eda/Shots.java)

以下命令在 MineChip 目录用 PowerShell 7 执行。每次选择新的 `-Take` 名称，记录写在 `build/lab/<Take>/`。这里使用一次性的本地 Fabric 客户端。脚本只把测试模组放入新实验目录，`-Reload` 会复制整个目标世界。请勿用游戏正在写入的存档作为源。

## 16×16 灯阵的取指与操纵检查

[控制器](../src/minechip/lab/java/eda/SnakeConsole.java)仅操作板上的方向、模式、复位等输入拉杆和 RUN。正式存档中的几何、程序与运行时状态保留在方块中。测试副本会预先加载整片电路。Fabric 在副本保存时可能登记自己的标签，程序读回检查以未运行过验收模组的交付 ZIP 为准。`--verify` 不启动 Java。它逐行重算已记录的实际输入，核对地址、机器字、全部寄存器和灯位。

~~~powershell
$board = "build/snake-example"
uv run minechip snake $board --check --rate 600 --out build/controls
uv run minechip snake $board --verify build/controls
uv run minechip snake $board --key-check --rate 600 --out build/keys
uv run minechip snake $board --verify build/keys
~~~

`--check` 以稳定输入和上升沿数分段检查。实验选项 `--key-check` 在同一个交互控制器内注入按键事件和失焦事件，计划运行 460 个实机板钟。它独立于默认验收，本轮未完成整段按键测试。控制器要自己跨过第 256 拍的连续运行批次，处理转向、失焦停钟、单步、复位、撞墙后停钟和重启。它不操作用户键盘，也不覆盖操作系统的物理按键扫描。实时适配器与控制器的测试边界分开。

从 `build/lab` 中选择已结束并通过签核的 `snake_` 实验名称作为 `$take`。下面的拍摄程序重新验证该次记录，比较关机后的区块数据与最后的实测状态。然后只把该世界的副本交给相机，使用空输入列表，不提供时钟表或图像。拍完再次读盘确认状态相同。若原实验使用烧录固件，需同时提供 `--burn` 和对应目录。

~~~powershell
uv run python -m examples.snake.parked $board --take $take --photo build/parked-panel
./tools/check_square_frame.ps1 -Photo build/parked-panel -Image square.png
~~~

[方屏图像复核](../tools/check_square_frame.ps1)针对原版材质、正视镜头和 1080×1080 的原始 PNG。先从纹理检测行列与间距，再按亮度还原 256 个像素，和对应的物理灯读数比较。初次开局、首步和首次增长三幅实拍的两端灯心跨度均为 804×804 像素，各 256 位全部一致。更换材质包、光影或视角时，应直接检查方块坐标与物理采样。

脚本会阻止同一工作区内多个 MineChip 实验客户端同时启动。它检查已记录的实例目录和进程号，不会终止正在使用的游戏。需要开下一份副本时先保存退出上一份。

## 零初态与复测分开

```powershell
./src/minechip/lab/run.ps1 -Take exampleBuild -Build build/serv -BuildOnly -WaitForExit
./src/minechip/lab/run.ps1 -Take exampleRun -Build build/serv -Reload build/lab/exampleBuild/saves/chip -WaitForExit
```

第一轮施工并等电路稳定，检查输入和声明为 state 的寄存器是否全零，写入 initial.csv 和 readback.txt 后关闭游戏。第二轮从第一轮的副本独立运行向量。处理器即使没有可逆的清零指令，仍能保留启动前的干净样本。用来发布的应是第一轮保存并通过外部审计的初态副本。正常组合测试也可只执行一轮，不传 `-BuildOnly`、`-Reload`。

有任一条件成立时启用新版验证模式，即构建目录含 lab.json、脚本指定 `-BuildOnly`，或 test.txt 包含 state 或 clock 行。老项目若均未使用，保留原本的固定周期测试路径。新建世界从 layout.json 读取 top、spawn，可另给 world_name、yaw、pitch。低于原地面的版图会降低超平坦地层。

## 测试参数

将以下配置保存为构建目录中的 lab.json。各字段均可省略。

```json
{
  "fast": true,
  "forceChunks": true,
  "keepChunks": false,
  "maxChunks": 4096,
  "chunksPerTick": 32,
  "loadTimeoutTicks": 4800,
  "readyTicks": 4,
  "blocksPerTick": 0,
  "dynamic": true,
  "quietTicks": 14,
  "minTicks": 16,
  "maxTicks": 3000,
  "settleTicks": 4500,
  "failFast": true,
  "heapMB": 2600,
  "timeoutSeconds": 1800
}
```

* fast 对没有 NBT 和扩展模式的 setblock 按方块状态字符串缓存原版 BlockInput。与 Java 26.4 的普通 replace 命令一样，保留邻接形状更新、指定属性、放置标志和邻居通知。填充与告示牌仍使用原版命令。readback.txt 按施工文件中的 setblock 顺序逐块回读，完整性和属性比对应由上层审计。
* 按真实占用区块加载，包括跨越的 fill 区间以及输入、探针和状态坐标。负坐标向下取整。forceChunks 默认开启，先分批申请原版强制加载票据，所有区块连续 readyTicks 个服务器回调都进入 BLOCK_TICKING 后才施工。keepChunks 默认关闭，结束后只撤回本次新增的票据。超出玩家模拟距离的机器若需要在发布世界中持续运行，应在构建初态时选择 true。保留票据会增加世界后台负载。
* blocksPerTick=0 在一个服务器回调内依次执行当前阶段全部指令。正数限制每个服务器回调的指令数，分批期间暂时冻结原版世界时间并验证没有前进，之后恢复，再开始稳定检查。放置列表允许一个 `# @settle` 标记。观察者和信号线在标记前，铜灯在标记后放置，避免把施工引起的变化锁进寄存器。
* dynamic 开启时，实际等待至少 minTicks，且必须连续 quietTicks（最少 12）没有区内方块状态变化，所有目标区块均在 ticking 状态且待处理方块刻数量为零。关闭 dynamic 会另外等到 test.txt 的指定周期。maxTicks 和 settleTicks 是每个向量和每个施工阶段的稳定上限，缺省均使用 wait。超限、丢失区块、采样缺块、输入或输出不符均报告失败。静默标准只适用于本工艺的原版红石逻辑，不覆盖一般实体、流体、随机刻或任意命令行为。
* buildOnly 也可写在 lab.json，重载时自动禁用。requireZero 默认为仅构建时开启，复测亦可设置 true。其检查对象是输入拉杆与显式 state 位置，普通组合输出可以为高电平。未列出的内部状态无法由初态检查覆盖。
* heapMB 缺省 2304。新版 timeoutSeconds 缺省 1800 秒，外部调用方的进程期限应大于此值并留出编译时间。`-WaitForExit` 超时仅终止自己启动的测试 JVM，不扫描其他 Java 进程。超时时不得发布该世界。failFast=false 可在匹配失败后继续取证，最终仍返回失败。

### test.txt 约定

```text
wait 200
in 2 60 0
in 2 60 4
clock 2 60 4
out 5 60 2
state 6 60 2
test 00 0 0
test 10 0 0
test 11 1 1
test 10 1 1
```

示例表示端口顺序及期望值，真实坐标取自版图。clock 必须在输入列表内。可改用 lab.json 的 clockIndex（从零开始）。test 行依次为输入、期望输出、可选的期望 Q，均按各类引脚的列出次序给出。输出与输入位宽为零时用 `-`。寄存器建议选择铜灯的实际存储位，读取 lit。锁定中继器读取 powered。若未给期望 Q，则只记录，不声称已比较。时钟和数据应分开切换，[SERV 的三相重放](../examples/frontend/serv_trace/README.md) 每个上升沿需三组稳定向量。

### 证据

| 文件 | 内容 |
|---|---|
| status.json、failure.txt | 运行阶段、区块数、进度、失败原因。启动失败或超时还应查看 game.log、game.err。 |
| initial.csv | 初态输入、时钟、输出和 Q。 |
| samples.csv、activity.csv | 沿用旧列。实际灯值、探针值和服务器端的状态变化、邻居处理次数。CPU 时间受计时精度影响。 |
| states.csv | 每个向量的时钟值、期望 Q、实际 Q、向量状态和 q_checked 标志。 |
| timing.csv | 开始与采样的服务器 tick 序号、实等 GT、末段静默 GT、队列数量、变化数和结果。 |
| events.csv | 加载、施工、切换、采样与观察到的时钟和 Q 方块变化。纯导体自身不改变方块状态时不会产生 Q 变化事件。 |
| readback.txt | 每个 setblock 位置的原版 BlockState。 |
| events.txt | 若提供旧格式 watch.txt，在选定 X/Z 范围内记录每次方块状态变化。 |

## 只读来源的独立拍摄

```powershell
./src/minechip/lab/run.ps1 -Take tour01 -Reload build/lab/exampleBuild/saves/chip -Build build/serv -Shots views.json -WaitForExit
```

仅复用现有存档拍照且不拨任何拉杆时可省去 `-Build`。提供 inputs 时须传入与世界一致的构建目录。下例中第二张保持已有输入。

```json
{
  "width": 1920,
  "height": 1200,
  "renderDistance": 12,
  "fov": 70,
  "hud": false,
  "time": 5000,
  "nightVision": true,
  "gamma": 0.5,
  "settleTicks": 100,
  "views": [
    {"name": "overview", "pose": [12, 90, 8, 130, 30]},
    {"name": "front", "pose": [2, 64, 3, 90, 0], "fov": 55}
  ]
}
```

pose 按玩家 X、Y、Z、yaw、pitch 排列，坐标以脚部为准。每个视角均可覆盖 width、height、fov、hud、time、gamma、nightVision、settleTicks 和 inputs。inputs 可取 all、none，或长度等于 test.txt 输入数的 01- 字符串，其中横杠表示保持。省略时沿用全局设置。带时钟的设计请分镜头按独立向量操作。拍摄模式只按给定时间等待，不承担验证功能。大型机器应留足稳定时间，并使用已经保留加载票据的副本。

客户端使用原版旁观者视角和主渲染目标。切换后会等到角色到位、尺寸匹配并且地形渲染队列连续为空。根级 renderReadyTicks 缺省 4，设置为 0 可跳过渲染队列判断。maxRenderTicks 缺省 900。每张图写入临时文件后同步磁盘，检查 PNG 解码及尺寸后再改名。成品在 `build/lab/<Take>/screenshots`，shot-status.json 记录文件与尺寸。尺寸不符时会报告失败，绝不缩放成要求的大小。

## 真实振荡器与锁存相位

先按上面的 `-BuildOnly` 流程生成已稳定的存档。仅有显式 `-Osc` 和 `-Reload` 同时出现时，脚本才把构建目录中的 osc.json 复制到独立实验目录并执行。正常测试忽略 osc.json。

```powershell
./src/minechip/lab/run.ps1 -Take automatic01 -Build build/bcd_counter -Reload build/lab/counterBuild/saves/chip -Osc -WaitForExit
```

例如，下面的四位计数器测试假设 test.txt 依次声明 reset、手动 CLK 两个 in、四个低位在前的 state 和同序的 out。坐标需换成实际版图的外部引脚、时钟根和锁存器位置。RUN 独立于 RTL 输入列表。

```json
{
  "run": [0, 80, -10],
  "clock": [2, 80, -10],
  "reset": [4, 80, -10],
  "root": [1, 80, -6],
  "inputs": "00",
  "minPeriod": 360,
  "maxPeriod": 500,
  "sampleDelay": 145,
  "pauseAfter": 3,
  "pauseTicks": 520,
  "registers": [
    {"name": "q[0]", "master": [1, 88, 0], "slave": [5, 88, 0]},
    {"name": "q[1]", "master": [1, 88, 4], "slave": [5, 88, 4]},
    {"name": "q[2]", "master": [1, 88, 8], "slave": [5, 88, 8]},
    {"name": "q[3]", "master": [1, 88, 12], "slave": [5, 88, 12]}
  ],
  "expected": [
    {"q": "1000", "out": "1000"},
    {"q": "0100", "out": "0100"},
    {"q": "1100", "out": "1100"},
    {"q": "0010", "out": "0010"},
    {"q": "1010", "out": "1010"},
    {"q": "0110", "out": "0110"}
  ]
}
```

* reset 可省略。提供时，先在 RUN 关闭的情况下拨动 reset 和 CLK 进行一次同步复位，核对 resetQ（默认全零），随后释放 reset。inputs 是固定的外部数据引脚位串，默认全零，CLK 与 reset 位必须为零。随后只拨 RUN。手动 CLK 对整个自动运行段保持为低。所有干预只调用外部拉杆 API，不写根中继器、锁存器和铜灯。
* 根从中继器的 powered 实测。每次上升沿后 sampleDelay 游戏刻检查 Q 与灯。expected 的 q 和 out 依次匹配 test.txt 的 state、out 位序。每段至少两个上升沿，pauseAfter 为第一段拍数，默认取总拍数的一半。minPeriod 和 maxPeriod 约束同段相邻上升沿间隔。可选 minHigh、minLow 均默认 1 游戏刻，启动等待上限 startupLimit 默认为 maxPeriod 的两倍。
* 每位主从中继器使用 locked 状态。上升相位要求主锁定、从解锁，下降相位相反。按位匹配实际到达的相位，允许树中多波传播。缺相、错序、同一游戏刻两次翻转均失败。lockLimit 默认 maxPeriod。可设 maxSkew 限制同一根相位中全部主从到达时间的极差。
* 第一段最后一个自然下降沿后关闭 RUN，等待余波和方块刻队列清空，再连续观察至少 pauseTicks 和已测最大周期一半中的较大值。此时不能有新的根边沿、相位翻转、Q 或灯变化。重新启动后沿用剩余期望序列，期间不复位。最后一拍同样等待自然下降沿和所有锁存相位完成。

| 证据 | 用途 |
|---|---|
| run-trace.csv | 每个根上升沿一行。edge 从零开始，segment 为 run 或 resume。rise_gt、fall_gt、sample_gt 是绝对时刻，period_gt 和 low_gt 在每段首拍留空。run、clock、root 为采样时的实际水平。 |
| clock-skew.csv | 每拍每位对应 rise 与 fall 两行，含根、主从到达时刻和相对延迟。skew_gt 为从锁延迟减主锁延迟，可为负。 |
| clock-hold.csv | 静默后的暂停保持实测，每游戏刻一行。 |
| status.json | 总拍数、完成相位数、周期范围、全树最大偏差、单对最大偏差和保持时长。只有最终 PASS 且计数完整才能认为通过。 |
| activity.csv | 自动测试按两段累计活动量，而普通手动测试按向量计。 |

[八位跑马灯](../examples/clocked/shift_lights.sv) 在从零启动后的首拍注入一个亮点，第八拍后直接环回。[四位 BCD 计数器](../examples/clocked/bcd_counter.sv) 每拍加一，从 9 回到 0，非法 BCD 状态在下一拍回到零。两者都可从全零状态直接开 RUN。
