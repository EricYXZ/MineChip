# 从纯行为 RTL 独立复核八位处理器

[behavioral_cpu.sv](../examples/processor/behavioral_cpu.sv) 只声明两个字节数组 `rf`、`dmem`、一个程序计数器、一个输出寄存器和常量代码映像。它没有实例化存储宏。验证器以 [scanner.asm](../examples/processor/scanner.asm) 为指令规范，不需要编译器推断出来的存储器仿真模型，也不依赖预制输入 trace。

## 使用

在 MineChip 根目录运行。第一条命令只需要已有 RTL 与工具链。第二条命令让编译器自动产生手测和板载时钟程序。第三条核对正式工程的信号次序、测试输入、时钟计划和证明。输出目录请使用新的路径。

```powershell
python -m examples.processor.behavioral_check --simulate --proof
python -m minechip examples/processor/behavioral_cpu.sv --cycles 188 --auto-edges 186 --offline --out build/behavioral_check
python -m examples.processor.behavioral_check --project build/behavioral_check --require-generated --cycles 188 --auto-edges 186 --simulate --proof --artifacts build/behavioral_proof
```

已有完整游戏测试记录后，用以下命令对照实测事件。验证器只读取工程，不会启动客户端。

```powershell
python -m examples.processor.behavioral_check --project build/v2/behavioral_cpu --require-generated --measured --simulate --proof
python -m pytest -q tests/test_behavioral_check.py
```

- `--require-generated` 要求没有外部 trace，检查编译器自动生成的手动开关序列，包括完整首尾复位和低电平归位。对自己指定了显式输入序列的工程，可省略这个开关复核。结果会标出刺激来源。
- `--cycles` 和 `--auto-edges` 在指定工程时用于核对长度。省略时，从导出的程序与配置推断长度。无工程时默认手测 188 沿、自主运行 186 沿，也可以指定 64 等其他长度。
- `--artifacts` 保留独立输入、预期状态、接口表和结果摘要。启用相关选项时还会生成 Icarus 的测试台与原始日志、指令语义图、Yosys 金网表和 SMT 查询。没有指定目录时仅在临时目录中工作。

默认模板的实测结果可将目录替换为 `build/template-validation/behavioral_cpu`。编辑器允许把示例里的 CRLF 统一成 LF。[源码核对](../examples/source_binding.py)只在提交边界接受这一转换，提交文件、证明输入、清单和原始字节摘要仍需逐一匹配。报告里的 `source_sha256` 对应随附例程，`compiled_source_sha256` 对应实际编译的文件。

## 独立的判断依据

1. **逐指令参考。** [检查器](../examples/processor/behavioral_check.py) 先把扫描汇编重新编码，逐字核对源码中的 16 条 ROM 指令。随后用[整数解释器](../examples/processor/machine.py) 根据上一拍寄存器和内存执行语句。它只在低到高转换时推进一次，高电平重复采样和下降沿均保持原状态。连续两个有效复位沿逐个执行。复位清零 PC 与 LED，保留寄存器和数据 RAM。
2. **裸 RTL 仿真。** `--simulate` 直接用 Icarus 编译行为文件和自动生成的观察测试台。全零初始条件只在首拍前设置一次。之后只改变 `reset` 和 `clk`。手测与低时钟保持阶段连续执行，自主程序另启一次全零仿真，逐样本比较 140 个 Q 与 8 个 LED。仿真阶段的低时钟保持只能检查状态语义，实际的存盘重载另由 `--measured` 检查。
3. **任意当前状态证明。** `--proof` 直接从汇编按 PC 展开指令语义。两个读口都使用同一份寄存器状态，得到所有下一状态方程。另用 Yosys 从单一输入文件 `behavioral_cpu.sv` 独立展开金网表，Z3 比较任意二值当前状态和 reset 下的 140 个 D 位与 8 位输出。总计 **148 位 PROVED**。有工程时还会重放该工程单独产生的物理等价查询。将 RTL 的加法替换成异或的负测得到了反例。
4. **引脚和状态对应。** 从 `physical.json` 的位名识别 64 个 `rf[row][bit]`、64 个 `dmem[row][bit]`、四个 `pc[bit]` 和八个 `led[bit]`。这些名字没有 `.mem` 中间层。检查器按导出顺序重排参考值，并核对 `layout.json`、`test.txt` 的每个实体探针坐标、工程 RTL、金网表摘要和物理图摘要。缺失、重复或错位信号都会导致失败。
5. **物理图逐拍回放。** 对每个稳定样本，检查器按拓扑次序直接计算导出物理图上的信号值，每批最多并行检查 1,024 个样本。它逐次比较输出，还会把每个上升沿前的 140 个 D 位与指令执行后的 Q 比较。手测 188 拍、自动 186 拍的工程合计检查 1,158 个样本和 374 次状态转移，包括时钟保持低电平的 34 个冷读样本。
6. **实测回读。** `--measured` 对照各次独立加载的初态、开关、时钟及静默时间、灯和存储状态。它从汇编指令推断本拍应写的行，按真实坐标检查中继器解锁、必要的翻转和重新锁定。自动时钟通过 `run-trace.csv` 逐拍核查，还调用独立的 `bankaudit` 验证根时钟、写入脉冲、暂停、恢复和方块连接。冷读回复用末次手测的状态，要求时钟不动，且再次加载前后的快照一致。缺少完整冷读证据或最终发布状态不是 PASS 时，不能通过这项检查。

## 两种起步方式

| 项目 | 自动生成的手动开关 | 板载时钟 |
| --- | --- | --- |
| 初始状态 | 全部 140 个 Q 为零 | 另一次全零启动 |
| 有效上升沿 | 188 | 186 |
| 有效复位的沿号，从 1 开始 | 第 1、188 沿 | 无 |
| 执行指令数 | 186 | 186 |
| 首次写灯 | 第 7 沿 | 第 6 沿 |
| 执行 OUT 次数 | 32 | 32 |
| 仿真驱动样本 | 566，另有 34 次工程冷读回 | 558，等效为每沿三个电平采样 |

两条路径均执行两轮相同程序。每轮灯组按十六进制依次显示 `01 02 04 08 10 20 40 80 7F 3F 1F 0F 07 03 01 00`。命令输出的 `reset_edges`、`first_out_edge` 从 0 起算，因此首末手动复位记录为 `[0, 187]`，自动首次写灯记录为 5。末次手动复位后仍有 19 个 Q 为高。用 64 沿手测时总计 194 个样本，复位沿记录为 `[0, 63]`，末态随运行长度而变。

## 如何看写入窗口

一次 188 沿手测中，首末两沿执行复位，其余 186 沿执行 106 条寄存器写入、16 条数据存储、32 条写灯及 32 条分支。PC 和 LED 的物理存储位每拍都打开写窗口。LED 不需要更新时，输入保留旧值，不能把每次解锁都计为一次写灯。两块 SRAM 则只应解锁选中的字节。

| 位置 | 每轮应打开的位写窗口 | 计算 |
| --- | ---: | --- |
| PC | 752 | 188 × 4 |
| LED | 1,504 | 188 × 8 |
| rf | 848 | 106 × 8 |
| dmem | 128 | 16 × 8 |

交付工程（本机 `build/v2/behavioral_cpu/closure.json`） 已通过全部检查。独立指令解释器、Icarus 和逻辑证明均通过，实际记录包含 186 个上升沿与 744 个源脉冲，周期及暂停均为 2,404 游戏刻。两次手测各 566 个样本，四组写入窗口数量均符合上表，宽度均为 16 游戏刻。保存非零状态后冷启动，首次读回有 19 位为高，34 个低时钟样本全部一致。
