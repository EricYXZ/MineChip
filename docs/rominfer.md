# 从普通 SystemVerilog 推断程序 ROM

[behavioral_cpu.sv](../examples/processor/behavioral_cpu.sv) 只声明一个常量参数、两个普通数组、程序计数器和灯寄存器。顶层不需要任何专用存储模块声明、替代模型或存储初始化脚本。它执行与 [Micro8s](micro8s.md) 相同的 [扫描程序](../examples/processor/scanner.asm)。

## 编译与复核

在 MineChip 工程根目录选择一个新目录。以下命令完成离线编译，并由独立的指令解释器复核生成的测试计划。

```powershell
python -m minechip examples/processor/behavioral_cpu.sv --macro inferred --cycles 188 --auto-edges 186 --offline --out build/behavioral_demo
python -m examples.processor.behavioral_check --project build/behavioral_demo --require-generated
```

`--macro inferred` 要求找到可以证明的存储边界。省略该选项时，默认流程也会检查适合推断的 RTL。`--offline` 不启动游戏。加上 `--simulate --proof` 可通过 Icarus 和独立指令语义分别验证原始 RTL。已完成实机采样的工程可额外使用 `--measured`，要求游戏证据和计划一致。

- `formal/rtl/manifest.json` 只列出一个金参考源文件 `behavioral_cpu.sv`。可以对照其中的 SHA-256 与原始输入。顶层证明不添加存储行为模型。
- `layout.json` 的三个实例均有 `inferred: true`，两个可写数组保持原始层级名。`macro-lvs.json` 记录实体接口、方块和存储状态对应。
- `macro.html` 可查看三块主单元、接口、走线和外围。`index.html` 可按 Y 层切片，查看两相回写时钟和独立采样级。游戏采样记录存在时才有实测波形。
- `formal/equivalence.json` 和 `formal/proof.smt2` 保存由原始 HDL 对实体提取图的证明。宏库中各主单元还有自己的独立验证，二者分别核对。

## 取指和数据通路

```systemverilog
logic [3:0] pc;
logic [7:0] rf [0:7];
logic [7:0] dmem [0:7];

wire [16:0] insn = CODE[pc * 17 +: 17];
wire [7:0] a = rf[insn[7:5]];
wire [7:0] b = rf[insn[4:2]];
wire [7:0] loaded = dmem[a[2:0]];
```

表中地址 0 占参数的最低 17 位，地址 15 占最高 17 位。地址顺序由位偏移决定，拼接常量时最高行写在最左。编译器对展开后的常量求值，因此参数覆盖和包含文件中的常量也会生效。

| RTL 对象 | 推断结果 | 实体存储与用途 |
|---|---|---|
| `CODE` | 16×17 掩模 ROM | 272 个常量位通过译码交叉点编码，无 Q、无时钟 |
| `rf` | 8×8 2R1W | 两个独立的源操作数，一个写地址，64 个 Q |
| `dmem` | 8×8 1RW | 读写共用地址，64 个 Q |
| `pc`、`led` | 外围寄存器 | 4 位程序计数器和 8 位灯，共 12 个 Q |

程序 ROM 的输出驱动两个寄存器读地址，寄存器堆输出再驱动数据 RAM 地址。写回数据由立即数、加法器或负载数据选择。对读取后回写的部分，后端单独插入 8 个临时采样位，并从方块连接和时序核对采样、保持及提交窗口。这 8 位不计入原始 RTL 的 140 个状态位。原始的 `rf[3][2]` 和 `dmem[6][7]` 等名称直接参与形式比较。

```python
from rededa import arrayinfer

design = arrayinfer.split(
    "examples/processor/behavioral_cpu.sv",
    "behavioral_cpu",
    allow_feedback=True,
    allow_dual=True,
    allow_two_reads=True,
    allow_rom=True,
)
assert design is not None
assert [(m.path, m.kind) for m in design.instances] == [
    ("CODE", "rom"), ("rf", "sram_2r1w"), ("dmem", "sram")
]
assert design.instances[0].words[0] == 0x10001
assert len(design.state_bits) == 140
```

这些 Python 开关默认关闭，调用方按后端能力选择。命令行的行为级推断已启用上述四项。关于可写存储端口和时序，请参阅[一般数组推断](arrayinfer.md)、[独立读写宏](dualport.md)和[双读单写寄存器堆](multiport.md)。

## 通用识别规则

### 打包的常量表

