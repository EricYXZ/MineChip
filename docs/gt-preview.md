# 逐刻预检与物理调试

离线预检从实际方块、方向、锁定端和时钟回路提取事件网络。输入保持时间由物理图的稳定等待量确定。不会读取期望向量作为器件驱动，也不会生成或升级 `closure.json`。结果的 `scope` 始终为 `offline-prediction`。

~~~powershell
uv run minechip examples/clocked/bcd_counter.sv --clock-source ring --effort fast --out build/bcd
uv run minechip simulate build/bcd --steps 5
uv run minechip simulate build/bcd --gt --steps 5 --out build/five.json
uv run minechip simulate build/bcd --gt --stimulus examples/clocked/board-run.json --until 1400
~~~

默认仿真直接求物理网表的稳定态。加上 `--gt` 后输出在游戏刻发生变化的样本，信号强度为 0 至 15。使用 `--probe X Y Z` 可以另外观察一个器件，可重复使用。坐标取自工程版图，未加上导出旋转或放置偏移。手动脉冲先让输入稳定，再把时钟拉高和拉低。需要自定义时刻时，用一份 JSON 数组代替 `--steps` 和 `--inputs`。

~~~json
[
  {"gt": 5, "inputs": {"reset": 1}},
  {"gt": 260, "inputs": {"clk": 1}},
  {"gt": 490, "inputs": {"clk": 0}},
  {"gt": 720, "inputs": {"reset": 0}}
]
~~~

只写需要变化的拉杆，电平用 0 或 1。同一 GT 不可重复写同一个端口。板载环振可以从 `RUN` 启停。读取 `samples` 时，两条记录之间保持前一条的值。`predicted_changes` 和 `peak_changes_per_gt` 分别统计器件输出的预测变化总数及单刻最大值，排除输入拨杆。这两个值不能当成服务器的邻居更新调用次数、TPS 或性能保证。

| 现象 | 本地模型 |
| --- | --- |
| 中继器 | 延迟 1 至 4 RT，侧锁时保持电平，窄正脉冲按所选延迟展宽。按 Java 26.4 的相邻二极管朝向提升直连驱动级的更新优先级，输出互相正对时除外 |
| 火把 | 2 GT 后重新取样并翻转。60 GT 窗口内第 8 次熄灭会报告 `TORCH_BURNOUT`，160 GT 后重试 |
| 侦测器、铜灯与比较器 | 被观察方块变化后等待 2 GT 并输出 2 GT 脉冲。忙碌时合并触发，铜灯只在输入上升时翻转。比较器经过 2 GT 执行比较或饱和减法 |
| 红石灯、活板门、墙柱和铁轨 | 灯点亮即时，熄灭延迟 4 GT。对已通过提取的墙柱和短直轨道，机械状态在同一 GT 更新 |
| 告警 | `GLITCH` 提示一次输入保持期间探针多次变化，`OBSERVER_BUSY` 提示脉冲内又收到事件，`PENDING` 表示截止时还有更新。缩短激励或增大 `--trace-limit` 可处理 `TRACE_TRUNCATED` |

直接按 GT 指定拉杆时刻适用于可提取的 Weave 逻辑与寄存器。[独立时钟](events.md)和 [Hex 强度模式](hex.md)使用 `minechip simulate 工程 --inputs '[…]' --gt`，每次操作自动留出稳定时间。原生 SRAM、独立读写端口、双读端口、ROM 与混合宏可在同一物理时间线上预演。相同优先级按确定的入队顺序执行。区块调度、世界重载、随机刻和所有可能的邻居更新次序仍需[实机验收](verification-lab.md)。

## 存储写窗和多端口读回

~~~powershell
uv run minechip examples/memory/sram/sram_4x4.sv --macro sram --effort fast --out build/store
uv run minechip simulate build/store --gt --steps 1 --inputs '{"we":1,"din[0]":1}' --watch-state "mem[0][0]"
uv run minechip examples/macros/rtl/sweep.sv --macro inferred --return-path wall --effort fast --out build/histogram
uv run minechip simulate build/histogram --gt --steps 6 --out build/histogram-gt.json
~~~

每个存储位的真实侧锁、D 端和 Q 端从方块重新提取。侧锁为零期间，后端数据可以改变 Q。采样寄存器、返回墙柱或侦测器列、铜灯、比较器、阵列译码器和外围逻辑都按实际延迟传播。不同读口可独立选址。写使能关闭时，源脉冲仍然存在，锁不会打开。

