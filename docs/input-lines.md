# 长距离输入与时钟主干

`--input-span` 设定数据和同步复位的距离，`--clock-span` 单独设定时钟距离。两者均支持 7 至 256 格，留空保持原有布局。整板装载期间要保持所有经过的区块处于模拟范围。

## 数据输入与同步复位

在「RTL → 布线」设置「输入距离」，将数据拉杆放在矩阵输入端以西。可选周边引脚（中继器）或动力铁轨（侦测器链）。未指定距离时，`--io rail` 仍使用原来的竖向接收器。

```powershell
minechip examples/long_input.sv --input-span 69 --io pads --mapper factor --effort fast --trace examples/long_input.csv --out build/wire69
minechip examples/long_input.sv --input-span 69 --io rail --mapper factor --effort fast --trace examples/long_input.csv --out build/rail69
minechip compare build/wire69 build/rail69 --matched
minechip export build/rail69 --rotate 90 --out build/rail69-east
```

[示例激励](../examples/long_input.csv)连续改变并重复保持电平，最后回到 0。两份版图均为 75 × 6 × 1 格，含相同的读出和支撑。下列为 LVS 提取与 RedProof 核对后的离线结果。

| 输入路线 | 方块 | 延迟 RT | 手动采样等待 GT |
| --- | ---: | ---: | ---: |
| 中继器 | 116 | 39 | 106 |
| 6 段动力铁轨 | 137 | 12 | 64 |

本例用 21 个额外方块换取 27 RT 延迟缩短。铁轨链中每段 2 至 9 格，中间侦测器只转发 2 GT 脉冲。末端铜灯恢复持续电平，比较器读出。6 段链的输入部分耗时 7 RT，表中 12 RT 还包含其后的逻辑和输出。

[提取器](../src/rededa/verify/fastline.py)从读出器件反查至外部拉杆，要求每段有独立支撑、正确方向、唯一驱动和无分支线路。`physical.json` 的 `rail_paths` 逐段列出坐标。`closure.json` 的 `timing.rail_check` 记录四次边沿的离线脉宽、复原与更新预测。预测只覆盖输入链。整板更新量与峰值以实际完成 Java 验收的 `report.json` 中 `activity` 为准。

### 输入线实机对照

两种 69 格输入线分别连接直通模块和 [BCD 计数器](../examples/clocked/bcd_counter.sv)的同步复位，四份工程均在 Java 26.4 完成放置、重载、`verify --rtl` 和 `compare --matched`，状态为 `CLOSED`。计数器采用外部时钟、矩阵和墙柱，命令将上方示例的源文件换为计数器，去掉 `--mapper factor --trace examples/long_input.csv` 并加 `--clock-source external --return-path wall`。下表按中继器 → 铁轨排列，统计重载轮的整板活动。

| 设计 | 回读样本 | 方块 | 延迟 RT | 手动等待 GT | 累计变化 | 邻居调用 | 单刻峰值 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 直通 | 2 × 13 | 116 → 137 | 39 → 12 | 106 → 64 | 328 → 968 | 2,592 → 20,752 | 2 → 20 |
| BCD 同步复位 | 2 × 262 | 1,324 → 1,345 | 60 → 52 | 148 → 132 | 24,658 → 33,618 | 314,148 → 568,388 | 26 → 26 |

铁轨直通线的 968 次变化中，铁轨占 792 次、侦测器占 96 次、铜灯占 16 次。速度收益伴随更新开销，优先留给需要缩短传播时间的长线。时序矩阵将两种输入线下移四格，在入口使用两次反相恢复，避免邻近反馈火把串扰。

时序矩阵的墙柱向西占用 10 格。对 7 至 9 格的短输入线，编译器将接收端移到墙柱下方，另加一段中继器接回逻辑层，让拉杆保持在外沿。铁轨跨度按拉杆至接收器输出接点计算。额外中继器计入整板面积、用料和时延。

## 寄存器内部长线与异步复位广播

在「编辑 RTL → 约束」开启「多时钟域与锁存器」，设置「内部铁轨」或「复位铁轨」。两者可独立使用，均按首个发射中继器到接收接点的距离计，范围 7 至 256 格。以下例子给两位计数器的每一位铺设双向内部线，并为全组共享的异步复位铺一条独立线。

