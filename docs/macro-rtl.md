# 从 SystemVerilog 顶层切出存储宏

[macro_rtl.py](../src/rededa/frontend/macro_rtl.py) 使用 Slang 展开层次、参数、生成块和端口连接，保留存储宏实例边界。外围逻辑沿用自研前端，输出普通 `rededa.rtl.Graph`。同一份设计可作为整体组合图交给物理装配器，也可按异步读地址的依赖关系逐层执行。

## 最小用法

以下示例在 MineChip 根目录执行。

```python
from pathlib import Path
from rededa.macro_rtl import split

rtl = Path("examples/macros/rtl")
d = split(rtl / "banked_sram.sv", "banked_sram", [])
assert d.clock == "bus_clk"
assert len(d.state_bits) == 64
assert d.instances[1].state["mem[7][3]"] == "bank1.mem[7][3]"
assert d.islands[0].reads == ["bank0", "bank1"]
assert d.islands[1].graph.outputs.keys() == set(d.outputs)
```

`split(paths, top, macros, *, parameters=None, include_dirs=(), defines=(), allow_registers=False)` 接收一个源文件或有序文件列表。paths 只包含用户顶层和外围逻辑文件。黑盒声明由前端生成。为独立仿真和证明生成的行为模型应单独交给 Icarus 或 Yosys。把行为模型和同名黑盒放进同一次编译容易导致定义冲突。

命名宏由字典列表描述。每项至少给出 module、kind、depth、width。kind 为 rom 或 sram。可额外提供 inputs、outputs 的逐位引脚名以核对位序。非二次幂深度合法。深度至少为 2，宽度至少为 1，地址宽度等于 `(depth-1).bit_length()`。保留地址码读零，写入忽略。

```python
import json
catalog = json.loads((rtl / "rom_to_ram.json").read_text())
soc = split(rtl / "rom_to_ram.sv", "rom_to_ram", catalog)
assert soc.clock == "sysclk"
assert [m.path for m in soc.instances] == ["lut", "scratch"]
assert len(soc.instances[1].state) == 13 * 7
```

具名 ROM 的内容保存在[宏描述](../examples/macros/rtl/rom_to_ram.json)中，由模型和物理宏生成器读取。调用 `blackboxes(macros)` 可生成供 Yosys 读取的无行为声明。实际运行和等价性验证要使用完整行为模型。

## 单文件内嵌宏

前端默认提供两个参数化模块，缺省 DEPTH=16、WIDTH=8。可以在同一个源文件中用不同规格多次实例化。

```systemverilog
wire [3:0] data;
rededa_rom #(.DEPTH(5), .WIDTH(4), .INIT(20'hc3941)) lut(
    .addr(select ^ 3'b001), .data(data)
);
assign value = data ^ {4{invert}};
```

- `rededa_rom` 端口为 addr 和 data。INIT 是 DEPTH × WIDTH 位的常量，缺省全零。低 WIDTH 位对应地址 0，例中依次为 1、4、9、3、12，地址 5 至 7 读零。Slang 展开后若包含 X/Z，前端报告出错实例。每个实例单独记录 `.words`，同名模块的不同初始化内容不会相互覆盖。
- `rededa_sram` 端口为 clk、we、addr、din、dout。读出是异步的，写入在 clk 上升沿发生。所有实例必须共用同一个外部单比特时钟。允许经过外围模块端口和导线别名，拒绝门控、反相、时钟作为数据和多时钟域。外围触发器需要显式启用 allow_registers。
- 宏的 SRAM 行按 `mem[0][0]` 到 `mem[0][W-1]` 排列，然后进入下一行。单比特总线省略位下标，因此单比特字只保留行标 `mem[行]`。顶层状态键保留完整实例路径，例如 `lanes[2].cell_i.ram.mem[4][1]`。

## 返回数据与调度

| 字段 | 含义 |
|---|---|
| d.inputs / d.outputs | 顶层数据输入和输出名列表，LSB 优先。时钟单独保存在 d.clock。 |
| d.instances | 每项包含 path、module、kind、depth、width、inputs、outputs、state、clock、words。 |
| m.inputs / m.outputs / m.state | 从宏内位名映射到完整的层次键，例如 addr[2] → bank1.addr[2]。时钟独立于 inputs。 |
| m.addr | 本实例的全局地址位键，最低位在前。 |
| m.words | 参数化 ROM 的逐地址整数元组。其他宏为未填充的空元组。 |
| d.registers | 启用外围寄存器时，包含真实层次位名 → (虚拟 Q 输入键, 虚拟 D 输出键)，例如 step[0] → ($Q.step[0], $D.step[0])。 |
| d.state_bits | 按宏实例顺序、行顺序和字内位序排列，最后追加外围寄存器的真实 Q 位名。 |
| d.graph | 纯组合图。输入依次为外部输入、各宏读数据和外围 Q。输出依次为顶层输出、各宏非时钟输入和外围 D。保留正负文字、常量、共用逻辑及直接接线。 |
| d.islands | 每层的 level、graph、reads、sources。sources 标明该层输入来自哪个宏或外围寄存器，外部输入为 None。 |

每个图节点用位集合记录哪些宏输出能到达它。调度器只对各宏的地址依赖进行拓扑排序。某一层先计算其组合图，再对 reads 中列出的宏执行异步读取，所得数据供后继层使用。不同层之间只传递原始顶层输入和宏读数据。层内共享逻辑节点，跨层的公共表达式可分别出现在对应子图中，完整 d.graph 仍保持全局共享。

