# 自动流水线与等拍重定时

默认编译保持 RTL 的寄存器边界。桌面入口在「综合 → 流水线」。纯前馈路径使用样本拍数调度。带保持、反馈、初值或存储的电路使用状态对应证明，先核对报告中的采样边沿和首个有效输出。

| 参数 | 行为 |
| --- | --- |
| `--pipeline-stages retime` | 保留原来的输入到输出拍数，移动寄存器边界。原设计须已有寄存器 |
| `--pipeline-stages 3` | 前馈或存储读响应在第 3 个上升沿输出第一个样本。支持 1 至 16 级 |
| `--pipeline-stages retime+2` | 对时序反馈进行等拍重定时，再给输出增加 2 级。可指定 1 至 16 拍 |
| `--pipeline-stages auto` | 对一组候选级数做实际布局、布线、提取和预算检查。按最短板钟周期选择，外部时钟按结构延迟选择，平局优先方块少的方案。可能改变延迟拍数 |

## 反馈、使能及存储边界

```powershell
minechip examples/clocked/feedback_retime.sv --pipeline-stages retime --clock-source ring --out build/feedback-fixed
minechip examples/clocked/feedback_retime.sv --pipeline-stages retime+2 --out build/feedback-delayed
minechip examples/macros/rtl/dual_port_ram.sv --macro inferred --pipeline-stages 2 --out build/ram-read
minechip examples/macros/rtl/inline_memory.sv --macro chip --pipeline-stages 2 --out build/rom-ram-read
minechip examples/macros/rtl/sweep.sv --pipeline-stages retime --out build/array-controller
```

[反馈重定时](../src/rededa/synth/retiming.py)把寄存器前的末级逻辑移到寄存器后。举例来说，写入时捕获两个异或项，读出时再异或。使能关闭时两个寄存器都保持。初态从源寄存器反推，必要时改变寄存器的正反相表示。自动模式实际试排保持边界、逻辑后移和反相编码三种候选。单纯的数字级数没有定义如何改变反馈周期，这类输入请用 `retime` 或 `retime+N`。

[存储流水线](../src/rededa/synth/memory_pipeline.py)把 SRAM、ROM、单写双读口和外围寄存器切开。写地址、写数据、写使能以及控制器反馈继续在原边沿更新。数字参数仅调度读响应锥，`auto` 按该锥加权深度选级数。无外围寄存器的异步读取没有可移动的已有寄存器，须使用正数或 `auto`。

**采样语义**　`same_cycle` 在相同输入和同一状态时刻比较，含上电初态。`before_rising_edge` 捕获上升沿前已稳定的输入和旧 Q，经过 N 个边沿后读出，`first_valid_edge=N`。同址读写时，这个样本读到该次写入之前的内容。若组合输出直接依赖输入，不能拿下一拍切换输入后的灯值作同一个样本。以前的 `inductive_register_correspondence` 报告缺少采样字段时，通过 `extra_cycles` 判定是否有输出缓冲。

[状态对应证明](../src/rededa/verify/retiming.py)首先检查停放态经解码后与原始初值对应。然后以任意物理寄存器状态和独立输入证明原输出与延迟输出相等，下一状态经同一解码仍满足对应关系。读响应填充期间每拍都允许新输入，写操作不暂停。签核会从源 RTL 重建映射并另行回放 RedProof。反馈示例已在 Java 26.4 实测两轮、每轮 346 个采样点。

## 复现对比

```powershell
minechip examples/clocked/stream_retime.sv --clock-source ring --effort fast --objective throughput --cycle capture --out build/mix-original
minechip examples/clocked/stream_retime.sv --clock-source ring --effort fast --objective throughput --cycle capture --pipeline-stages retime --out build/mix-balanced
minechip compare build/mix-original build/mix-balanced --matched-stream
minechip examples/clocked/stream_mix.sv --clock-source ring --effort fast --objective throughput --cycle capture --pipeline-stages auto --out build/mix-auto
```

两拍示例 [stream_retime.sv](../examples/clocked/stream_retime.sv) 在第一拍只锁存输入，把运算集中在第二拍。下表记录上述命令的物理提取结果。64 个上升沿上可对齐的 63 个输出字完全一致。

| 方案 | 寄存器位 | 方块 | 占地 XZ | 体积 | 延迟 RT | 板钟预算 GT |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 原始两拍 | 12 | 8,681 | 2,107 | 132,741 | 192 | 292 |
| 等拍重定时 | 15 | 7,433 | 2,623 | 123,281 | 144 | 212 |

重定时增加 3 个寄存器位，占地增加约 24.5%，周期预算缩短约 27.4%。场地有限时可同时设 `--max-area`。另一个[单级示例](../examples/clocked/stream_mix.sv)的 1、2、3、4 级候选分别得到 192、212、248、240 GT。自动模式在这里保留单级。跨层寄存器、反馈线路和时钟分配都会影响周期。`capture` 预算要求自动运行时数据输入保持稳定，切换外部数据时应遵守手动等待和建立时间。

## Java 26.4 回读

两个工程均为 `CLOSED`。两次独立加载各回读 193 组稳态样本，并检查板钟启动、暂停和恢复共 24 个上升沿。各自的 22 个完整周期均与预算一致。重定时后的单刻峰值增加，需同时考虑区块和更新预算。

| 方案 | 实测周期 GT | 手动等待 GT | 区块 | 重载轮变化 | 邻居调用 | 单刻峰值 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 原始两拍 | 292 | 412 | 10 | 185,593 | 3,006,298 | 404 |
| 等拍重定时 | 212 | 316 | 12 | 132,070 | 2,047,550 | 452 |

## 如何核对

1. [前馈展开与调度](../src/rededa/synth/pipeline.py)沿 D→Q 的依赖关系计算每个信号的样本拍数。具有反馈、混合拍数、保持或初值的状态机转用上文的归纳证明。原组合模块增加 `clk` 时钟，名称冲突时使用独立名称。生成器比较提前、推迟和均衡调度，每个信号跨越同一边界时共享一个寄存器。
2. [固定延迟证明](../src/rededa/verify/latency.py)使用独立的原始 RTL 参考和从实际方块提取的新版网表。设旧、新拍数为 M 和 N。给两个电路各自任意的初始寄存器值，每一拍提供一组全新的符号化输入，检查原电路 M 次捕获后的输出与新电路 N 次捕获后的输出。最后一次捕获后同样换一组输入，检测组合直通。起点和每一拍输入都未固定，该结论适用于任意连续数据窗口。前 N−1 个输出为填充期，可能与原设计上电灯态不同。
3. 单时钟归纳证明继续逐位核对生成的 RTL 与物理网表。`formal/equivalence.json` 另含独立的 `latency` 结论。原始输入在 `pipeline/input.sv`，各文件和依赖的边界在 `pipeline/formal/rtl/`。生成的输入为 `pipeline/generated.sv`，调度见 `report.json` 的 `pipeline`，独立证明和反例在 `pipeline/latency/`。签核时重建两个模型并重放证据。
4. `compare --matched-stream` 要求两块时序板具有相同原始 RTL、参数、引脚、工艺、采样数据及预算，至少一侧有延迟证明。它重放证明并按首个有效输出对齐每个上升沿，允许内部寄存器表不同。`--matched` 仍要求完整向量和寄存器样本相同。

上述逻辑证明不覆盖硬件瞬态。需要验证游戏刻、时钟脉宽和存档时，另用 `minechip release 目录 --no-install` 和 `minechip verify 目录 --rtl`。
