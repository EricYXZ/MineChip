# RTL 与红石电路的形式等价检查

[验证器](../src/rededa/verify/formal.py) 比较两条独立路径。第一条默认把原始 SystemVerilog 交给[原生参考解释器](reference-rtl.md)，重新展开层次、过程块和存储器。第二条从红石方块的类型、支撑和朝向提取有向逻辑图。验证器只接收该图和端口对应关系。原生综合器的布尔图、门选择和布线标签都不参与参考电路的生成。

## 判定范围

每个输入位和寄存器当前值都是独立的布尔变量。两边共享同一组变量。令 I 为数据输入，Q 为当前状态，O 为可见输出，D 为下一状态。求解器寻找让下式成立的任意 I 和 Q。

```text
bad(I,Q) = OR_i (O_rtl[i](I,Q) XOR O_redstone[i](I,Q))
         OR OR_j (D_rtl[j](I,Q) XOR D_redstone[j](I,Q))
```

组合电路只比较 O。同步时序电路还比较每一个 D 位，包括外部无法直接观察的内部寄存器。若不存在反例，且起始状态相同，每一步输出和下一状态相同，由归纳可知后续任意长度的同步轨迹都相同。这里甚至检查从指定上电状态无法到达的 Q。找到这类反例说明严格的全状态对应失败，未必能从玩家的复位序列复现。

[流水线与重定时](pipeline.md)另外使用独立初态、逐拍变化的符号输入，验证原电路与物理实现间的固定拍数延迟。

如果源代码声明[常量初值](rtl.md)，原生综合和参考前端分别求值。物理提取沿回传路径检查从锁存器和铜灯，核对每个显式初值。RedProof 记录 `initial_state` 并在重放时重新比对。`formal/equivalence.json` 只列出 RTL 显式指定的位，`layout.json` 的 `idle_state` 包含其余默认置零的出厂位。该检查不收窄下一状态证明中的任意 Q。

比较采用稳定的二值逻辑、单上升沿时钟、寄存器位一一对应的模型。它不会证明物理时钟无偏斜、火把不会熄灭、所有输入切换均无毛刺、存档初态一致或区块边界行为正确。这些性质需要额外的时序、布线规则与游戏复测。检查结果还依赖于物理提取器是否正确刻画实际方块。给验证器传入综合图只能核对综合结果，只有传入从实际方块提取的图才覆盖物理实现。

| 结果 | 意义 | 如何处理 |
| --- | --- | --- |
| PROVED | 所有比较分组均为 UNSAT | 在上述假设下通过逻辑检查 |
| COUNTEREXAMPLE | 找到确定的二值反例 | 查看输入、当前状态、错误端点与物理位置 |
| UNKNOWN | 超时、工具缺失、数据不完整或超出模型范围 | 停止签核，先检查报告中的 reason |

默认使用 [RedProof](redproof.md) 检查可观测端点，并保留可独立重放的归结记录。旧版 Yosys/Z3 对照流程默认每组比较 8 个端点。已证分组只向后续求解添加逻辑上已成立的结论，全部分组共用一个求解时间预算。设置 partition_bits=0 可改用单个完整查询。导出的 proof.smt2 始终包含完整的不等条件，不依赖分组顺序或缓存引理。它是可独立重放的求解问题，未提供机器可校验的 UNSAT 推导证书。

## 从游戏记录回到原始 RTL

[模板重放器](../benchmarks/studio/replay.py)用 Icarus Verilog 直接运行默认模板的原始编译单元。它从游戏记录取出实测的开关序列，检查 RTL 能否逐行给出同样的灯值和内部状态。测试台不读综合器的门图或方块提取后的布尔表达式。CSV 里的期望值也不送入仿真。因此，同时改错一条记录的期望值和实测值仍会被发现。

1. 读取 `formal/rtl/manifest.json`，按原顺序还原源文件和存储模型。核对原始字节、带长度的 RTL 摘要、证明和世界 ZIP。把顶层输入、输出与物理顺序按位名绑定，总线按下标接线。内部状态按实际层次路径读取。
2. 分别启动两次手动仿真。每次只在上电时把 Q 初始化成干净存档的全零状态。第二轮末尾继续驱动存储冷读输入，保留刚写入的内容。每个样本都对照客户端的 `observed` 和 `observed_q`，发现 X、Z 或差异时报告第一处出错的端口和样本编号。
3. 有板载时钟的模板另开一次仿真。如果原测试含同步复位前导，先给对应引脚一个复位时钟。接着根据记录逐沿产生高、低脉冲。关钟恢复时保留状态。每个样本只比较稳定后的逻辑值，物理脉宽、游戏刻、反馈与暂停保持由其他签核步骤检查。

在完整工程目录执行下列命令。需要本机的 `iverilog` 和 `vvp`。仅重放例程库中可信、默认参数、无外部头文件或存储镜像的模板。只查看结果可打开逐片数据及摘要（本机 `build/template-validation/rtl-replay.json`）。

```powershell
python -m benchmarks.studio.replay --only micro8 march_bist
python -m benchmarks.studio.replay
python -m pytest -q tests/test_template_replay.py tests/test_source_binding.py
```

全库共有 17,336 个采样点，包含两次独立手动加载的 15,404 组、自动时钟的 1,202 个上升沿和 730 次保持读数。保持读数包括 680 个冷读样本、独立 SRAM 的 48 个字和两次收尾读数。110,804 个灯位与 1,559,648 个状态位全部一致。这个结果适用于所记录的运行序列。任意输入和状态下的逻辑等价由本页前面的形式查询负责。

