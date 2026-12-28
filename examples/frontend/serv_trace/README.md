# SERV 串行接口执行验证

使用 [SERV 上游原始 RTL](https://github.com/olofk/serv/tree/f200eb2ed7b69ac1c6b8eddd47654522aeee5ce8)，顶层为 serv_top，W=1、WITH_CSR=0、PRE_REGISTER=1、RESET_STRATEGY="MINI"。可核对[文件清单](../evidence/serv-source.json)和 [ISC 许可](../evidence/SERV-LICENSE.txt)。

**边界**　被测对象为处理器核。指令 ROM、32×32 位通用寄存器堆、组合应答和 0x100 映射的 LED 写接口都在[外部测试台](bench.sv)中。记录提供逐拍输入和期望结果，供物理电路复放。下表的执行结果来自 Icarus，不能代替游戏实测。

| 轨迹 | 边沿数 | 取指次数 | 0x100 写事务，边沿从 0 开始 |
|---|---:|---:|---|
| [pulse](pulse/summary.json) | 405 | 8 | 70 → 0xA5，237 → 0xB6，404 → 0xC7 |
| [fib](fib/summary.json) | 609 | 14 | 138 → 13，373 → 21，608 → 34 |

pulse 先用 ADDI 设置常量，再用 SW 输出，随后每轮加 17 并用 JAL 跳回。fib 以 5 和 8 为种子，用 ADD 算出新项，用 SW 输出，再移动寄存器并跳回。两个程序的[机器码一](pulse/program.hex)与[机器码二](fib/program.hex)由脚本中的 RV32I 编码器生成。为缩短实体试验，只重放 pulse 的前 71 拍即可看到首笔写入。

## 引脚协议与复位

* 初始时钟为低，仿真在首拍前一次性把 149 个可观察 Q 位设为零。之后不会再写内部信号。第 0、1 个上升沿施加同步复位。MINI 复位只初始化上游要求的必要状态，物理复放必须另外保证上电 Q 全零。
* 仅当核发起取指时提供指令与应答。寄存器读请求后下一拍授权，并快照两条源寄存器。串行数据从位 0 到位 31 逐拍送入；通过写使能、写地址和串行写数据恢复目标寄存器。第二阶段写请求可在上一轮最后一位到达时直接授权。
* 数据事务在应答上升沿之前采样。检查写使能、请求、地址、四位字节选择与写数据，数据保持至采样后。脚本核对所有写事务，并用前端图独立重算每次上升沿之前和之后的 197 个输出以及 149 个下一状态。
* [pulse JSON](pulse/edges.json) 和 [fib JSON](fib/edges.json) 的每行含 `inputs`、`before` 和 `expected` 三个端口整数字典。依次表示无时钟的数据输入、低电平准备期输出、上升沿后的输出。等价位串名为 `input_bits`、`before_bits`、`expected_bits`。状态另列 `q_before`、`q_after`。位序表保存在相邻的 summary.json 中，向量最低位在前。也可查看 [pulse CSV](pulse/edges.csv)、[fib CSV](fib/edges.csv)、本机生成的 `build/trace-pulse/simulation.log`、`build/trace-fib/simulation.log`。

## 重放

从 RedstoneEDA 根目录执行。每个 edge 可拆成准备、上升沿和下降沿保持三组稳定样本，数据开关只在低电平时切换。使用 `switch_samples` 时可指定实际引脚名顺序，默认将 clk 放在 104 个数据开关之后。每组等待时间要按实际布线确定。

```python
import json
from pathlib import Path
from examples.frontend.serv_trace.generate import switch_samples
p = Path("examples/frontend/serv_trace/pulse")
samples = list(switch_samples(json.loads((p/"edges.json").read_text())[:71],
                              json.loads((p/"summary.json").read_text())))
assert len(samples) == 213
```

## 重新生成

```powershell
python -m examples.frontend.serv_trace.generate --repo examples/serv --program pulse --out build/trace-pulse
python -m examples.frontend.serv_trace.generate --repo examples/serv --program fib --out build/trace-fib
```

`--repo` 可指向仓库内已核对摘要的 `examples/serv` 或独立的上游检出目录。脚本会写出实际使用的源文件清单、许可、针脚连接、一次性初始状态、机器码、仿真日志与逐拍结果。默认执行到三次写入，可用 `--stores 1` 截取第一次。
