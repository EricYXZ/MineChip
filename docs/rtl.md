# RTL 前端与规模验证

[前端对照结果](../examples/frontend/evidence/results.csv) · 25 项求解文件和网表（本机 `examples/frontend/evidence/frontend-proofs.zip`） · [SERV 程序执行记录](../examples/frontend/serv_trace/README.md)

## 使用

在 MineChip 根目录运行 Python。`read_design` 和主编译流程默认使用[原生综合器](../src/rededa/frontend/native.py)。它与[原生参考求值](reference-rtl.md)共享语法树，分别处理模块绑定和位级语义。需要复现本页历史 Slang 实验时，显式传入 `frontend="slang"`，并安装对照工具。下列历史范围及数据以该实验版本为准。

```python
from rededa.rtl import read_design
g = read_design("examples/frontend/comet.sv", "comet", case_style="parallel")
print(g.clock, len(g.state_bits), list(g.outputs))
pixels = read_design("examples/frontend/raster.sv", "raster",
                     parameters={"LANES": 4, "W": 8}, adder="prefix")
```

`path` 也可传按编译顺序排列的文件列表。支持 `include_dirs`、`defines` 和 `parameters`。旧版 `read()` 仍保留原本的单层模块接口。新接口把顶层端口、外部数据和寄存器分开表示。

| 字段 | 含义 |
|---|---|
| `ports` | 按声明顺序保存顶层端口方向和位序。 |
| `inputs`、`outputs` | 端口位名到有符号节点。时钟单独保存在 `clock`。 |
| `state_bits`、`next_bits` | 按同一层次位名对应的 Q 与 D。输出可以是任意数据逻辑。 |
| `nodes` | 节点号从 1 开始，1 为真，−1 为假。负边表示取反。运算为 OR 和 XOR。 |
| `net_names` | 可追踪的层次信号别名到有符号节点，包含子模块端口。 |
| `unused_inputs`、`dead_state` | 未使用的外部输入、从输出反向遍历时剔除的寄存器。外部输入全部保留在接口中。 |
| `guard_proofs` | 受保护的 X/Z 分支和动态索引检查。只有求解结果为不可满足时，才能确认这些异常路径不会执行。 |

## 语言范围与实现

* 可处理参数化实例、具名 generate 分支和数组、常量表达式、连续赋值、原生逻辑门、拼接、重复、位选、固定宽度片选、打包字段和一维固定长度的小型寄存器阵列。动态写使用逐行写使能，动态读使用多路选择树。
* `always_comb`、`always @*`、可检查的完整敏感列表和单一正沿时钟支持顺序块、条件、普通 case、常量通配 casez/casex、静态 for 以及简单的纯函数。过程内阻塞更新立即生效，同一上升沿的非阻塞写入从旧状态求值。多次写同一位遵守最后一次有效写优先。
* 默认 `case_style="priority"` 保留优先顺序。`parallel` 对互斥常量标签共享译码；重叠、动态和带通配的标签保留顺序。循环展开上限默认 4096 次，可通过 `max_unroll` 调整。
* 支持按位、逻辑、归约、比较、条件选择、加减、乘法、逻辑和算术移位。移位用分级选择器，乘积与多操作数求和用 3→2 压缩器后接进位网络。无符号除法和余数只支持常量二的幂。
* `adder` 可取 `ripple`、`prefix`（Brent–Kung）、`kogge-stone` 或 `auto`。自动模式在 8 位起使用 Brent–Kung。并行前缀缩短逻辑深度，同时增加节点和布线需求，最终方案仍需按实际工艺评估。
* 先建立带符号引用的逻辑图，再迭代连接驱动，跨 Q→D 求所有可观测输出的传递扇入。由此可剔除不会在未来影响输出或活跃寄存器的状态，同时保留多拍依赖。

常规前端使用单一正沿时钟。[独立时钟模式](events.md)支持多个外部上升沿、按使能门控的多位寄存器、异步常量复位和显式 `always_latch`。两条路径都拒绝生成时钟、时钟兼作数据、可观察到的未知电平、三态网、时延、带运行时行为的 `initial`、动态循环和任意任务。同步复位可用条件表达式或 if 语句描述。形式验证对前后端声明的二值模型成立，红石实际稳定时间、信号传播、更新顺序和铜灯初态由物理验证与游戏测试检查。

对于一个直接输出的状态位，可显式选择[铜灯触发器和高有效写入门控](copper-storage.md)。需要为外部数据留出走线距离时，可配置[矩阵输入线路](input-lines.md)。

## 流水线与重定时

对同一拍数的前馈逻辑，可以选择[等拍重定时、指定级数或按布局选择流水线](pipeline.md)。这些模式会对齐连续输入并单独证明捕获延迟。默认保留原始寄存器边界。

