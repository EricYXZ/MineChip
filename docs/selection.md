# 让红石的布线成本参与综合选择

`--mapper select` 从同一份 RTL 生成至多五种不同的 AND、NAND 和显式反相器网络。它们进同一个 Weave 布局器，按**实际方块的面积、体积、方块数、活跃器件数与路径延时**选优。映射在 Python 里直接操作 Slang 展开后的带符号逻辑图，不调用 Yosys 或 ABC。最后的等价证明仍用独立的 Yosys 金网表。

## 使用

在 MineChip 根目录执行下面的命令。输出目录须为空或未使用。加 `--offline` 可以在生成版图、提取电路、证明和产生查看器后停下，整个过程不用启动客户端。

```powershell
python -m minechip examples/full_adder.sv --mapper select --objective balanced --offline --out build/select_adder
python -m minechip examples/add4.sv --mapper select --objective compact --offline --out build/select_compact
```

查看 `report.json` 的 `core.mapper`、`core.schedule` 和 `formal.status`。本次第一条命令选出 `select-outer` 加晚排程，版图为 12 × 26 × 5，共 222 个方块，面积 60，提取延时 28 RT，等价证明为 `PROVED`。优先压缩体积用 `compact`，关心关键路径用 `speed`。`quiet` 主要惩罚活跃器件计数，不能据此推断服务器耗时或每拍方块更新数。

命令行的 `auto` 在部分规模和搜索强度下还会保留原有映射策略。`select` 只对新候选做布局。限制候选数可以省去部分物理搜索时间。调小 `limit` 仍会生成逻辑候选，静态排序靠前的结构也可能在实体走线上输给其他候选。

```python
from pathlib import Path
from rededa import fabric, rtl, selection

g = rtl.read_design(Path("examples/add4.sv"), "add4", adder="auto")
choices = selection.candidates(g, fanin=6, limit=5, objective="balanced")
for name, circuit in choices.items():
    plan = fabric.plan(circuit, late=True)
    print(name, len(circuit.gates), plan.depth, selection.estimate(circuit))
    assert selection.cover(g, name, fanin=6) == circuit
```

`selection.cover(g, "select")` 返回静态排序第一名。指定 `select-…` 的具体名称可以从相同图复建该方案。输入图保持原状，返回值保留外部输入、时钟、Q、D 及输出的名字和顺序。重复使用同一信号的 D 脚仍有各自的物理出口。支持扇入 2 到 8，本轮 PDK 采用 6。

## 结构重写

1. **归一化**。小图用完整真值向量识别相同或相反函数，也会把可以由两路原始输入直接表示的函数缩回两输入逻辑。超过 17 个自由输入位，或单相真值向量的原始位数超过 64 Mibit，就只做结构归一化。Q 与普通输入一样都是自由变量，算法不依赖程序复位后可能到达的状态。归一化还能把两条选择分支中的相同 XOR 项提到选择器外。
2. **进位与极性**。检测同一对操作数产生的奇偶校验与进位。若进位已经有 `a & b`，则 `(a & b) | (c & (a ^ b))` 中的传播项可改用 `a | b`，两位同时为 1 的情形已由前一项覆盖。另一种方案对同时到达的三路原始信号重排 XOR 配对，改变中间线的扇出、极性和落点。
3. **跨输出共享**。对输出和寄存器 D 输入做有界积之和展开。每个子式最多保留 12 个积项、每项 10 个因子、展开 16 层，超过边界便保留原节点。相邻项合并后，贪心抽取被多路重复使用的因子对。若完整真值向量证实某个输出等于其余输出或和的反相，可以删去代价较高的独立锥，再用其余输出导出它。该检查绝不根据输出名或抽样推断。
4. **按扇出可观测性重综合**。对 AND 和 NAND 的某个输入，只有同一门的其他输入全为 1 时，它才影响输出。对各个直接使用者的敏感条件求并集，顶层出口和 D 始终可观测。以逆层序检查节点，从更早层选取若干信号，使它们在所有需要为 1 的赋值上都为 1，同时覆盖需要为 0 的赋值。搜索最多保留 24 个候选信号与 6 个部分组合。候选必须完全通过当前可观测域的真值检查，截断搜索只能少找到改写机会。
5. **大电路局部化**。自由位超过 14 或物理门超过 320 时，每次至多展开 16 个相邻门，窗口边界至多 9 个自由信号。切口信号相互独立，无法取得的敏感条件按允许传播处理，宁可扩大需要检查的范围。特别深的乘积图采用按拓扑次序绑定的后备路径。规模超过 2,048 个 RTL 节点时，自动候选跳过旧的 cut 动态规划。
6. **按结构去重并静态排序**。用每个门的极性与无序输入结构为 DAG 编号，避免同一拓扑重复占用预算。排序近似量包含早排程中每层同时存活的信号数、直通中继数、同层扇出峰值、层数和引脚数。正式选优仍由几何展开、布线、提取、端子检查与真实物理分数决定。

