# Micro8 可编程八位红石处理器

[单文件顶层](../examples/processor/micro8.sv) 只接收 `clk`、`reset`，八盏灯直接接在 `led[7:0]` 寄存器上。程序计数器从片上 ROM 取指，两个读口取源操作数。加法、访存、写回、条件跳转都由片上逻辑完成。每个有效上升沿执行一条指令。外部无需供应指令、内存数据或寄存器应答。

## 观察第一轮运行

从全部 Q 为零开始，保持 `reset` 和手动时钟关闭，打开板上 `RUN`。第六个上升沿第一次点亮灯。下表沿号从 1 开始，跟踪文件里的 `edge` 从 0 开始。两次 OUT 之间，灯保持上次写入的值。

| 阶段 | 写灯上升沿 | 按常规高位在左表示的十六进制灯值 |
| --- | --- | --- |
| 向前扫描 | 6、12、18、24、30、36、42、48 | 01、02、04、08、10、20、40、80 |
| 反向收拢 | 57、62、67、72、77、82、87、92 | 7F、3F、1F、0F、07、03、01、00 |

[扫描程序](../examples/processor/scanner.asm) 将单个亮位逐次翻倍，写入数据 SRAM 的第 0 到 7 行，再从对应行读回并输出。然后逆序读取这八个字节，逐一减 1，得到从七盏亮灯逐步缩至全灭的图案。第 93 个上升沿执行最后一条条件跳转，条件为假，四位 PC 自然回到 0。数据存储器保留 `01 02 04 08 10 20 40 80`。第二轮会覆盖同样的数据。

单步时先停下 `RUN`，等根时钟和内部写入脉冲全部结束。保持输入稳定，再拨动手动时钟上升、下降并让电路收敛。同步复位必须经历一个上升沿，它清零 PC 和 LED，并禁止寄存器堆及数据 SRAM 写入。它保留三个存储阵列的内容。固件在首次读取各个数据之前都会先写入。

## 结构与指令

| 部件 | 规格 | 作用 |
| --- | --- | --- |
| `imem` | 16 × 17 ROM | 每个地址一条指令，最低 17 位对应地址 0 |
| `rf_a`、`rf_b` | 各 8 × 8 1R1W SRAM | 读地址独立，共用写使能、目标寄存器、写数据和上升沿 |
| `dmem` | 8 × 8 1RW SRAM | 读写共用地址，组合读、上升沿写 |
| `pc`、`led` | 4 位、8 位 | 顺序取指或绝对跳转，OUT 更新灯组 |

8 个通用寄存器都可写，包含 r0。两个副本在相同初态和共同写入下保持一致，共有 128 个物理 Q。加上数据 SRAM 的 64 位和外围寄存器 12 位，整机共有 **204 个物理状态位**。组合读依次经过程序 ROM、并行的两个寄存器读口、数据 SRAM。写回只在上升沿提交，同一指令可以读出旧值再写回同一寄存器。

每条 17 位指令的高六位采用独热控制。目标寄存器占位 10 至 8，源 A 占位 7 至 5，源 B 占位 4 至 2。立即数及跳转目标复用不需要的源字段。汇编器只生成下列合法形式。

| 汇编 | 有效控制位 | 操作 |
| --- | ---: | --- |
| `LDI rd, imm` | 16 | 将位 7 至 0 的立即数写入 rd |
| `ADD rd, ra, rb` | 15 | 将两源之和的低八位写入 rd |
| `LD rd, [ra]` | 14 | 用 ra 的低三位寻址，把数据字节写入 rd |
| `ST [ra], rb` | 13 | 把 rb 写入 ra 低三位选择的数据行 |
| `OUT ra` | 12 | 把 ra 锁存到 LED |
| `BNZ ra, target` | 11 | 若 ra 非零，将 PC 设为指令低四位所给的绝对地址 |
| `NOP` | 全零 | PC 前进，其他状态保持 |

## 重新编程

在 MineChip 根目录执行。汇编器支持 `#` 注释、前向或后向标签、十进制与 `0x` 数值。立即数接受 −128 到 255。不足 16 条的代码用 NOP 填充。更换固件会改变 ROM 内容，需要重新编译实体电路。当前芯片没有运行时改写代码的接口。

```powershell
python -m examples.processor.assembler
python -m examples.processor.generate --firmware examples/processor/squares.asm --edges 62 --out build/squares
python -m examples.processor.verify --bundle build/squares --simulate
```

[平方数程序](../examples/processor/squares.asm) 通过累加连续奇数算出 1、4、9、16、25、36、49、64，每次先写 SRAM 再读回显示。生成器同时写出含新 ROM 的 `build/squares/micro8.sv` 和对应测试程序。若只需替换 ROM，可用 `python -m examples.processor.assembler examples/processor/squares.asm --rtl build/other/micro8.sv`。

