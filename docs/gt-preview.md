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
| 中继器 | 延迟 1 至 4 RT，侧锁时保持电平，窄正脉冲按所选延迟展宽 |
| 火把 | 2 GT 后重新取样并翻转。60 GT 窗口内第 8 次熄灭会报告 `TORCH_BURNOUT`，160 GT 后重试 |
| 侦测器、铜灯与比较器 | 被观察方块变化后等待 2 GT 并输出 2 GT 脉冲。忙碌时合并触发，铜灯只在输入上升时翻转。比较器经过 2 GT 执行比较或饱和减法 |
| 红石灯、活板门、墙柱和铁轨 | 灯点亮即时，熄灭延迟 4 GT。对已通过提取的墙柱和短直轨道，机械状态在同一 GT 更新 |
| 告警 | `GLITCH` 提示一次输入保持期间探针多次变化，`OBSERVER_BUSY` 提示脉冲内又收到事件，`PENDING` 表示截止时还有更新。缩短激励或增大 `--trace-limit` 可处理 `TRACE_TRUNCATED` |

直接按 GT 指定拉杆时刻适用于可提取的 Weave 逻辑与寄存器。[独立时钟](events.md)和 [Hex 强度模式](hex.md)使用 `minechip simulate 工程 --inputs '[…]' --gt`，每次操作自动留出稳定时间。RAM 写窗、混合存储宏和其他未知结构会拒绝预检。相同优先级按确定的入队顺序执行。区块调度、世界重载、随机刻和所有可能的邻居更新次序仍需[实机验收](verification-lab.md)。

## 在工作台里定位

在试验台求值后点「版图电平」。橙色标出高电平接点，浅黄色标出点亮的红石灯和铜灯。点「电平」可以来回切换。点「GT 预检」从当前寄存器状态开始一次独立预演，当前拉杆从全低切换到指定值。有板钟时再给一个手动脉冲。波形横轴单位是 GT，查看下方的变化计数和告警。也可点「加载 GT 激励」指定多次动作。桌面逐刻预演最多显示 65,536 GT 和 4,096 组变化。

在「签核」点「在版图高亮整条路径」查看最长传播路径。原生逻辑工程可以按住 Ctrl 单击接点，回到最近的下游观测端口或寄存器驱动行。关联来自 `source-map.json`，只记录可解析到本工程编译单元的行号。多个信号共享的器件可能对应多个端点，显示最近的一个。极大的图保留前 20 万处映射。没有位置的器件不猜测源码。

证明有反例时，在「构建历史与对比」打开相应失败记录，查看 `formal/counterexample.json` 里的差异位和输入锥。调试几何单独写入 `debug-layout.json`，只用于查错，不会生成施工导出或通过签核。
