# 自研 RTL 参考模型与独立复核

MineChip 提供两条自主实现的 RTL 降级路径。综合器读取源程序，生成适合红石映射的逻辑图。参考解释器另行读取原始源程序，生成用于核对输出和下一状态的布尔方程。它不读取综合器的网表、门选择、布线标签或寄存器名单。

## 如何选择

| 选项 | 源程序的解释方式 | 证明与复核 |
| --- | --- | --- |
| `--frontend native` | 自研预处理器、语法树与[原生综合器](../src/rededa/frontend/native.py) | 默认使用 `redproof-native` |
| `--proof-engine redproof-native` | 自研解析器与[原生参考解释器](../src/rededa/frontend/reference_rtl_native.py) | MineChip RedProof，支持重放 |
| `--proof-engine redproof` | 独立的 Slang 编译会话与[第二套参考解释器](../src/rededa/frontend/reference_rtl.py) | MineChip RedProof，支持重放 |
| `--proof-engine yosys-z3` | Yosys 参考网表 | Z3，保留旧工程复核能力 |

命令行编译默认使用 `native` 和 `redproof-native`。综合前端和证明引擎也可以分别选择。新建输出目录后可运行下列示例。

```powershell
uv run minechip examples/full_adder.sv --frontend native --proof-engine redproof-native --offline --out build/native_adder
uv run minechip examples/memory/rom/hex_font16.sv --frontend native --macro rom --proof-engine redproof-native --offline --out build/native_font
uv run minechip examples/memory/sram/sram_4x4.sv --frontend native --macro sram --proof-engine redproof-native --offline --out build/native_sram
uv run minechip signoff build/native_sram
```

逻辑路径的解析、综合降级、参考建模和 RedProof 证明可在仅有 Python 标准库的进程内执行。完整物理编译仍需当前运行环境支持，例如折叠网格的 C++ 工具链、存档编解码包和游戏实验环境。指定原生路径后不支持的结构会明确失败。

## 两套语义如何分开

1. [词法与语法分析](../src/rededa/frontend/reference_rtl_syntax.py)处理有序编译单元、相对包含文件、单行对象宏和条件编译。输出[不可变语法树](../src/rededa/frontend/reference_rtl_parse.py)，保留表达式、声明、行列和符号化的模块连接。
2. 综合器按自己的表达式位宽、选择器、赋值和排程规则生成逻辑图。参考端独立建立参数、端口、实例、generate 作用域和过程写入帧。[字级求值器](../src/rededa/frontend/reference_rtl_values.py)先求自然宽度，再按运算上下文传播符号和位宽。阻塞赋值读取当前帧，正沿非阻塞写入读取旧 Q，同一位的最后一次有效写生效。
3. [位方程表](../src/rededa/frontend/reference_rtl_bits.py)使用与、或、异或、反相和多路选择表达运算。连接全部实例后再解析别名，从可见输出沿 Q 到 D 遍历可观察状态。时钟必须能追溯到唯一的顶层标量输入。悬空驱动、重复驱动、锁存器和组合环路会报错。
4. [参考网表接口](../src/rededa/verify/gold.py)仅在上述过程完成后检查双方状态名称能否一一对应。物理签核中的另一端由[方块提取器](../src/rededa/verify/lvs.py)恢复。RedProof 检验是否存在任意输入、当前状态使输出或下一状态不一致，失败时保留可核对的反例，超时或语义未覆盖不能获得证明通过。

原生综合与原生参考共享词法及语法树定义，共同的解析错误仍可能影响两条路径。回归另外包含手工真值、Slang 交叉对照、端口次序、符号混用、故意接错的反馈和外部工具隔离测试。运行独立解析器的对照实验时，可保留 Slang 综合并指定 `--proof-engine redproof-native`。

## 红石与存储结构

- 专用 ROM 在展开为位逻辑之前，先限制地址宽度、总输出宽度、声明的存储容量和时序结构。随后遍历全部地址并编码为物理掩模。支持完整、范围有界的 `$readmemh` 或 `$readmemb` 只读镜像，也支持 [display64](../examples/memory/rom/display64.sv) 的常量除法与字形函数。原生 ROM 的推断和参考复核共享 RTL 解释器，应用独立字表交叉验证。例如测试直接对比 [display64.hex](../examples/memory/rom/display64.hex)。
- [原生 1RW SRAM 识别器](../src/rededa/pnr/sram_bind.py)根据声明、共享读写地址和正沿使能写入提取接口，独立使用综合器的常量求值来确定尺寸。支持端口更名、顺序变化、标准单写异步读和有防越界逻辑的生成阵列。识别仅给出候选，最终证明比较物理写窗提取的全部存储位和输出。非二次幂阵列的无效读必须有确定行为。
- 动态片选使用地址译码和多路选择。无法覆盖的索引保留未定义位，求解器需验证它们不能影响比较结果。SERV 的四位数据通路包含这样的可变片选。原生程序中的显式活动 X/Z 常量、三态网、多时钟、异步复位、活动初始化和任意仿真系统任务超出支持范围。

