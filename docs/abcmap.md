# 可选的本地 Yosys / ABC 映射

默认的 `auto` 和 `select` 使用原生综合。`--mapper portfolio` 会额外调用本机 Yosys 与 Berkeley ABC，为同一份设计生成第三方候选。Weave 把这些候选与原生候选交给共同的布局、布线、端子和物理提取流程，再按实际版图选择。即使最后选到原生方案，启用此开关的搜索也使用了 ABC。最终的 RTL 等价证明依然独立运行。

## 运行

安装项目所需的 Slang、Z3 和路由工具，并确保本地 `yosys` 命令能调用 ABC。在 MineChip 根目录使用新输出目录。以下命令只进行离线编译与证明。

```powershell
python -m minechip examples/alu.sv --mapper portfolio --topology grid --router classic --effort fast --offline --out build/portfolio_alu
python -m minechip examples/alu.sv --floorplan build/portfolio_alu/route.json --offline --out build/portfolio_replay
```

第一条命令限制为网格布局，便于演示 `route.json` 复放。常规搜索也可以不指定 `--topology`。快速模式按静态估算缩减进入物理搜索的候选数量。希望比较更多拓扑时使用 `--effort normal` 或 `--effort high`。较大网表会缩减候选，避免全部大型结构都走一遍布局。

- `report.json` 中的 `engine` 标明最终获选的来源，`core.mapper` 是实际配方名，`formal.status` 是独立证明结果。
- `candidates.json` 记录物理尝试及被拒理由。相同计划可以去重，静态筛掉的方案也不一定出现在这里。
- `abcmap/manifest.json` 记录映射时的工具版本、输入与状态对应、扇入、各配方的电路摘要、跳过的配方和文件摘要。目录还保留 `cut.v`、`map.ys`、摘要日志 `map.log` 与四份门网表。复放路由时会重新综合并检查电路和排程指纹。若本地工具版本改变导致门网表不同，旧路由可能无法复用。

## 接口与边界

```python
from pathlib import Path
from rededa import abcmap, rtl

g = rtl.read_design(Path("examples/clocked/bcd_counter.sv"), "bcd_counter")
choices = abcmap.candidates(g, fanin=6, workdir=Path("build/bcd_abc"))
for name, circuit in choices.items():
    print(name, len(circuit.gates), len(circuit.state))
recipe = "abc-simple-cut4d"
assert abcmap.cover(g, recipe, fanin=6) == choices[recipe]
```

`workdir` 可省略，此时只使用临时文件。传入目录时优先用新目录，重复运行只接受内容逐字节相同的已有证据，不会执行或覆盖其中的脚本。配方名只能取自 `abcmap.MODES`。扇入范围为 2 到 8。外部执行有 120 秒超时，缺少 Yosys 或 ABC、非法门、未知电平、悬空引脚、多驱动、组合环、非标量或意外寄存器都会报错。若极深逻辑锥使递归 cut 枚举超出深度，批量接口会跳过对应 cut 配方并在保存证据时列明。指定该配方复放则直接报错。

[映射模块](../src/rededa/synth/abcmap.py) 接收已经展开和位级化的 `rtl.Graph`。它把外部输入、当前 Q 顺序对应到 `i0, i1, …`，把顶层输出、下一拍 D 顺序对应到 `z0, z1, …`，只把组合关系交给 ABC。时钟不参与组合化简。生成的 Verilog 只含固定门运算、常量和编号标识符。用户的层次路径、转义名字或原 RTL 文本不会拼入 Yosys 命令。所有候选恢复原始输入和 Q 的节点编号、端口顺序、状态名称与时钟。多路 D 共用同一逻辑结果，或者 D 与可见输出重合时，额外的物理出口保持独立。

一次本地 Yosys 进程先执行 `synth -flatten -noabc`，再从同一个快照分别运行四种 ABC 门库。实现端有自己的标量门解码器。除直接保留二输入门的配方外，先恢复带符号 OR/XOR 图，再按红石的 AND/NAND 收集门、反相和扇入限制重新覆盖。

| 配方 | ABC 门库 | 红石映射方式 |
| --- | --- | --- |
| `abc-simple-factor`、`abc-simple-parity`、`abc-simple-sop` | simple | 分别采用共享因子、奇偶项或积之和 |
| `abc-simple-cut3`、`abc-simple-cut4d` | simple | 三输入 cut 或偏向深度的四输入 cut |
| `abc-binary-direct`、`abc-binary-factor` | AND,NAND | 直接保留二输入边界与反相器，或再次合并因子 |
| `abc-gates-guard` | gates | 用原生相位、进位与扇出敏感性重综合 |
| `abc-cmos-kernel` | cmos | 展开复合门后提取跨输出共享因子并重综合 |

这里 ABC 的输入来自原生前端产生的组合图。[保留实验](holdout.md) 中的 ABC 对照组直接从用户 RTL 展开，两种流程的结构和分数不宜混用。把候选加入搜索也不保证比原生方案更优。

## 验证记录

在本机 ALU 快速搜索中，原生 `select-guard` 获选，719 块、47 RT，64 组向量。复放后的门网表、布局和物理图一致。另以具名 `abc-simple-cut4d` 配方对四位同步十进制计数器做带环形时钟的离线布局，得到 1,124 块、106 RT 和 261 组待测向量。独立证明通过，复放的 `layout.json`、`netlist.json`、`physical.json` 和 `osc.json` 均一致。以上没有启动游戏，向量数表示生成的测试程序长度。

[自动测试](../tests/test_abcmap.py) 覆盖所有支持门的真值表、常量输出、重复 D 端、转义名、非法网表、超时与路由复放。对于闭环 `serv_counter`，九个配方分别经 Z3 验证在任意输入及当前状态下保持原生图的 200 个 D 和 9 个输出。`abc-simple-cut4d` 还通过从原始 RTL 重新生成的独立金网表证明。该处理器检查停在门级，未替这九种方案分别布线。

```powershell
python -m pytest -q tests/test_abcmap.py
```
