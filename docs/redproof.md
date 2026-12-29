# RedProof · 从 RTL 参考模型到红石方块的可重放证明

RedProof 对每个可见输出和每个寄存器下一状态位检查完整的二值函数。参考模型从 RTL 重新求值，物理模型由方块提取器生成。两个模型只按名称共享数据输入与当前状态。编译出的版图必须通过全部端点比较，任何不确定结果都会阻止签核。

## 选择证明路径

| 选项 | 参考模型 | 求解、复核与证据 |
| --- | --- | --- |
| `--proof-engine yosys-z3` | Yosys 独立展开 | Z3，保留原有 `proof.smt2` 和旧版归档复核 |
| `--proof-engine redproof` | [独立参考解释器](../src/rededa/frontend/reference_rtl.py)，使用 Slang 解析与类型展开 | MineChip 自研布尔求解器、归结证明和独立检查器 |
| `--proof-engine redproof-native` | [自研语法与参考解释器](../src/rededa/frontend/reference_rtl_native.py) | 使用同一 RedProof 检查器，按独立的参考引擎标识和编译配方验证来源 |

使用新目录编译，避免触碰已有工程。默认流程选择 `redproof-native`。以下命令展示显式 Slang 参考与自研证明的对照组合，需要安装对照依赖。

~~~powershell
uv run minechip examples/full_adder.sv --offline --frontend slang --proof-engine redproof --out build/redproof-adder
uv run minechip signoff build/redproof-adder
uv run minechip cells --proof-engine redproof --cell RAIL_BUF --out build/redproof-cells
uv run minechip pdk --proof-engine redproof --out build/redproof-pdk
uv run minechip pdk --proof-engine redproof --out build/redproof-pdk --check
~~~

要同时选择自研逻辑综合前端和自研参考解析路径，可以执行以下命令。

~~~powershell
uv run minechip examples/full_adder.sv --frontend native --macro logic --proof-engine redproof-native --offline --out build/native-adder
uv run minechip pdk --proof-engine redproof-native --out build/native-pdk
uv run minechip pdk --proof-engine redproof-native --out build/native-pdk --check
~~~

选定引擎缺失、不支持某项语法、证明超时或证据不完整时，不会改用其他解析器或求解器。证明引擎只描述参考与证明路径。对全流程自主性还要核对主综合器、映射器、已导入的库和历史检查点。原生逻辑综合与原生参考求值共享[语法解析](../src/rededa/frontend/reference_rtl_parse.py)，分别实现端口绑定、过程执行和位级逻辑生成。两条路径都可能受到同一语法解析缺陷影响，因此仍应配合手工真值、外部独立对照与游戏实测。

已有库的 `--check` 自动识别存档证明。显式指定引擎会核对每个夹具和母版，发现不一致就拒绝复用。完整标准单元库使用独立子目录 `pdk/cells`，完整存储库使用 `memory-pdk`。单个宏和自定义库同样支持 `minechip macro` 与 `minechip masterbook` 的证明选项。重新生成不同引擎的库应使用新输出目录。

## 证明检查了什么

对于数据输入 I 和当前状态 Q，逐位构造输出或下一状态的不等式。

~~~text
bad_output_i(I,Q) = O_rtl[i] XOR O_blocks[i]
bad_state_j(I,Q)  = D_rtl[j] XOR D_blocks[j]
~~~

所有 I、Q 均可自由取值。只有每个不等式都不可满足，才返回 `PROVED`。对组合电路只比较输出。对单上升沿设计，在启动状态相同的前提下，由当前输出和下一状态相同可以归纳后续同步轨迹相同。存储宏的译码、保持和写回端点也在对应状态比较中。

物理图中，方向中继器、确定的电平转接和反相链常形成大量单输入节点。[证明器](../src/rededa/verify/redproof.py)以带符号引用吸收这些重复路径，把 AND、XOR、MUX 及其反相形式转为规范方程。只为每个不同的差异表达式建立其传递扇入子句。多个端点如果得到完全相同的表达式，可以共用一份证明。报告中的 `checked_bits` 记录全部端点，`distinct_goals` 记录实际独立求解的表达式数。

[自研求解器](../src/rededa/verify/redproof_solver.py)使用二元蕴含、双监视文字、冲突学习和回跳。当找到冲突时，记录原始冲突子句与依次使用的原因子句编号。重放只需重新生成相同的初始子句，逐步检查两个父子句恰有一个相反文字，消去该文字、合并剩余文字，最终得出空子句。检查器不需要执行求解器的搜索过程，也不信任归档写下的结论。求解器和检查器共享布尔编码规则，编码正确性另由逐门真值测试及小规模穷举核查。

若某个差异可满足，工具会用原始参考门和物理门逐个重算所有端点，给出输入、当前 Q、预期、实际值和影响路径。有未定义 X/Z 时，每次出现都建立独立自由变量。对于候选反例还须固定同一组 I、Q，再证明改变这些未知量不会改变任一参考端点。否则返回 `UNKNOWN`。可观察的四值时序和异步复位不在该证明模型内。