## 固定工艺对照

在 [原比较协议](mapping.md) 的八个组合设计上重新执行三组综合。原生组在调用对照工具之前就已固定五种结构。ABC simple 同样有五种结构，另有 ABC 二输入组两种结构。每种均尝试早、晚两种排程及相同的三个物理方案，使用 `weave26.json`、外露引脚、种子 17、classic 路由、350 次迭代和 expand 修复。每例原生 30 个名义候选，ABC simple 30 个，逐例取两个 ABC 组中的较优者则共有 42 个候选。搜索预算按物理方案数比较，未限制各算法内部的逻辑搜索时间。

共 576 个名义候选，441 个不同的物理计划。重复计划复用已经完成的布线与提取。24 个分组优胜者都重新生成了方块，经过无标签电路提取、引脚检查和独立 RTL 等价证明，全部为零红石粉且 `PROVED`。其他候选没有逐个做 SMT 证明。表中尺寸和延迟取自真实方块版图的静态提取。本次实验没有运行游戏。

| 设计 | 原生获选方案 | 原生 balanced | ABC 优选 | 变化 | 原生体积 / ABC 体积 | 原生 RT / ABC RT |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| full_adder | select-outer | 157.04 | 157.04 | 持平 | 1,560 / 1,560 | 28 / 28 |
| add2 | select-unate | 305.70 | 343.32 | −10.96% | 3,672 / 5,130 | 38 / 39 |
| add4 | select-parity | 592.32 | 642.22 | −7.77% | 9,350 / 10,098 | 58 / 66 |
| alu | select-guard | 478.08 | 490.43 | −2.52% | 7,106 / 8,398 | 46 / 42 |
| mux8 | select-kernel-care | 430.73 | 452.12 | −4.73% | 6,422 / 8,398 | 38 / 42 |
| compare4 | select-exclusive | 419.93 | 431.74 | −2.74% | 6,358 / 6,358 | 39 / 42 |
| prefix8 | select-cut | 851.81 | 940.77 | −9.46% | 14,858 / 21,114 | 53 / 63 |
| decode3x8 | select-kernel | 282.88 | 282.88 | 持平 | 3,630 / 3,630 | 25 / 25 |

相对于**逐例 ABC 优选**，原生平衡分数 6 胜 2 平，逐例比值的几何均值低 **4.85%**。面积低 3.43%，体积低 13.91%，延迟低 5.01%。方块数高 3.19%，活跃器件数高 2.40%。与同等候选预算的 **ABC simple** 比，平衡分数低 7.60%，体积低 16.85%，方块数低 0.70%。

分数只在同一个设计内部有直接可比性，权重沿用原协议。ALU 的面积由 247 降至 209，但多用了 72 个方块并且慢 4 RT。八选一的体积减少，面积却从 221 增大到 247。八个例子参与过开发与调试，不能据此声称在未见工作负载上有同样收益。固定实验统一重编号和网格范围，常规 CLI 还会使用其他布线设置。

## 复核

[逐项测量](../benchmarks/selection/data/results.csv) · [工具版本与几何均值](../benchmarks/selection/data/summary.json) · [全部搜索记录与优胜者证据](../benchmarks/selection/data/evidence.zip)

```powershell
python -m benchmarks.selection.run
python -m benchmarks.selection.run --reprove
python -m benchmarks.selection.run --run build/selection_rerun
python -m pytest -q tests/test_selection.py
```

默认复核检查归档和输入摘要、全部优胜版图的物理提取、端子、几何指标和已保存的 SMT 查询，并重建原生候选与获选门网表。`--reprove` 还会从 RTL 重新生成 24 份证明。`--run` 用新目录完整重跑三组综合和布局，须有 Yosys + ABC、Z3 及项目的 C++ 网格路由编译环境。

测试还对八个组合设计的所有原生候选做逐赋值差分，包括前缀进位子集的 131,072 个输入组合。32 位、64 位算术和单个深逻辑锥另做差分。闭环 SERV 计数板的静态首选在布局前经独立 Yosys 与 Z3 对 200 个下一状态位和 9 个输出位作全称证明。这项检查验证时序逻辑关系，不能替代该板的物理签核与实机测试。
