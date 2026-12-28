# Micro8s 单份双读寄存器堆

[Micro8s 顶层](../examples/processor/micro8s.sv) 保持 [Micro8 的指令集与扫描程序](processor.md)，把两份同步写入的寄存器阵列换成一个 8 × 8 的 `rededa_sram_2r1w` 宏。两个读地址 `raddr0`、`raddr1` 独立选出源操作数 A 和 B，写地址 `waddr` 由目标寄存器号决定。三者可以相同。组合读取旧值，写使能为高时在上升沿统一提交。r0 至 r7 均可读写。

| 物理状态 | Micro8 | Micro8s | Micro8s 向量中的位置 |
| --- | ---: | ---: | --- |
| 寄存器堆 | 128 位 | 64 位 | 0 到 63，依次为 `rf.mem[0][0]` 到 `rf.mem[7][7]` |
| 数据 SRAM | 64 位 | 64 位 | 64 到 127，依次为 `dmem.mem[0][0]` 到 `dmem.mem[7][7]` |
| 程序计数器 | 4 位 | 4 位 | 128 到 131，PC 低位在前 |
| LED 锁存值 | 8 位 | 8 位 | 132 到 139，LED 低位在前 |
| 合计 | 204 位 | 140 位 | 总计减少 64 个 Q |

代码 ROM 仍为 16 × 17 位，最低的 17 位对应地址 0。状态位减少约 31.4%，这不能直接换算成方块数、面积或游戏刻数的降幅。第二个读地址译码器、读出线及反馈布线也需要空间。

## 运行与核对

从全零初态出发，保持 reset 和手动 CLK 为低，打开板上 RUN。每个上升沿执行一条指令。第六个上升沿点亮第一盏灯。每 93 个上升沿完成一轮，数据 SRAM 依次写入八个独热字节，逐行读回显示，再逆序取数并减一形成收拢图案。

| 阶段 | 上升沿号，从 1 起算 | LED 字节，十六进制 |
| --- | --- | --- |
| 写入并读回 | 6、12、18、24、30、36、42、48 | 01、02、04、08、10、20、40、80 |
| 反向读出减一 | 57、62、67、72、77、82、87、92 | 7F、3F、1F、0F、07、03、01、00 |

同步复位在上升沿清零 PC 和 LED，同时禁止两块可写存储器更新。固件重新运行时会先写入所需初值。手动单步前应关闭 RUN 并等待内部脉冲结束，建立稳定的输入后再操作 CLK。

在 MineChip 根目录执行。第一条命令复验随附的程序和证明，第二条用新的目录离线生成实体电路，第三条按物理 Q 及输出名核对板载时钟的预期序列。

```powershell
python -m examples.processor.verify --top micro8s --simulate --proof --compare
python -m minechip examples/processor/micro8s.sv --macro chip --mapper select --banks-per-tier 2 --clock-source ring --trace examples/processor/micro8s.csv --auto-edges 186 --offline --out build/micro8s_check
python -m examples.processor.verify --top micro8s --project build/micro8s_check
```

在已经完成游戏测试、有完整 `run-trace.csv` 的工程上追加 `--measured`，例如执行 `python -m examples.processor.verify --top micro8s --project build/v2/micro8s --measured`。命令会拒绝不完整记录、错误的手动输入、错误的边沿次序，以及任意一位寄存器或灯的实测差异。未传 `--measured` 时只复核计划。物理时钟的脉冲宽度和偏斜仍需另行审计。

## 三项独立检查

1. [Icarus 测试台](../examples/processor/bench_s.sv) 仅在首次运行前建立全零 Q，之后只拨动 clk 和 reset。两轮 186 个上升沿均与汇编解释器逐拍一致，包含 106 次寄存器写入、16 次存储、32 次加载和 32 次写灯。全部 558 条建立、上升和下降采样，在删除 Micro8 第二份寄存器副本后逐位相同。还使用了编译器自带的正式 2R1W 行为模型交叉仿真。
2. [指令语义证明](../examples/processor/proof.py) 按 PC 直接展开汇编，不复用硬件译码。对任意当前状态和 reset，Yosys + Z3 已证明 140 个下一状态位和 8 个输出位，共 148 位等价。可用 `python -m examples.processor.proof --top micro8s` 从源重新建立。
3. `--compare` 读入两版独立展开的 Yosys 金网表。假定旧版的两个寄存器副本都与新版对应寄存器相同，数据 SRAM、PC 和 LED 也相同。对任意这类起始状态和同一个 reset，验证旧版 204 个 D 都等于新版对应 D，且 8 个输出相同，共 212 条等式。全零状态满足前提，单步又保持这个关系，因此任意相同的复位序列都产生相同的逐拍 LED 和架构状态。该结论针对同步二值语义，不能替代实机定时验证。

## 重新汇编

工具默认仍以 `micro8` 为顶层。指定 `--top micro8s` 可以把同一份汇编装入新版 ROM。下列命令产生另一套完整的顶层与独立测试序列，显示从 1 到 8 的平方数。物理编译时只传生成的 `micro8s.sv`，行为模型由编译器提供。

```powershell
python -m examples.processor.generate --top micro8s --firmware examples/processor/squares.asm --edges 62 --out build/micro8s_squares
python -m examples.processor.verify --top micro8s --bundle build/micro8s_squares --simulate
python -m pytest -q tests/test_processor.py
```

[测试向量](../examples/processor/micro8s.csv) · [逐指令记录](../examples/processor/micro8s.edges.csv) · [低时钟复读](../examples/processor/micro8s.readback.csv) · [时钟预期](../examples/processor/micro8s.expected.json) · [状态顺序和摘要](../examples/processor/micro8s.json) · [仿真归档](../examples/processor/micro8s.evidence.zip) · [148 位逻辑证明](../examples/processor/micro8s.logic-proof.zip)
实机存档（本机 `build/v2/micro8s/micro8s.zip`）和整片签核（本机 `build/v2/micro8s/closure.json`）保留了两轮手测、暂停恢复和冷读回。板载时钟在 Java 26.4 连续完成两个 93 拍循环，周期 2,788 GT。与双副本实现的逐项比较见[处理器](processor.md)。
