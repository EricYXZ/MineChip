# 可改写固件的红石哈佛 CPU

[fib_cpu.sv](../examples/macros/rtl/fib_cpu.sv) 把 10 位指令 ROM 和三字数据 SRAM 分开。两个存储器同时读，写入和控制状态都在同一个上升沿生效。默认固件计算斐波那契数列。位宽为 8 时，第 128 拍灯值是 **0xDB**。

## 独立复验

从 MineChip 根目录执行。需要 Python 3.11 或更高版本，且 `iverilog`、`vvp` 在 PATH 中。独立检查只用 Python 标准库和 Icarus Verilog，不启动 Minecraft，不调用综合器、布局器或 EDA 内部的参考模型。仿真文件在临时目录内生成，输出 JSON 写到标准输出。

```powershell
python examples/macros/fib_trace.py
python examples/macros/fib_trace.py --width 4 --trace
python examples/macros/fib_trace.py --project build/v2/fib_cpu
python -m minechip verify fib_cpu --rtl --installed
python -m pytest -q tests/test_fib_trace.py
```

- 不提供工程时，用独立描述的行为级 ROM 和 SRAM 编译本地原始 RTL。用两个独立的 VVP 进程分别执行 128 拍连续运行与 64 拍手动测试。测试台在第一个上升沿之前一次性建立全零上电条件，之后只操作 CLK 和 reset。
- `--project DIR` 还核对交付源码、引脚坐标、状态位序、test.txt、osc.json、每次手动试验的灯与 Q 记录、连续运行的全部采样、暂停期间的逐游戏刻记录及冷启动读回。缺少实测数据时返回失败。
- 在尚未上机的工程上使用 `--project DIR --plan-only`，只核对计划。此时 `game_checked` 为 false。仅提供 RTL 时该字段同样为 false。
- `--trace` 在 JSON 中增加逐边沿的旧状态、指令、RAM 原读值、写使能和新状态。所有边沿编号都从 0 起算。错误会给出首个不一致的边沿或样本，Q 字段会标出具体位名。
- [src/minechip/verify.py](verify.md) 另行检查世界 ZIP、方块提取、物理时钟、主单元和全状态形式等价。`--installed` 用于玩家首次进入世界之前的安装副本比对。没有安装副本时去掉这个选项。

## 已发布的 8 位处理器

此处数据来自 build/v2/fib_cpu 的发布试验。处理器含 24 个数据存储位、4 位 PC、8 位累加器与 8 位灯值寄存器。读取顺序依次是 dmem.mem[0]、dmem.mem[1]、dmem.mem[2]、pc、acc、led，每组均低位在前。输出灯又由独立的输出端口读取。

| 试验 | 已核对记录 | 末态 |
| --- | --- | --- |
| RUN 连续执行 | 64 拍、暂停 1792 游戏刻、恢复后 64 拍，共 44 次有效 SRAM 写入 | PC 11，ACC 和 LED 均为 219，RAM 为 98、219、219 |
| 手动测试 | 首末两拍同步复位。每次共 64 个上升沿、194 个建立与采样点，放置与重新加载各一次 | PC、ACC、LED 归零，RAM 仍为 21、21、34 |
| 冷启动 | 停钟后 34 次读回，逐次比对全部 44 个状态位和 8 盏灯 | RAM 保留 8 个置位比特 |

程序启动时写入两个 1，第 11 拍第一次执行 OUT，之后每 9 拍更新灯。8 位加法丢弃最高位进位，观察到的 14 次 OUT 依次为

```text
2  3  5  8  13  21  34  55  89  144  233  121  98  219
```

独立脚本还用整数递推对这些 OUT 事件及其拍号做第三次交叉检查。实机记录中根时钟周期为 1792 游戏刻，每半周期 896 游戏刻。两路写入脉冲均在根上升沿后 538 游戏刻开始，持续 16 游戏刻。脉冲源的实测上升沿差为 0，所有状态位的静态字线到达差为 76 游戏刻。游戏内运行速度受服务器每秒实际执行的游戏刻数影响。

## 指令集与时序

W 可以选 4 或 8，PC 固定为 4 位。低 4 位是操作数，高 6 位是控制信号。下表用十六进制表示常用指令。

| 编码 | 助记符 | 上升沿行为 |
| --- | --- | --- |
| 000 | NOP | 只推进 PC |
| 03n | LDI n | 将 4 位立即数零扩展后写入 ACC |
| 02a | LD a | 将 RAM[a] 的旧值写入 ACC |
| 04a | ADD a | ACC 与 RAM[a] 的旧值相加，保留低 W 位 |
| 10a | ST a | 将旧 ACC 写入 RAM[a] |
| 080 | OUT | 将旧 ACC 锁存到 LED |
| 20n | JMP n | 将 PC 置为 n |

操作数中的数据地址只取低两位。地址 3 读零，写入无效。每条指令可以组合控制位，依次为位 9 跳转、位 8 存储、位 7 输出、位 6 加法、位 5 装载、位 4 立即数选择。加法优先于装载。多个动作同时读取沿前状态，即使同时读写一个 RAM 字，读到的也是旧值。复位具有最高优先级，抑制写入，仅清零 PC、ACC 和 LED。

PC 默认加一并对 16 取模。ROM 地址只连接 PC 的低 `$clog2(LEN)` 位，当前地址超过 ROM 深度时读零。因此短程序应显式以 JMP 结束，避免执行空字或在低位回绕后重新进入程序。默认固件的汇编清单如下。

```text
00  031  LDI 1
01  100  ST 0
02  101  ST 1
03  020  LD 0
04  041  ADD 1
05  102  ST 2
06  021  LD 1
07  100  ST 0
08  022  LD 2
09  101  ST 1
0A  080  OUT
0B  203  JMP 3
```

## 自定义固件

按地址从低到高给出 2 至 16 个十六进制指令字，每个字占 10 位。下面的测试加载 5、存入 RAM[0]、加上 RAM[0]、显示 10，再跳转至起点。

```powershell
python examples/macros/fib_trace.py --width 4 --program "035,100,040,080,200" --run-edges 10 --cycles 8
```

该命令已经核对过两个输出事件，均为 10。输出 JSON 的 `LEN` 等于 5，`CODE` 为十进制字符串 `563087459745845`。使用字符串可以保留长固件的所有位。参数打包公式为 `CODE = sum(word[i] << (10*i))`。在 RTL 中，地址 0 对应最右端的 10 位。

```systemverilog
parameter integer W = 4,
parameter integer LEN = 5,
parameter [10*LEN-1:0] CODE = {
    10'h200, 10'h080, 10'h040, 10'h100, 10'h035
}
```

也可在生成工程时传入 `-P W=4 -P LEN=5 -P CODE=563087459745845`，保留源文件中的默认值。复核工程时，脚本从 recipe.json 读取这些参数。手动指定的 `--program` 与已记录的 CODE 不一致时会失败。若直接编辑本地固件，请用 `--source` 指向可信的对应源码，并给出独立的预期汇编字序列。实测复核还要求传入与该工程相同的 `--cycles` 和 `--run-edges`。固件改变后需要重新生成指令 ROM 和物理芯片，已发布世界中的程序保持原样。