此处仅覆盖有界的可综合 SystemVerilog 子集。固定参数、ANSI 端口、单上升沿、组合过程、普通 case、静态 for、单维存储数组和简单纯函数各有约束。完整语法支持程度需分别查看所选综合器和参考解释器。原生逻辑路径无法消费任意行为级存储控制器时，可选择已支持的专用宏，或保留 Slang 对照路径。

## 小型阵列的逻辑实现

使用 `--macro logic` 或 `rtl.read_design(..., frontend="native")` 可将小型一维内部数组展开成触发器和选择逻辑。对适合单口或双读硬阵列的程序，默认自动模式仍优先匹配存储宏。逻辑路径适合多个写入请求可能同时生效、需要逐位更新输出灯组，或需要检查每个下一状态方程的设计。

- 支持固定范围的一维 `reg`、`logic` 和线网数组。数组下标可以从非零值开始，字内位序按声明右端为最低有效位。展开上限为每个数组 4,096 行、所有数组合计 16,384 位。动态访问还按行数乘以地址宽度与数据宽度之和累计，超过 262,144 时拒绝继续展开。
- 读地址在原始宽度和符号下译码。访问可能越界时，综合端用 RedProof 确认当前控制条件能排除所有无效读。选择某行后可以继续读取字内字段。数组的动态写入限于正沿非阻塞整字更新，打包寄存器支持动态单比特更新。越界动态写不会命中任何行。动态行的部分字写入、跨进程竞争同一位、过程驱动 `wire`、悬空信号和不完整组合赋值都会被拒绝。对存在写入路径的寄存器，证明覆盖任意当前状态，不依赖启动时清零。
- 一拍内所有非阻塞赋值读取边沿前的状态，写入不同目的位可以同时生效。同一进程给同一位写入多次时，最后一次有效写入获胜。仅当两个保持分支完全相同时，综合器才把外层写使能和内层行选合并为一条共享信号。这样每行只需要一次使能判断，每个存储位只需要一个数据选择器。

以下测量基于 `memrtl.source` 生成的标准共享地址 RAM，统计 [原生综合器](../src/rededa/frontend/native.py) 输出图里的 OR 与 XOR 节点。反相信号通过有符号边表达。D 深度取各下一状态输入中最深的布尔路径。实际方块数与游戏刻数还需要映射和布线后测量。

| 容量 | 合并前节点数 | 共享行写使能后 | D 深度变化 |
| --- | ---: | ---: | ---: |
| 4×4 | 120 | 76 | 5 → 4 |
| 8×8 | 464 | 280 | 5 → 4 |
| 16×8 | 920 | 552 | 5 → 4 |
| 32×8 | 1,832 | 1,096 | 5 → 4 |

原生逻辑路径还支持仅依赖输入形参和常量的组合函数、显式组合敏感表，以及按源码顺序匹配的 `casez`。显式敏感表必须列全实际依赖。普通 `case` 会先统一选择信号和标签的宽度与符号，再检查是否覆盖全部取值。通配匹配仅接受 `casez` 中与选择信号等宽的二进制常量，用 `?` 或 `z` 表示通配位。普通表达式里的全 X 或全 Z 二进制字面量仅在所在分支被证明不可达时允许。参考端另行对控制条件进行位并行枚举，每个条件最多 12 个输入或当前状态位、4,096 个相关节点。超过预算或存在可达的未知值时，不会接受证明。

## 在同一张版图上使用逻辑和存储宏

以下命令只做离线编译。第一条直接使用随源码提供的工艺规格，第二条从未实例化存储宏的行为描述中识别程序 ROM、寄存器堆和数据 RAM。两个工程都可用 `minechip signoff` 复核。请使用空的输出目录。

```powershell
uv run minechip examples/macros/rtl/digit_history.sv --frontend native --library src/minechip/pdk/library.json --mapper factor --effort fast --offline --out build/native_digit_history
uv run minechip examples/processor/behavioral_cpu.sv --frontend native --mapper factor --effort fast --cycles 188 --auto-edges 186 --offline --out build/native_behavioral_cpu
```

[显式宏绑定](../src/rededa/frontend/native_macro.py)支持固定母版以及 `minechip_*` 和 `rededa_*` 参数化实例。每个实例的地址、写使能和写入数据成为外围逻辑的输出，异步读数成为输入。地址依赖决定宏之间的读取顺序。生成块中的静态线网数组可直接接线，例如 [bank_array](../examples/macros/rtl/bank_array.sv) 的逐层读总线。它不占用存储位。多个时钟域、时钟用作数据、未连接的输入、重复驱动和读地址组合环路会被拒绝。

Python 接口 `macro_rtl.split(...)` 和 `arrayinfer.split(...)` 同样默认选用原生前端。历史对照流程需要安装可选的 `comparison` 依赖并显式指定 `frontend="slang"`。命名或位置连接均可使用，同一组参数或端口不能混用两种写法。线网数组只支持静态下标。单块存储上限为 4,096 行、512 位字宽及 65,536 个总位，参考解释器还将展开的全部存储数组限制在合计 65,536 位以内。

[行为数组推断](../src/rededa/frontend/native_macro_infer.py)按以下规则选择红石硬件。