反馈到 DIN 或 WE 可以用当前 Q 计算下一拍写入值。若反馈到自身读地址，或多个宏的地址互相依赖，前端会列出循环路径并拒绝。实际装配仍须检查时钟脉冲、锁存窗口与保持时间，能在 RTL 上分层执行并不保证物理时序满足。

以[间接寻址](../examples/macros/rtl/indirect.sv)为例，第 0 层得到指针表地址并读取 pointers，第 1 层用指针得到数据表地址并读取 values，第 2 层计算最终灯值。若一个上升沿同时写两张表，数据表写入沿前的旧指针位置。新指针在沿后立即影响异步读出。

## 示例与外部工作负载

| 示例 | 验证内容 | Q 位数 | 主序列 | 上升沿 | 留存复读 |
|---|---|---:|---:|---:|---:|
| [banked_sram](../examples/macros/rtl/banked_sram.sv) | 两块 8×4 的写译码与读选择 | 64 | [281](../examples/macros/traces/banked_sram.csv) | 72 | [17](../examples/macros/traces/banked_sram.readback.csv) |
| [rom_to_ram](../examples/macros/rtl/rom_to_ram.sv) | 13×7 ROM、13×7 SRAM、双向 XOR 掩码 | 91 | [311](../examples/macros/traces/rom_to_ram.csv) | 81 | [17](../examples/macros/traces/rom_to_ram.readback.csv) |
| [generated_banks](../examples/macros/rtl/generated_banks.sv) | 4 路 generate，每路 5×3，覆盖保留地址码 | 60 | [531](../examples/macros/traces/generated_banks.csv) | 134 | [33](../examples/macros/traces/generated_banks.readback.csv) |
| [indirect](../examples/macros/rtl/indirect.sv) | 4×3 指针表与 7×5 数据表的间接寻址 | 47 | [203](../examples/macros/traces/indirect.csv) | 58 | [5](../examples/macros/traces/indirect.readback.csv) |

另有两份完全从单文件生成声明的示例。[inline_lookup](../examples/macros/rtl/inline_lookup.sv) 在 ROM 前后加入地址异或和输出反相。[inline_memory](../examples/macros/rtl/inline_memory.sv) 同时使用 5×4、3×2 两块独立 INIT ROM 和一块 4×4 SRAM。

## 带外围寄存器的顺序控制器

[memory_engine](../examples/macros/rtl/memory_engine.sv) 使用八字 ROM、八字 SRAM、四位 step 和四位 led，只有 clk 和 reset 两个输入。`split(rtl / "memory_engine.sv", "memory_engine", [], allow_registers=True)` 产生 32 个存储状态位和 8 个外围状态位。所有寄存器使用同一上升沿。前八拍将 ROM 内容依次写入 SRAM 并点灯，后八拍保持写使能为低，读取对应存储字并显示反码。每十六拍循环。同步复位只清除外围状态，抑制存储写入。

[独立仿真](../examples/macros/engine_trace.py) 在首次时钟沿前一次性指定全部 Q 为零，随后 48 拍只拨动时钟，reset 一直保持低。可核对[逐拍灯与状态](../examples/macros/traces/memory_engine.edges.csv)、[振荡器期望](../examples/macros/traces/memory_engine.expected.json)和[外部开关记录](../examples/macros/traces/memory_engine.csv)。共 24 次有效写和 24 次只读。[寄存器回归](../tests/test_macro_registers.py) 把 8 个外围 D/Q 端重新连接到存储读写图，与完整模型比较 40 个下一状态位和 4 个输出位，另测运行中同步复位后存储保持。

[工作负载生成器](../examples/macros/qualify.py) 先用独立 Python 字模型产生预期值，再由 Icarus 编译完整行为模型和原始顶层。仿真器仅通过外部开关执行清零预热，然后逐拍读取所有输出和全部 Q。四例合计 1,326 个主序列样本、72 个只读样本。直接寻址序列包含全地址写、邻行保护、时钟保持高电平时切换外部数据与地址、关闭写使能时送入脉冲、覆盖写、逐位激励和非零留存。非法地址和 XOR 掩码在对应样例中单独检查。

每条 CSV 都包含 drive、expected、expected_q、phase。drive 先按 d.inputs 排列，再追加 d.clock。expected 和 expected_q 分别按 d.outputs 和 d.state_bits 排列。主序列和只读复验都以拉杆全零结束。复读期间时钟、所有写使能始终为零。间接寻址的四个外部槽只能读取留存指针指向的行，其余行仍通过完整 Q 探针核验。

同名 JSON 记录位序、初末状态、保留字和文件摘要，evidence.zip 保留完整仿真源、引脚驱动和原始输出。本目录的 Icarus 复读是一次连续运行。游戏存档的跨进程保持需要另行加载原世界副本并比对同一复读序列。

## 复现

```powershell
python examples/macros/qualify.py --out build/macro-traces
python examples/macros/engine_trace.py --out build/macro-traces
python -m pytest -q tests/test_macro_rtl.py tests/test_macro_programs.py tests/test_macro_registers.py
```

[切分测试](../tests/test_macro_rtl.py) 将逻辑岛重新接上独立的逐行读写模型，与 Yosys 读取完整原始 RTL 后得到的电路做 Z3 全状态等价证明。四例均为 PROVED。故意把第二个 bank 的 WE 接成第一个 bank 的 WE 会产生下一状态反例。[程序测试](../tests/test_macro_programs.py) 重新执行全部 CSV，核对 Icarus 原始记录和逻辑岛逐层读写结果，并检查多尺寸 INIT、非法 X/Z 和同一模块内不同 ROM 内容的隔离。