```powershell
minechip examples/clocked/event_counter.sv --internal-span 69 --reset-span 69 --out build/guard
minechip simulate build/guard --inputs '[{"en":1},{"clk":1},{"clk":0},{"clear":1}]' --gt --levels --out build/guard-wave.json
minechip release build/guard --no-install --runs 2
minechip verify build/guard --rtl --reprove
```

- **内部长线**以真实存储器件隔离组合毛刺。上层由受侧锁保护的寄存器或门控铜灯发射，远端恢复稳定电平后送入回读列。下层再从回读铜灯取出已经保存的 Q，通过另一条铁轨把它送回逻辑矩阵。这段路由保留原 RTL 拍数，往返时延计入反馈和保持裕量。裸组合节点、透明锁存器及非零上电的发射端不直接接入铁轨。
- **复位广播**先经过方向相反的两级延时与反相，再由隔离中继器驱动铁轨。接收端恢复电平后分成早、晚两路。断言时先强制 D，再允许写入。释放时先关写窗。离线与 Java 脚本在原始拉杆的低、高两种静息状态各注入 1、2、3 GT 扰动，检查线路各段、锁与 Q 都没有误动作。更长的干扰不在滤除承诺内。正式复位仍需保持到电路稳定。
- [接点核验](../src/rededa/verify/event_links.py)从每个接收铜灯反查铁轨、支撑、方向、唯一驱动与发射器。每个隔离段要求 2 至 9 格。逐刻比对每个发射沿、逐段 2 GT 侦测器脉冲和接收电平。施工先安装所有轨道与侦测器并等待静稳，再放置恢复铜灯，避免铺轨通知改变接收初相。手工搭建也要遵守该顺序。

69 格示例共有 5 条链，每条 6 段，单程 7 RT。版图为 112 × 26 × 13 格，1,191 个方块，稳定上界 292 RT，操作间隔 616 GT。33 组操作含 6 次毛刺注入，离线预测 6,090 次器件变化，单刻峰值 40。逐段记录在 `physical.json` 的 `registered_links` 与 `rail_guard`，整板预测见 `report.json` 的 `predicted`。Java 26.4 按修正的安装顺序完成两轮回读，每轮 33 组。第二轮游戏实测 6,218 次状态变化、122,600 次邻居调用，单刻峰值 40。6 次短脉冲均未写坏寄存器。

## 外部时钟与板载环振

在「RTL → 约束」填写「时钟距离」，再选「时钟主干」。选择「跟随输入输出」时采用布线页的技术。要单独为时钟使用铁轨，请在「布线」中保留「周边引脚」，只把「时钟主干」改成「动力铁轨」。

- **外部时钟**的距离从 STEP 拉杆量到矩阵主从相位分叉点。时钟源为「自动」且指定距离时也走这条路径。支持墙柱回送，可同时设置独立距离的输入线。拨动数据、拉高和拉低 STEP 后，各自等待至少一个 `report.json` 中的 `period_gt`。
- **板载红石环振**的距离从环振根中继器量到平衡树入口。选择「板载红石环振」，使用周边引脚和单列寄存器网格。当前支持至多 24 个状态位，输出须直接连接互不重复的寄存器。先停 RUN 再使用 STEP。自运行时保持 STEP 关闭和输入稳定。

以下命令为同一 [BCD 计数器](../examples/clocked/bcd_counter.sv)生成两组等距对照。每组选用相同 RTL、预算、回送和测试向量，只改变时钟主干技术。

```powershell
minechip examples/clocked/bcd_counter.sv --effort fast --return-path wall --clock-source external --clock-span 69 --clock-line pads --out build/step69-wire
minechip examples/clocked/bcd_counter.sv --effort fast --return-path wall --clock-source external --clock-span 69 --clock-line rail --out build/step69-rail
minechip compare build/step69-wire build/step69-rail --matched
minechip examples/clocked/bcd_counter.sv --effort fast --return-path wall --clock-source ring --clock-span 69 --clock-line pads --cycle capture --objective throughput --out build/ring69-wire
minechip examples/clocked/bcd_counter.sv --effort fast --return-path wall --clock-source ring --clock-span 69 --clock-line rail --cycle capture --objective throughput --out build/ring69-rail
minechip compare build/ring69-wire build/ring69-rail --matched
minechip examples/clocked/bcd_counter.sv --floorplan build/ring69-rail/route.json --out build/ring69-replay
```