1. 根据过程条件和源码顺序收集访问，保留同拍写入优先级。非二次幂行数需要证明读地址有效。超宽写地址的高位会参与写使能判断，避免越界写回绕到低地址。
2. 先尝试共享读写地址的 1RW。只有确实存在同时请求不同地址的输入或状态时，才增加到 1R1W 或 2R1W。两个读口共用一份物理存储。相同总线复用已有端口，完整的逐行比较可折叠成一个有效地址判断，同时保留 HDL 中的默认值。RedProof 对端口冲突或越界给出未知结果时，推断失败。
3. 支持零基单维寄存器数组、同一进程完整字写入、常量参数的按字对齐读取和完整的组合常量表。回输到索引寄存器的状态转移表保留为逻辑。多写进程、同拍写两个不同行、第三个独立读地址、部分字写入和无保护的越界读取不在支持范围内。
4. 显式实例的参考端使用原始 RTL 和对应母版的行为模型。自动推断的存储直接以原始 HDL 数组及其状态名接受验证，不追加替代存储模型。可检查 `formal/rtl/manifest.json` 中的输入文件和 `formal/equivalence.json` 中的引擎、端点数与结果。

在 Python 中按需开启 `allow_dual`、`allow_two_reads`、`allow_feedback` 和 `allow_rom`。默认只考虑不带写回反馈的共享地址单口阵列。命令行的自动模式会检查可用结构，`--macro inferred` 则要求推断成功。动态数组地址必须为无符号值，打包字范围使用 `[WIDTH-1:0]`。多维数组、异步写、负沿写、复杂任务或存储初值无法使用这条推断路径。识别失败返回 `None`，不会暗中启动对照工具。

本次按 `factor` 快速映射的离线检查使用相同的库规格。读数中的周期取自 `closure.json` 的 `timing.oscillator_gt`，它与测试台采样间隔 `timing.sample_gt` 分开记录。

| 示例 | 物理存储 | 架构状态 | 已证明端点 | 方块 | 板钟周期 |
| --- | --- | ---: | ---: | ---: | ---: |
| [digit_history](../examples/macros/rtl/digit_history.sv) | 10×7 ROM 和 8×8 双读 SRAM | 80 | 88 | 39,080 | 1,696 GT |
| [behavioral_cpu](../examples/processor/behavioral_cpu.sv) | 16×17 ROM、8×8 双读 SRAM、8×8 单口 SRAM | 140 | 148 | 61,260 | 3,132 GT |

两个结果均为 `LAYOUT_PROVED`，游戏状态为 `NOT_RUN`。行为 CPU 还有 8 个内部采样位，用于满足读后写回时序。这些位不计入 140 位架构状态。上述两例提供原生宏流程的独立验证，不能用作 SERV 的运行数据。

复查时重新从方块提取电路，并重放两个工程的 RedProof 证据。对 `digit_history`，连续 96 拍的输出和全部下一状态与[独立环形缓冲模型](../examples/macros/digit_check.py)一致，覆盖实时显示、两种延迟、灭灯、暂停与复位。对行为 CPU，[独立指令解释器](../examples/processor/machine.py)从 [scanner.asm](../examples/processor/scanner.asm) 读取程序语义。提取电路连续 186 拍完成两轮扫描，另用 16 个 PC 与复位开关的 32 种组合检查随机初态。每拍均比对 8 位输出和 140 位下一状态。这些检查只覆盖静态提取电路的逻辑行为。

## 回归与证据边界

```powershell
uv run python -m pytest -q tests/test_reference_rtl_native.py tests/test_reference_rtl.py tests/test_native_macro.py tests/test_native_logic_memory.py tests/test_constraints.py
```

[纯 Python 隔离用例](../tests/test_reference_rtl_native.py)使用 `python -I -S`，禁用站点包及外部程序，读取固定版本的 17 个 SERV 源文件和[四位紧凑板卡](../examples/falling/serv_falling_compact.sv)。该用例先从源码产生综合图，再独立建立参考并证明，最后重放证据。[交叉回归](../tests/test_reference_rtl.py)还覆盖原板卡 W=1 和 W=4、紧凑板卡 W=4、组合算术、动态读写、命名生成块与存储宏。

[原生宏回归](../tests/test_native_macro.py)在隔离进程中检查双读存储、寄存器堆、固定母版和程序映像。另一个小型混合例会先从实际方块提取电路，核对原始 HDL 并重放证明，再将所用 ROM 的一行翻转一位。第二次检查应返回带输入和当前状态的反例。

[小型阵列回归](../tests/test_native_logic_memory.py)对照手写状态更新规则检查同拍双写、旧值采样、无效地址和位序，独立证明并重放 SRAM、COMET 与 raster 示例。将存储单元的 D 输入故意改为保持旧 Q 后，检查器应给出当前输出相同而下一状态不同的反例。

前端用例的比较对象是综合后的逻辑图。实体电路还需要[物理和时序签核](physical.md)、[预算复核](constraints.md)和[游戏内验证](verification-lab.md)。离线等价不能说明同刻更新顺序、存档保持或实时服务器负荷。