### 哪些输入会被拒绝

- 参考网表只接受位级方程。信号使用正整数编号，常量用字符串 `"0"`、`"1"`、`"x"` 和 `"z"`。零宽端口、额外复位脚、未建模的器件参数、残余过程和未展开存储都会阻止证明。隐藏别名上的已知寄存器初值同样需要检查。
- `always @*` 和 `always @(*)` 中的星号表示组合敏感性。它不替代时钟端口，不展开头文件通配符，也不会把 X/Z 当作任意匹配值。原生参考解释器支持与选择器等宽的静态二进制 `casez` 掩码，继续拒绝 `casex` 和会产生实际未知电平的值。
- 重放时，父子句中有互补文字、没有唯一归结主元、引用尚未产生的子句、缺少最后的空子句、漏掉 X/Z 稳定性证明或附带相互矛盾的证据都会失败。工程报告里增加一次手动采样，无法弥补这些缺口。

## 归档及复核

| 文件 | 内容 |
| --- | --- |
| `formal/rtl/manifest.json`、`formal/rtl/gold*.sv*` | 原始根文件、顺序、头文件关系、镜像依赖和摘要 |
| `formal/gold.recipe.json`、`formal/gold.json`、`formal/gold.assets.json` | 已选参考引擎的编译配方、顶层参数、位级参考网表和存储镜像清单 |
| `formal/redproof.trace` | 按端点排列的归结链与空子句，或者可重放的输入和状态见证 |
| `formal/redproof.json` | 物理图、参考逻辑、规范化差异电路、证据文件的摘要及检查统计 |
| `formal/equivalence.json` | 顶层结论、源文件绑定、证明范围和时间 |
| `formal/counterexample.json` | 确定反例的逐位轨迹，仅在找到二值反例时生成 |

原生证明的 `miter_sha256` 绑定规范化差异电路，`evidence_sha256` 绑定归结轨迹。二者不可互换。两种 RedProof 共享 `method=minechip_redproof_v1`，纯原生参考还绑定 `reference_engine=minechip-native` 和 `minechip/reference-rtl-native-1` 配方。归档签核在隔离目录重新组装源文件，检查头文件关系和镜像内容，按指定前端重建参考网表，再重放证明。使用 `verify --rtl` 会对已发布世界额外运行一次全新证明，并核对独立重建的目标。历史 Yosys/Z3 结果仍按其原证明格式检查。

重放会检查存储镜像清单与原始 RTL 归档是否一致，拒绝混入旧版 SMT 证明、反例或 Yosys 脚本的 RedProof 目录。存储母版的行为模型是独立生成的单一源文件。回检会逐字节比较母版模型、原始归档副本与送入参考解释器的副本，并核对编译单元次序和依赖清单。只更新外层目录摘要不能把另一套源码绑定到已有证明上。

也可以只对一份已解码的参考和物理图使用 Python 接口。

~~~python
from pathlib import Path
from rededa import redproof

root = Path("build/redproof-adder")
proof = redproof.prove(root / "formal/gold.json", root / "physical.json",
                       root / "separate-review", top="full_adder")
if proof["status"] == "PROVED":
    redproof.replay(root / "formal/gold.json", root / "physical.json",
                    root / "separate-review", top="full_adder")
~~~

这个直接入口只能证明给定网表与物理图的关系。要同时核对原始 RTL、方块、引脚和时间窗，使用完整签核流程。游戏中的毛刺、更新顺序、暂停恢复、存档重载与区块行为仍需[游戏内验证](verification-lab.md)。`LAYOUT_PROVED` 不包含实机结果。

## 大型逻辑锥的内部等价

[RTL 交叉检查](../src/rededa/verify/rtl_proof.py)可以在完整逻辑锥中先证明内部信号的等价关系，供写回网络等较大的目标复用。布尔模拟只提出候选。对两个内部量的等价必须分别证明两个方向的蕴含，消除局部假设后才能加入已证明的子句。失败的候选不能限制最终查询。切分搜索和普通搜索生成同一格式的归结记录，由同一个检查器从原始子句重放。

VexRiscv 布局前的 2,181 个端点形成 1,930 个不同目标。本次证据有 267,483 步归结。原设计与零初态专用电路之间另有[可达状态覆盖证明](phase-specialization.md)。

## 回归

~~~powershell
uv run python -m pytest -q -rs tests/test_redproof.py tests/test_redproof_flow.py tests/test_redproof_pdk.py
~~~

测试包括全部参考门与真值表的对照、随机小公式穷举、四十位输入单点错误、非零 Q 才出现的错误、X/Z、篡改后重算摘要、无外部求解器导入、库引擎不匹配、多文件头文件与归档重建。新求解器不依赖 Z3 或 PySAT。迁移期间的其他引擎、测试和部分旧版证据仍有各自依赖。