- `channels` 给出波形页额外显示的内部信号。默认展示每个物理脉冲源和代表性的存储位。可重复传入 `--watch-state`，名字按 `layout.json` 的 `registers`、`captures` 选取。点击工作台波形的「定位器件」查看该通道在版图中的位置。
- `memory.windows` 按物理开窗时刻列出每一位的 `open_gt`、`close_gt`、`first_write_gt`、初始值、开窗时的 D 值和闭合后的 Q 值。相同值重写也会保留写窗，`writes` 记录 Q 实际改变次数。截断时未关闭的窗保留空的闭合时刻。
- `state` 是功能状态的位串，完整稳定后可传给下一条 `--state`。临时采样器读数单列在 `capture_state`，下一拍先覆盖采样器。需要连续观察在途事件时，请使用同一个 `--stimulus`，不要从中间一帧重启。
- `RAM_SETUP` 与 `RAM_DATA_HOLD` 提示建立或保持风险，`RAM_WRITE` 表示关窗时的值偏离开窗值或 Q 多次变化。`RAM_WINDOW_WIDTH` 及 `RAM_PULSE_WIDTH` 对比实际宽度与 LVS 写窗，`RAM_TRACE_TRUNCATED` 标记写窗记录达到上限。

## 与 Java 26.4 波形核对

准备已通过游戏验收的工程，再分别检查首次运行和重载。工具只把 Java 记录的拉杆变化时刻、输入值和结束时刻送入离线模型。预测完成后，逐条核对真实中继器坐标、GT、侧锁和 Q 电平，再比较每个样本的灯和寄存器。临时采样器只有离线窗统计，表中实测事件仅统计持久 Q 的侧锁与电平变化。

~~~powershell
uv run python -m tools.check_memory_gt build/store build/histogram --run placed
uv run python -m tools.check_memory_gt build/store build/histogram --run reloaded
~~~

以下四份工程两轮均通过，表中列出单轮结果。每轮合计 712 组采样、1,098 个提交写窗和 2,693 条 Q 事件。每轮含输入保持期间的瞬态变化，灯以最终采样时刻为准。

| 顶层 | 采样 | 提交窗 | 临时采样窗 | 逐刻匹配的 Q 事件 | 结束 GT |
| --- | ---: | ---: | ---: | ---: | ---: |
| `sram_4x4` | 120 | 96 | 0 | 263 | 6,979 |
| `dual_port_ram` | 199 | 153 | 0 | 401 | 35,266 |
| `three_port_ram` | 199 | 153 | 0 | 401 | 25,408 |
| `sweep` | 194 | 696 | 256 | 1,628 | 88,814 |

## 周期活动与墙钟预估

[周期计数器](../src/rededa/verify/cycle_activity.py)直接接收布局搜索中的方块和提取结果。组合电路使用八组固定输入。手动时钟每轮分别等待数据设置、STEP 上升和 STEP 下降。自由运行环振先保持输入，启动后跳过两个预热周期，测量八个完整周期。除单刻峰值外，活动数按完整周期取平均。

与普通逐刻波形的器件输出变化口径不同，周期活动按 Java 方块状态写入计数，包括拉杆、侧锁开闭及铜灯的供电脱离。比较器同时计入方块实体变化。火把、动力铁轨、拉杆和比较器的邻居回调按 Java 26.4 上的实测行为计算。当前 Weave 提取不接受红石粉，粉线两项为零。运行中的环振会保留预定的下一次更新。

```powershell
uv run python -m tools.check_cycle_activity build/store build/histogram --run placed
uv run python -m tools.check_cycle_activity build/store build/histogram --run reloaded
```

上述工具单独重放真实输入时间，再打开游戏的活动记录，按向量比较 11 项统计。铜灯、寄存器、预置环振、长铁轨、复合单元、外设与四类存储等 48 份 Java 26.4 工程，两轮共 8,020 组向量均一致，包含 1,415,056 次方块变化、22,335,288 次邻居调用。该对照针对相同的输入时间线。布局搜索所用的八周期负载与完整游戏测试序列各自独立。布局、负载、区块调度或游戏版本变化后，预测值与实际回调仍可能出现差异，耗时以真实服务器记录为准。

## 在工作台里定位

在试验台求值后点「版图电平」。橙色标出高电平接点，浅黄色标出点亮的红石灯和铜灯。点「电平」可以来回切换。点「GT 预检」从当前寄存器状态开始一次独立预演，当前拉杆从全低切换到指定值。有板钟时再给一个手动脉冲。波形横轴单位是 GT，查看下方的变化计数和告警。也可点「加载 GT 激励」指定多次动作。桌面逐刻预演最多显示 65,536 GT 和 4,096 组变化。

在「签核」点「在版图高亮整条路径」查看最长传播路径。原生逻辑工程可以按住 Ctrl 单击接点，回到最近的下游观测端口或寄存器驱动行。关联来自 `source-map.json`，只记录可解析到本工程编译单元的行号。多个信号共享的器件可能对应多个端点，显示最近的一个。极大的图保留前 20 万处映射。没有位置的器件不猜测源码。

证明有反例时，在「构建历史与对比」打开相应失败记录，查看 `formal/counterexample.json` 里的差异位和输入锥。调试几何单独写入 `debug-layout.json`，只用于查错，不会生成施工导出或通过签核。
