# 独立时钟、写入门控与锁存器

适用于带外部拉杆的电路。各时钟可分别触发，也可以同时上升。每次操作之间必须等电路稳定。要让单一时钟持续运行，见[板载时钟主干](input-lines.md)。单比特还有更小的[直接铜灯触发器](copper-storage.md)。

## 先试双时钟

从工作台的「模板库 → 时序控制」打开 [event_bank.sv](../examples/clocked/event_bank.sv)。右侧会显示「多时钟域与锁存器」。编译后打开「仿真」，先将 `rst_n`、`en`、`d[0]` 置 1，单独触发 `clk_a`。这时左侧读 1，右侧仍为 0。再把输入改为 2，点击「同步上升沿」。左侧得到 2，右侧采样的是上升沿之前的 1。拉低 `rst_n` 会立即发起左侧复位，右侧保持 1，无需再推钟。

```powershell
minechip events examples/clocked/event_bank.sv --out build/domains
minechip simulate build/domains --inputs '[{"rst_n":1},{"en":1,"d":1},{"clk_a":1},{"clk_a":0},{"d":2},{"clk_a":1,"clk_b":1},{"rst_n":0}]' --gt --levels --out build/domain-trace.json
minechip signoff build/domains --reprove
minechip release build/domains --no-install --runs 2
minechip verify build/domains --rtl --reprove
```

也可用 `minechip examples/clocked/event_bank.sv --clock-domains --out build/other`。输入数组的每项为一次操作，未列出的拉杆保持原值。向量可以写作 `"d":2`，或分别给出 `"d[0]":0` 与 `"d[1]":1`。稳定值由 `samples` 给出，`transient.samples` 只记录变化时刻与首末时刻。工作台「GT 波形」会将本次操作展开到逐刻视图，可点选边沿、侧锁或输出定位到三维版图。

![两个同时上升的时钟在独立写入窗口中采样](images/eda-domains-gt.png)

## 支持的电路

- 顶层为单个 ANSI 端口模块，有 1 到 64 个可观察状态位，最多 128 个外部输入位。各组可用 `always` 或 `always_ff`，使用非阻塞赋值和独立标量上升沿输入。可包含常量上电初值和组合输出。每个寄存器由唯一过程写入。
- 直接的 `if (en)` 或 `if (!en)` 条件可以在写入窗口门控整组寄存器。默认开启。使用 `--no-clock-gating` 保留 D 端回送，便于同激励对照。其他组合条件保留在数据通路中。
- [异步复位计数器](../examples/clocked/event_counter.sv)使用高有效复位，[初值示例](../examples/clocked/event_preset.sv)使用低有效复位。首个条件必须匹配敏感列表中的复位极性，覆盖该组所有位并写入固定值。若上电时复位已有效，初值须与复位值相容。
- [透明锁存器](../examples/clocked/event_latch.sv)使用 `always_latch if (gate) q <= d;`。高电平时跟踪前馈数据，落下后保持。启闭时不能同时改数据，组合数据有竞争风险时请逐个改变输入。禁止透明反馈、锁存器与触发器间的直接交叉、把时钟当数据或用组合逻辑产生时钟。
- 同一次操作允许多个时钟改变。数据与使能需在另一步设置，异步复位和锁存开关单独操作。相邻两步至少间隔 `report.json` 的 `period_gt` 游戏刻。所有涉及区块都要保持加载。自由运行且频率无关的振荡器和任意异步跨域不在这种外部控制协议内。

## 从物理接点到证明

1. [前端](../src/rededa/frontend/events.py)解析事件控制并记录原始源码 `source/design.sv`。独立证明使用 `input.sv` 中的单步语义，每个时钟位表示本步是否发生上升沿。辅助观察步只参与证明，实物上没有公共时钟拉杆。复核时重新从源码生成参考文件。
2. [布局器](../src/rededa/pnr/events.py)给每个时钟布置两条 2 RT、6 RT 的通路，经减法比较器得到 8 GT 的上升沿脉冲。使能决定写入窗口是否到达侧锁。复位先强制数据，再开放写入，撤销顺序相反。隔离中继器、活板门和竖向侦测器把已存储的变化传到读出铜灯。
3. [提取器](../src/rededa/verify/events.py)从方块接点恢复脉冲源、侧锁、数据和反馈，只在实际储存点切开回路。以任意旧 Q 和事件组合证明输出与下一状态。检查最快反馈是否晚于最迟关窗，至少留 2 RT。双时钟示例两条跨域路径分别留 39 和 33 RT。复位也独立检查建立与释放余量。
4. [逐刻预检和实机比对](../src/rededa/verify/event_program.py)核对每次开窗、抑制、铜灯写入与断电。整条序列连续仿真，Java 对同一干净存档独立加载两轮。保留 `loadN_events.csv`、`loadN_states.csv`、`loadN_timing.csv` 等原始记录。GT 预测、形式等价与 Java 读数分开报告。

## 实测对照

```powershell
minechip events examples/clocked/event_gated.sv --no-clock-gating --out build/feed
minechip events examples/clocked/event_gated.sv --out build/gate
minechip compare build/feed build/gate --matched
```

[四位示例](../examples/clocked/event_gated.sv)两侧源码、初态、过程、输入、期望输出与 Q 序列一致。门控使体积从 20,416 降至 6,496 格，片区由 6 个区块减到 4 个。单刻峰值有上升。下面 6 个工程分别通过 Java 26.4 两次回读及独立重证，状态均为 `CLOSED`。延迟为保守稳定上界，等待列用于手动操作。后三列取第二轮实测。

| 示例及配置 | 方块 | 延迟 RT | 等待 GT | 每轮样本 | 累计变化 | 邻居调用 | 单刻峰值 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| event_gated 回送 | 1,067 | 118 | 268 | 35 | 4,794 | 78,496 | 11 |
| event_gated 门控 | 415 | 80 | 192 | 35 | 2,086 | 30,856 | 13 |
| event_bank 双时钟 | 936 | 256 | 544 | 53 | 5,272 | 77,440 | 12 |
| event_counter 异步清零 | 557 | 220 | 472 | 31 | 2,512 | 42,436 | 8 |
| event_latch 透明锁存 | 199 | 50 | 132 | 13 | 650 | 8,380 | 7 |
| event_preset 非零上电 | 911 | 256 | 544 | 51 | 4,894 | 74,020 | 13 |

`event_preset` 在第一个时钟前读到 `tx=1`、`rx=2`。四个初始位在 `formal/equivalence.json` 的 `initial_state` 中逐位列出。Java 实验失败时，未通过核验的读数不会替换已有离线工程，可以检查隔离日志后重新运行 `release`。