## 寄存器上电初值

原生前端支持 `reg [7:0] pattern = 8'h5A;`，也可在 `initial begin ... end` 内用阻塞赋值设置时钟寄存器的常量初态。支持参数、静态条件、拼接和不重叠的固定切片。目标须是由单上升沿驱动的打包 `reg` 或 `logic`。同一位只写一次。动态输入、非阻塞初始赋值、X/Z、延时和未打包数组赋初值均会报错。ROM 图像继续走专门的存储宏流程。省略初值的位在 MineChip 出厂板上为 0。

```powershell
minechip examples/clocked/preset_ring.sv --clock-source ring --effort fast --return-path wall --power-on --out build/preset
minechip simulate build/preset --steps 1
minechip simulate build/preset --gt --steps 8
minechip export build/preset --verify
minechip release build/preset --runs 2 --no-install
minechip verify build/preset --rtl
```

[八灯旋转示例](../examples/clocked/preset_ring.sv)上电为 `0x5A`，第一拍为 `0xB4`，第二拍为 `0x69`，第八拍回到 `0x5A`。它没有复位端口。按位读取时请按端口下标解码，`states.json` 中的位序遵循寄存器表。命令行省略 `--state` 或桌面点击「重新上电」均使用工程初值。`--power-on` 仅省略板钟验收的前置复位沿，初值由 RTL 决定。

Java 26.4 上两种回传布线均通过 24 个自动时钟沿和两次各 34 个手动稳态采样。墙柱版为 1,520 方块、168 GT/拍，改用 `--return-path column` 后为 1,132 方块、212 GT/拍。两者的[停钟投影与出厂存档](implementation.md)逐方块一致。相位专用化仍要求全零启动，非零初态会被拒绝。

## 例程

[常用外设模板](peripherals.md)包含七段显示、按键去抖、双口帧缓冲、串口发送和可编程分频使能。

**[COMET 灯阵处理器](../examples/frontend/comet.sv)** 有 3 位程序计数器、8 位累加器和 8×6 位指令 ROM。`q[10:8]` 是 PC，`q[7:0]` 是灯阵。同步清零后保持 reset=0、run=1。第 1、14、28、30、43 拍的低八位依次为 01、80、01、FE、7F，第 45 拍回到第 1 拍。run=0 时保持状态。程序先让一个亮点往返，再反色移动暗点。

**[Raster 像素运算](../examples/frontend/raster.sv)** 按通道复用同一条加法链做饱和加、饱和减、最大值和最小值。参数 LANES 定义通道数，W 定义每通道位宽。op 的 00、01、10、11 对应上述四种操作。clipped 指示加减是否发生饱和。16 路 8 位版本有 258 个外部数据输入和 144 个输出。

## 复现与证据

```powershell
python -m pytest tests/test_frontend.py -q
python examples/frontend/qualify.py
python examples/frontend/qualify.py --repo build/frontend_tmp/serv --all-serv
```

第三行需要本地 [SERV 上游](https://github.com/olofk/serv/tree/f200eb2ed7b69ac1c6b8eddd47654522aeee5ce8) 检出目录，可换成自己的路径。仓库版本、17 个源文件的逐文件摘要和 [ISC 许可](../examples/frontend/evidence/SERV-LICENSE.txt) 已保留在[源清单](../examples/frontend/evidence/serv-source.json)。脚本读取 serv.core 的普通 RTL 文件列表，不修改上游。

| 条件 | 逻辑节点 | 逻辑深度 | 已比较输出与 D 位 |
|---|---:|---:|---:|
| COMET 优先译码 | 179 | 22 | 22 |
| COMET 共享译码 | 123 | 10 | 22 |
| Raster 16 路 | 2,033 | 18 | 144 |
| 128 位串行进位 | 640 | 257 | 129 |
| 128 位 Brent–Kung | 1,000 | 28 | 129 |
| 128 位 Kogge–Stone | 2,566 | 17 | 129 |
| SERV W=1、WITH_CSR=0、PRE_REGISTER=1 | 924 | 25 | 346 |

这 25 项结果覆盖两种 COMET 译码、三种 Raster 规模、四个位宽各三种进位结构，以及 SERV 的 W∈{1,4}、WITH_CSR∈{0,1}、PRE_REGISTER∈{0,1} 八种配置。每种配置都用独立的 Yosys 金网表和 Z3 检查所有输入与当前状态，比较顶层输出和下一状态。统计中的节点只含 OR、XOR，深度按逻辑图计算，不等同于游戏刻。脚本把前端 DAG 转成核对器接受的图，报告字段 `physical_nodes` 在这一套前端实验中指转换后的逻辑图节点。此处没有据此宣称任何物理布局或游戏实测结果。