第一次建立新的完整批次报告时用 `python -m benchmarks.studio.replay --write`。打包器发现此文件时会重新运行全部仿真并核对结果。仅发布未做 Icarus 复验的自有批次时，可以不生成这个补充报告。

## 复现 Yosys/Z3 对照实验

请在 MineChip 根目录运行。需要本机可调用的 Yosys 和 Python 包 z3-solver。接口允许提供有序的 RTL 文件列表、整数参数、包含目录和预定义宏。原始模块端口按位名匹配，位名区分大小写。

使用 `$readmemh` 或 `$readmemb` 时，源工程必须包含其显式引用的相对镜像。镜像放在引用文件同级或子目录，且必须位于显式传入的 RTL 源目录树内。文件名使用字面字符串和正斜杠，扩展名限 .hex、.mem、.memh、.memb。单文件上限为 4 MiB，总计上限为 16 MiB。镜像内容计入 `rtl_sha256`。参数、宏与位级编译结果应结合 gold.ys 和 `reference_json_sha256` 一同核对。可参考[掩模 ROM 示例](rom.md)。

```python
from pathlib import Path
import json
from rededa.formal import prove

physical = json.loads(Path("physical.json").read_text(encoding="utf8"))
result = prove(Path("examples/full_adder.sv"), "full_adder", physical,
               Path("build/check"), timeout_ms=60_000)
if result["status"] != "PROVED":
    raise RuntimeError(result.get("reason", result.get("counterexample")))
```

对于单文件的默认参数设计，也可以用命令行。

```powershell
python -m rededa.formal examples/full_adder.sv physical.json --out build/check --proof-engine yosys-z3
python -c "import z3; s=z3.Solver(); s.from_file('build/check/proof.smt2'); print(s.check())"
python -m pytest -q tests/test_formal.py
```

命令行退出码 0 表示已证，1 表示反例，2 表示未能判定。物理图文件是外部提取器生成的逻辑网络，不能直接用 layout.json 中的方块列表替代。

### 物理接口

下面给出一个与门对应的最小合法图。节点编号为正整数，JSON 对象的数字键会被还原成整数。负号表示该边反相，常量使用显式 TRUE 或 FALSE 节点。

```json
{
  "inputs": {"a": 1, "b": 2},
  "outputs": {"y": 3},
  "state": {},
  "next": {},
  "clock": null,
  "nodes": {"1": ["IN", []], "2": ["IN", []], "3": ["AND", [1, 2]]},
  "positions": {"3": [4, 66, -2]}
}
```

- IN 和 STATE 节点各自绑定唯一端点。inputs 不含时钟。state、next 用同一组键分别提供 Q、D。总线采用 a[0] 等原始下标，内部状态保留单元层次，如 u0.acc[3] 和 mem[2][5]。
- BUF、NOT 使用一个输入，AND、OR、XOR、NAND、NOR、XNOR 接受一个或多个输入。MUX 的引脚次序为 A、B、S，S 为真时选择 B。
- 若 Yosys 给匿名 generate 多插入了 genblkN 路径段，优先比较完整路径，否则只接受去掉这些路径段后能唯一定位的寄存器，并把映射写入 state_aliases。缺位、重名歧义、多个物理状态对应同一个 RTL 位都会被拒绝。
- 二值投影可能遇到存储器写使能之类的内部 X。每个未定义出现都独立符号化。只要所有取值都不影响结果，检查仍可通过。如果某个反例在相同输入与状态下改变 X 的值会改变参考输出或 D，判定为 UNKNOWN。该检查不模拟 Verilog 的四值时序语义。
- 不允许组合环路、悬空驱动、异步复位、多时钟、时钟当数据、锁存器或含运行时初始化的寄存器。显式选择的旧版 Yosys 对照流程不支持寄存器初值，无法读取的 SystemVerilog 语法也会导致 UNKNOWN。

### 证据文件

| 文件 | 内容 |
| --- | --- |
| gold.sv、gold_*.sv、gold_*.svh、gold.ys、gold.log、gold.json | 本次参考电路的源文件副本、展开脚本、工具日志与参考位级网表 |
| gold.assets.json、gold_mem_* | 本次明确引用的相对镜像、字节数、哈希与按内容命名的副本。重放脚本时应保留这些文件 |
| equivalence.json | 结论、工具版本、假设、摘要、符号变量数、检查端点数和分组耗时 |
| proof.smt2 | 带端点注释的全量不等式，UNSAT 为等价，SAT 需结合 X/Z 检查 |
| counterexample.json | 反例的输入与状态、两边读数、每个错误端点和按实际模型值回溯的输入锥 |
| counterexample.smt2 | 已固定反例输入和状态的重放查询 |

回溯最多展示 192 个物理节点。对于值为真的或门只跟踪为真的输入，对于值为假的与门只跟踪为假的输入。位置来自可选的 positions 字典。这些轨迹能帮助定位受影响的电路，不能单凭某个坐标认定故障源。

[回归用例](../tests/test_formal.py) 包括 64 位手工行波加法器与字级加法的等价性、仅在 2 的 40 次方种输入中的一种出错的电路、非零状态才能暴露的反馈故障、分层寄存器、存储器、别名、常量位、无效时钟和异常路径。