- 使用从零开始、按位号降序声明的整型 `parameter` 或 `localparam`。所有位必须已知。总位数必须是字宽的整数倍，至少两行，尺寸符合宏生成器限制。
- 支持 `TABLE[row * W +: W]`、`TABLE[W * row +: W]` 和单比特 `TABLE[row]`。字宽是二次幂时，也可用位宽足够的左移表达式。检查会保留 SystemVerilog 对运算结果位宽的规定，例如两位行号直接左移两位可能截断，不能据此替换成完整的四行 ROM。
- 非二次幂深度必须在读取前保护地址。例如五行、每行四位的表可写成 `row < 5 ? TABLE[row * 4 +: 4] : 4'ha`。编译器保留默认值，并按每个读取位置各自的执行条件检查越界。在逻辑上不能证明安全的读操作不会被当成有效 ROM 访问。
- 同一个常量表、同一个地址表达式的多次读取共用物理端口。不同的异步地址可复制只读矩阵，占用额外方块，不增加状态位。

### 组合 case 表

也支持以下按行号直接选择常量的组合逻辑。未单列的第 3 行取 `default` 的值。

```systemverilog
logic [5:0] decoded;
always_comb case (index)
    0: decoded = 6'h35;
    1: decoded = 6'h28;
    2: decoded = 6'h06;
    default: decoded = 6'h33;
endcase
always_ff @(posedge clk) q <= decoded;
```

只提取普通 `case` 中对同一个完整目标进行阻塞赋值的常量表。选择器需为无符号标量或向量，行标签从 0 连续排列、互不重复，至少有两个分支，显式标签覆盖至少一半地址。没有列全行号时需要明确的常量默认分支。枚举类型、通配匹配、时序 `case`、含变量的右值和多目标控制逻辑保持原有综合路径。

为避免将状态机的下一状态译码做成程序 ROM，识别器在链接后沿地址扇入追踪寄存器 Q。如果候选表的输出又驱动这些寄存器的 D，就把该表恢复成普通逻辑，再为其他存储体重新选择端口和验证。这个检查也覆盖通过组合线网别名传递的状态。显式打包的程序表可以正常驱动下一 PC。只有组合输出、没有时钟的独立 ROM 沿用原有 ROM 或组合逻辑流程。

## 验证记录

执行 `python -m pytest -q tests/test_rominfer.py` 可复核映射与拒绝条件。测试包括不规则字宽、参数覆盖、单比特表、同表多读、非二次幂保护、嵌套组合表、普通状态机和不支持的寻址。额外的错误注入测试在实体 ROM 的第 2 行翻转一位，独立验证会给出反例。

纯 RTL CPU 的测试按原始数组名比较 140 个下一状态位和 8 个输出。同时从汇编程序生成独立指令语义，为每个 PC 选取一组伪随机旧寄存器与数据 RAM 内容，并分别验证复位有效和无效两种情况。正式的逐位证明覆盖任意匹配的二值旧状态与输入，实机序列单独核对。

一次带环形时钟和外部引脚的构建为 143×190×132，水平面积 18,876，共 68,396 个方块，红石粉为零。三个主单元共核对 12,570 个方块、77 个宏引脚。整片有复位、手动时钟、运行开关和 8 个灯共 11 个实体触点。静态提取中三处提交脉冲源到达差为 0 RT，锁线到达差为 34 RT。两者测量位置不同。

从零状态开始，保持复位与手动时钟关闭，让板上振荡器执行。每 93 次上升沿完成一轮，第 6 拍首次点灯。正向显示 `01 02 04 08 10 20 40 80`，再反向显示 `7F 3F 1F 0F 07 03 01 00`。

该版 `run-trace.csv` 和 `bank-pulses.csv` 的实测记录覆盖两个完整循环，中途在第 93 拍后暂停再恢复。根据 `test.txt` 和 `layout.json` 的坐标还原顺序，与指令解释器逐拍比对，26,040 个 Q 读数和 1,488 个灯读数全部一致。记录包含 186 个根上升沿与 744 个实测脉冲，同段相邻上升沿相距 2,404 GT。每拍先采样，278 GT 后三个写回源同时上升，三者的上升和下降偏斜均为 0 GT。这里的证据只描述板上自运行时钟试验，首次放置、重载和冷读回由工程报告分别核对。
最终工程（本机 `build/v2/behavioral_cpu/closure.json`）另有两轮各 566 次手动采样和 34 次非零存储冷读回，整片状态为 CLOSED。[独立指令级复验](behavioral-check.md)覆盖自动和手动试验，并检查各存储行的写窗。