## 综合与验证

下列命令使用原生映射和两块宏一层的上限。只把顶层交给物理编译器，它会识别并生成四块存储宏。[models.sv](../examples/processor/models.sv) 只给独立 Icarus 测试台使用。请给新实验选择新目录。

```powershell
python -m minechip examples/processor/micro8.sv --macro chip --mapper select --banks-per-tier 2 --clock-source ring --trace examples/processor/micro8.csv --auto-edges 186 --offline --out build/micro8_check
python -m examples.processor.verify --simulate --proof --project build/micro8_check
python -m pytest -q tests/test_processor.py
```

本次离线布局选择 `select-parity`，74,237 个非空气方块，尺寸 151 × 166 × 198，实际提取图与 RTL 的等价证明通过。环形时钟在该版图上的配置周期是 3,928 游戏刻。若世界维持每秒 20 游戏刻，每条指令约需 196 秒。不要用逻辑仿真速度估算玩家等待时间。不同工艺、排程或布局会产生不同的时钟预算。

[测试台](../examples/processor/bench.sv) 仅在首拍之前建立全零初态，之后只改变两个外部引脚。独立的 [Python 汇编解释器](../examples/processor/machine.py) 用单份架构寄存器数组执行语句。每个上升沿与 Icarus 比较实际取指、读口、写口、灯和全部 204 个 Q。时钟保持高电平和下降沿也会检查状态不变。默认两轮共 186 个上升沿、106 次寄存器写入、16 次存储、32 次加载、32 次写灯，条件跳转实际发生 28 次。

[独立指令语义证明](../examples/processor/proof.py) 直接从汇编按 PC 展开控制流，将两个寄存器副本作为互相独立的自由状态。Yosys 另行展开 RTL，Z3 比较任意二值复位及当前状态下的 204 个下一状态位和 8 个输出位。全部 212 位通过。用 `python -m examples.processor.proof` 可从源码重建这项布局前证明。布局后仍需物理提取和实机检查。

[离线复核](../examples/processor/verify.py) 默认只需 Python 标准库。加 `--simulate` 会调用 Icarus，`--proof` 会用 Z3 重放已保存的查询，`--project` 从 `physical.json` 取得实际 Q 与输出顺序，再逐沿检查 `osc.json` 计划。已有完整游戏测试记录后，在同一工程目录追加 `--measured` 才会读取 `run-trace.csv`，检查行数、时间顺序、开关与全部实测状态。该项不取代写入脉冲和时钟暂停的物理审计。上面的离线命令不会启动游戏。

## 数据文件

- [micro8.csv](../examples/processor/micro8.csv) 含 558 条建立、上升、下降采样，`drive` 按 reset、clk 排列。[micro8.readback.csv](../examples/processor/micro8.readback.csv) 始终停在低电平时钟，检查非零存储状态能否保持。
- [micro8.edges.csv](../examples/processor/micro8.edges.csv) 含逐指令地址、读写内容、跳转及状态。[micro8.expected.json](../examples/processor/micro8.expected.json) 每项为上升沿后的 `q` 和 `out`。
- [micro8.json](../examples/processor/micro8.json) 保存顺序、统计和校验摘要。位串均为低位在前，先是 rf_a、rf_b、dmem 的各行，再是 pc 和 led。数值 1 的八位灯串写作 `10000000`。
- [仿真记录](../examples/processor/micro8.evidence.zip) 包含独立模型、测试台、汇编和原始日志。[逻辑证明](../examples/processor/micro8.logic-proof.zip) 包含指令语义图、RTL、金网表、证明报告与 SMT 查询。

## 从 RTL 到世界

三种实现均完成 186 拍实机测试，并在第 93 拍暂停后恢复。micro8（本机 `build/v2/micro8/closure.json`） 用两个副本实现双读，含 204 位状态，74,237 个方块，板钟周期 3,928 GT。micro8s（本机 `build/v2/micro8s/closure.json`） 换用同一组 SRAM 单元的两个读口，含 140 位状态，58,433 个方块，周期 2,788 GT。behavioral_cpu（本机 `build/v2/behavioral_cpu/closure.json`） 从行为写法推断双读 SRAM、数据 SRAM 和掩模 ROM，含 140 位程序状态和 8 个内部采样位，68,396 个方块，周期 2,404 GT。三者使用同一段 [scanner 程序](../examples/processor/scanner.asm)。详见[指令复核](behavioral-check.md)和[布局比较](compaction.md)。
