# 两块能自主取指的 SERV 演示板

[板级 RTL](../examples/board/serv_board.sv) 把处理器、四字指令 ROM、总线应答、串行寄存器接口与 LED 端口连成闭环。上层只有 `clk` 和 `reset` 两个输入，输出为八盏 `led[7:0]` 和一盏 `beat`。每盏灯都直接观察一个寄存器位。取指成功时 beat 翻转。程序写入 LED 端口时更新八位灯值，其余时间保持。

使用 [SERV 原始 RTL](../examples/serv/rtl/serv_top.v) 的 W=1、WITH_CSR=0、PRE_REGISTER=1、RESET_STRATEGY="MINI" 配置。处理器取自 [olofk/serv 的固定提交](https://github.com/olofk/serv/tree/f200eb2ed7b69ac1c6b8eddd47654522aeee5ce8)，采用 [ISC 许可](../examples/serv/LICENSE)。生成器按[源文件清单](../examples/frontend/evidence/serv-source.json)校验全部 17 个上游文件。两种顶层共用未经修改的处理器 RTL。

## 启动和运行

在已核对所有 Q 为零的静止电路上，保持 reset 关闭，启用时钟即可。板上 started 寄存器在第一个时钟沿前为 0，使处理器先完成一次同步复位。首拍后 started 置 1，随后 CPU 自主请求第一条指令并点亮 beat。运行时将 reset 保持高电平跨越一个上升沿，再释放即可重新开始。MINI 复位只初始化必要的核心控制状态，启动轨迹要求初始 Q 全零。

边沿编号从 0 开始。以下为 Icarus 实测。表中 Q 数量是当前板级输出和下一状态可观察到的寄存器总数，未使用的寄存器会在前端移除。

| 顶层 | Q 位数 | 证明位数 | 首次写入所需拍数 | LED 变化对应的边沿编号 |
|---|---:|---:|---:|---|
| [serv_beacon](../examples/board/serv_beacon/summary.json) | 135 | 144 | 36 | 35 → A5，102 → 5A，169 → 3C，302 → A5，369 → 5A |
| [serv_counter](../examples/board/serv_counter/summary.json) | 200 | 209 | 70 | 69 → A5，236 → B6，403 → C7，570 → D8，737 → E9 |

### serv_beacon

[四字固件](../examples/board/serv_beacon/program.hex) 连续执行三条 SW，再用 JAL 回到第一条。它只用 x0，寄存器接口对每个地址返回零，写入忽略。LED 外设按 **写地址** 选图案。在 0x400 至 0x7ff 的显示窗口中，地址的第 9 至 2 位作为灯值。总线写数据始终为零。

| PC | 指令 | 效果 |
|---:|---|---|
| 0 | `sw x0,1684(x0)` | 写 0x694，灯为 A5 |
| 4 | `sw x0,1384(x0)` | 写 0x568，灯为 5A |
| 8 | `sw x0,1264(x0)` | 写 0x4F0，灯为 3C |
| 12 | `jal x0,-12` | PC 回到 0 |

### serv_counter

[四字固件](../examples/board/serv_counter/program.hex) 使用一个可读写的 32 位 x1。两个读端口在读授权时采样地址，每轮串行处理 32 个低位先行的数据位。每步先读最低位，再从高位移入写回位或原最低位。完整一轮后回到正常字序。除 x1 外，所有地址读出为零，写入忽略。

| PC | 指令 | 效果 |
|---:|---|---|
| 0 | `addi x1,x0,165` | x1 置为 0xA5 |
| 4 | `sw x1,256(x0)` | 外设接收完整 32 位写数据，低八位点灯 |
| 8 | `addi x1,x1,17` | 使用 CPU 算术单元对 x1 加 17 |
| 12 | `jal x0,-8` | PC 回到 4 |

第七笔写入时 x1 已从 0xFA 加到 0x10B，灯显示 0x0B。第八笔写入为 0x11C，灯显示 0x1C。对应进位由[回归测试](../tests/test_board.py)验证。

两板的 ROM 都用 PC[3:2] 选字，每 16 字节镜像。数据读返回零，没有通用 RAM、中断处理或完整的 32 项寄存器堆。它们适合运行所列固件。替换任意 RV32I 程序前应按所需外设和寄存器扩充实现。

## 重现验证

在 MineChip 根目录运行。需要项目 Python 依赖，以及 PATH 中的 Icarus Verilog、vvp 和 Yosys。

```powershell
python examples/board/generate.py --out build/board-proof
python examples/board/generate.py --top serv_counter --stores 8 --out build/board-carry
python examples/board/generate.py --top serv_counter --restart 115 --stores 3 --out build/board-restart
python -m pytest -q tests/test_board.py
```

1. [Icarus 记录器](../examples/board/bench.sv)在首个时钟沿前建立一次全零 Q 初态。此后测试台只能驱动 clk 和 reset。CPU 实际发出的指令请求、串行写回位、数据写事务、灯和所有 Q 都由探针读取。
2. [独立指令模型](../examples/board/generate.py)按照 ADDI、SW、JAL 语义和位串行周期核对每个总线事件，检查实际取指地址、机器码、x1 每个写回位、完整写数据、字节选择和灯值。测试覆盖取指、串行位、写地址、写数据故障。
3. 对每拍记录的全体 Q 和 reset，使用 Slang 前端图计算下一状态并与 Icarus 逐位核对。另用 Yosys 独立读取上游 RTL 和板级封装，交给 Z3 比对任意相同二值初态下的全部输出和下一状态。两版结果均为 PROVED。
4. [原始证明包](../examples/board/board-proofs.zip)含 Icarus 日志、探针、固件、Slang 图、Yosys 参考、SMT 证明和 SERV 许可。这些结果用于验证 RTL 和前端。游戏内的摆放、电气连通、时钟偏差及实际运行需另行验收。

## 接入编译与时钟验收

```python
import json
from examples.board.generate import HERE, sources, oscillator
from rededa.rtl import read_design

top = "serv_counter"
graph = read_design(sources(), top)
table = HERE / top
rows = json.loads((table / "edges.json").read_text())
info = json.loads((table / "summary.json").read_text())
checks = oscillator(rows[:70], info, graph.state_bits, graph.outputs)
assert checks[-1]["out"] == "101001010"
```

- [Beacon 的逐拍轨迹](../examples/board/serv_beacon/edges.json)和[Counter 的逐拍轨迹](../examples/board/serv_counter/edges.json)可由 `patterns.Oracle.generate` 通过各自目录导入。手动时钟测试每拍分成低电平准备、高电平采样、低电平保持三步。其余总线完全留在板内。
- [Beacon 自动时钟期望](../examples/board/serv_beacon/expected.json)与[Counter 自动时钟期望](../examples/board/serv_counter/expected.json)可用作[实机振荡器验收](verification-lab.md)的 expected 数组。位序由同目录 summary.json 的 q_order 和 output_order 指定。灯串先列 led[0] 到 led[7]，最后一位为 beat。若实体探针次序有变化，向 oscillator 传入实际 Q 和灯名次序。
- 从全零 Q 直接开振荡器时使用 `--power-on`，手动 CLK 和 reset 都保持低。若使用独立手动同步复位沿，则该沿已经完成记录的第 0 拍，应将第 0 拍的 Q 用作 resetQ，自动段从第 1 拍开始。
## 三种回送实现

serv_compact（本机 `build/v2/serv_compact/index.html`）、serv_hybrid（本机 `build/v2/serv_hybrid/index.html`）、serv_wall（本机 `build/v2/serv_wall/index.html`） 使用相同的核心、板卡和固件。它们分别保留全部 200 条侦测器列、只把 37 条关键回送改为墙柱、改用 200 条墙柱。见[逐拍比较与启动位置](wallgrid.md)。