新生成的板钟网格检查点会保存主干距离、线路和周期依据。最后一条命令沿用这些参数与原寄存器坐标，重新提取并证明整板。要比较不同接线，可在回放时显式指定 `--clock-line pads`。旧网格检查点没有主干配置，仍沿用原本的时钟入口。

### 物理与时序检查

[时钟提取器](../src/rededa/verify/clockline.py)从实际方块找出时钟源、接收器和各主从锁的驱动器，在 `physical.json` 的 `clock_link` 里记录坐标和到达时间。板钟只在经过结构验证的环振根部出线。RUN 控制从主干下方通过，铁轨不进入环振反馈回路。两种时钟都在第一次分配之前恢复完整电平。

`closure.json` 的 `timing.clock_check` 用 GT 仿真检查四次切换，包含保持高相时翻转数据。板钟还在实际周期下各运行三拍，中间停钟并重启。上升沿和下降沿各计一次，共核对 12 个边沿。对 69 格距离，主干本身从 68 GT 降到 14 GT。6 段铁轨各用 2 GT，末端比较器再用 2 GT。只有中间侦测器发送窄脉冲。

| 主干与整板尺寸 | 方块 | 最长延迟 RT | 手动等待 GT | 板钟周期 GT |
| --- | ---: | ---: | ---: | ---: |
| 外部 STEP，28 × 18 × 89 | 1,002 → 1,023 | 86 → 59 | 200 → 146 | 无 |
| 环振，19 × 41 × 81 | 1,315 → 1,324 | 108 → 81 | 244 → 190 | 268 → 160 |

以上均为中继器 → 动力铁轨。板钟的周期差是相同 69 格跨度下两次物理布局的差值，只适合需要远置时钟源的工程。

外部 STEP 的两份工程已在 Java 26.4 双轮回读，每轮 262 个样本，均为 `CLOSED`。重载轮累计变化为 22,694 → 33,094，邻居调用为 294,300 → 589,400，单刻峰值均为 26。实机 `reloaded_events.csv` 的 `W0` 起对应 `clock_link.probes` 中的坐标，逐一核对每段侦测器脉宽、铜灯翻转、比较器和锁相位。

板钟的两份工程也通过了 Java 26.4 双轮回读、`verify --rtl` 和 `compare --matched`。每轮 262 个手动样本。重载轮累计变化为 30,666 → 40,286，邻居调用为 479,580 → 770,000，单刻峰值均为 133。另开一次独立的 RUN 试验，连续跑 12 拍，停钟保持一整个周期，再跑 12 拍。下表仅统计该试验的两个运转阶段。

| 主干 | 每拍 GT | 高相 / 低相 GT | 根部到锁 GT | 最大偏斜 GT | 累计变化 | 邻居调用 | 单刻峰值 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 中继器 | 268 | 134 / 134 | 122 | 0 | 9,832 | 143,678 | 133 |
| 动力铁轨 | 160 | 80 / 80 | 68 | 0 | 13,384 | 250,910 | 133 |

`osc-events.csv` 包含启动前复位的 2 次切换和自运行的 48 次根部切换。铁轨版本的 50 次切换通过 6 个侦测器，共记录 300 个宽度为 2 GT 的脉冲。`clock-audit.json` 的 `clock_trunk` 汇总受检边沿，`clock-skew.csv` 同时核对四个位的 192 对锁相位。`osc-activity.csv` 和 `reloaded_activity.csv` 分别记录自动与手动活动。离线 `clock_check` 的两组三拍试验与 Java 的两组十二拍试验长度不同，累计变化量不直接比较。

长线中途拆改、快速连续拨动或局部卸载可能丢失边沿。停掉 RUN 和 STEP，清空链上脉冲并确认接收铜灯未点亮后再继续。铁轨不能直接接到有毛刺的组合网或任意振荡器。
