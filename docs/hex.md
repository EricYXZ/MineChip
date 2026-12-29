# Hex 信号强度工艺

一根线携带 0 到 15 中的一个整数。外部木桶提供原版容器电平，比较器在各级之间直接传输强度。只有写入使能使用拉杆。普通 4 位加减保留低四位，显式饱和运算把越界结果截到 0 或 15。整个数据通路不插入逐位 ADC 或 DAC。

在桌面「模板库」选择「模拟锁存器」即可直接试验。输入 12，开启并关闭写入，再把输入改为 3，比较器会保持 12。

![像素风工作台中的模拟锁存器，输入 3，保持输出 12](images/eda-strength.png)

## 从实物试起

```powershell
minechip hex examples/hex/hex_display.json --out build/hex-demo
minechip hex simulate build/hex-demo --inputs '[{"a":8,"b":5},{"write":1},{"write":0},{"a":1,"b":0}]' --gt --out build/hex-trace.json
minechip hex verify build/hex-demo
minechip export build/hex-demo --rotate 90 --out build/hex-east
minechip release build/hex-demo --no-install --runs 2
minechip verify build/hex-demo --rtl --reprove
```

打开 `build/hex-demo/index.html`，将 a 调至 8、b 调至 5，打开写入。加法得到 13，再减去 3，输出第 10 路应为 F。关闭写入再改变木桶内容，仍然是第 10 路。页面直接读取提取后的方块方程，支持定位端口、缩放、分层、回放和查看投影。上半部的交互计算是稳态模拟，回放栏标注数据来自离线向量或 Java 测试。

木桶填入可堆叠到 64 个的同种物品。强度 0 对应空桶，15 对应 27 组满栈。1 至 14 可按 `1 + floor((电平 - 1) × 1728 / 14)` 个物品准备。界面显示每个端口所需的总件数。代码中的试验器通过容器接口设置库存，并读回游戏计算出的电平。没有修改内部比较器的输出。

## 从 SystemVerilog 自动综合

在桌面「模板库 → 信号强度 → 打开强度设计」选择 `.sv`、`.v` 或 `.json`。强度模板提供共享总线、分支汇合及多级锁存示例。也可用下列命令构建同一工程。

```powershell
minechip examples/hex/hex_fade.sv --mapper hex --out build/fade
minechip hex examples/hex/hex_join.sv --out build/join
minechip hex examples/hex/hex_wrap.sv --top hex_wrap --out build/wrap
minechip hex simulate build/wrap --inputs '{"a":15,"b":1}'
minechip hex simulate build/fade --held '{"previous":3,"saved":8}' --inputs '[{"level":14,"decay":4},{"load":1},{"load":0},{"copy":1},{"copy":0},{"level":1}]' --gt
minechip hex verify build/fade
```

[普通加法](../examples/hex/hex_wrap.sv)的 `15 + 1` 得到 0。[饱和加法](../examples/hex/hex_split.sv)先用 5 位算出进位，再显式选择 15。[两级锁存](../examples/hex/hex_fade.sv)先得到 10，再用两个独立拉杆依次送入 `previous` 和 `saved`。最后把 `level` 改为 1，实时输出变为 0，两级锁存仍保持 10。工程页面可以回放每级 Q 并点击数值定位物理反馈点。

[原生前端](../src/rededa/frontend/hex_sv.py)读取单个 ANSI 模块和 4 位无符号数据口，支持命名中间线、组合赋值、阈值标志输出、16 选 1 数据置换和 `always_latch if (enable) q <= d;`。使能为独立标量输入，`q` 和 `d` 为命名的四位信号。自动识别以原生布尔网表的并行试算筛选候选。RedProof 最后独立检查全部输入和所有旧锁存值。普通四位组合设计直接以输入 RTL 为证明参考。锁存和单比特输出会生成可复验的组合参考，显式暴露每个旧值和写后值，并要求布尔真在四个强度位上都是 1。原始文件保留在 `source/original.sv`，复验重新综合、校验摘要和参考 RTL，再回放等价证明。

## 带分支和汇合的 JSON

[hex_fork.json](../examples/hex/hex_fork.json) 使用 `minechip/hex-2`。按拓扑顺序给出最多 128 个具名级、64 个外部输入及 64 个输出。每级的 `from` 指定主输入或较早的级。二元运算的 `arg` 可以使用独立木桶、0 至 15 的常数或另一条已计算的分支。输出可以直接读取中间结果。

```json
{
  "format": "minechip/hex-2",
  "top": "split_merge",
  "input": "level",
  "stages": [
    {"id": "low", "from": "level", "op": "sub", "arg": 3},
    {"id": "dark", "from": "level", "op": "invert"},
    {"id": "combined", "from": "low", "op": "max", "arg": "dark"},
    {"id": "first", "from": "combined", "op": "latch", "enable": "load"},
    {"id": "second", "from": "first", "op": "latch", "enable": "copy"}
  ],
  "outputs": {"live": "combined", "saved": "second"}
}
```

强供电接点通过定向比较器隔离各分支。[并行算术](../examples/hex/hex_parallel.sv)的两条总线只需两个木桶，同时计算四个结果。[分支汇合](../examples/hex/hex_join.sv)将两个独立分支接回同一个比较器，保留两个中间读数。布线支持同源串并联子图、嵌套汇合和共享一条侧输入总线的并行操作。需要交叉布线、重复使用锁存控制、任意反馈、无法覆盖的布尔网络或超出物理预算时会停止并报告具体问题。普通二值电路可以去掉 `--mapper hex` 编译。

## 操作与旧工程

[hex_display.json](../examples/hex/hex_display.json) 演示原有 `minechip/hex-1` 串联写法，字段为 `format`、`top`、`input`、`stages`。旧工程保留原有引脚、物理坐标和证明重放。编译多锁存或超过 32 级的串联描述时会生成命名的 `hex-2` 级。下表的 x 表示主操作数，b 表示侧输入。

| 操作 | 输出 | 示例 |
| --- | --- | --- |
| `add` | min(15, x + b)，用 15 − max(0, 15 − x − b) 实现 | [加法](../examples/hex/hex_add.json) |
| `sub` | max(0, x − b) | [减法](../examples/hex/hex_sub.json) |
| `wrap_add`、`wrap_sub` | 保留和或差的低 4 位，模 16 运算使用本地侧输入 | [四位加法](../examples/hex/hex_wrap.sv) |
| `compare` | x ≥ b 时输出 x，其余为 0 | [比较器直通](../examples/hex/hex_compare.json) |
| `ge` | x ≥ b 时输出 15，含 0 和 0 相等的情况 | [阈值](../examples/hex/hex_ge.json) |
| `max`、`invert` | 较大值、15 − x。反相不需要参数 | `{"op":"max","arg":7}` |
| `latch` | `enable` 指定高有效写入拉杆，打开时跟随数据，关闭时保持 | [模拟锁存器](../examples/hex/hex_hold.json) |
| `decode` | `hex-1` 末级独热译码，只有 y0 至 y15 中与 x 对应的一路输出 15 | [译码](../examples/hex/hex_decode.json) |
| `mux16` | `data` 指定 16 个木桶名，x 选择其中一个，输出该桶的完整强度 | [16 选 1](../examples/hex/hex_mux.json) |

模 16 减法使用两条相反方向的减法比较器路径。正差直接保留，负差的绝对值 n 大于零时，用 15 减去 n − 1，再将两路取较大值。模 16 加法由 `~((~x) - b)` 实现。两种工艺的进位处理可以通过全 256 组双输入向量对照。

每个锁存器合并数据与反馈，两路分别由反相和正相写入信号抑制。关闭时先接通反馈，再切断数据。操作时先设置数据，再开写入，保持输入不变并关闭写入，最后才能改变数据。相邻操作至少间隔报告中的 `period_gt`。交互仿真拒绝同时落下写入与切换数据。反相级和译码可能存在暂态，按稳定窗口读取。

## 验收证据

- [原生布局](../src/rededa/pnr/hex.py)与[物理提取](../src/rededa/verify/hex.py)分开执行。从方块恢复强度、方向、支撑、侧端、反馈和延迟。`physical.json` 中的 `strength` 保存物理方程，`nodes` 是每个电平的四位证明模型。对锁存器把旧值 `held` 作为任意输入、写后值 `stored` 作为额外输出。多级设计的 `held_at` 按级名记录所有真实回路位置。每个旧值独立量化，GT 波形会把全部回路接回同一条时间线。
- [语义定义](../src/rededa/frontend/hex.py)分别生成行为参考 RTL 和整数求值器。RedProof 符号化检查所有输入与保持值，包括 16 选 1 的 68 个输入位。GT 事件模型把反馈边重新接回，连续运行测试序列。预检会报告未稳定和毛刺，输出正确的判据为稳定窗口内一致。
- Java 26.4 从未施加测试向量的原始存档分别启动两轮。核对每个外部输入、读出及全部比较器的原始电平，重查存档位置、方块属性、比较器实体、空桶、待执行刻和区块票据。带锁存的实验额外从写过的存档再次冷启动。干净的 ZIP 仍使用开机空桶状态。
- 每组下表数据均为具体 `CLOSED` 工程。预测统计包含导体和接收端的强度改变，Java 方块变化按实际方块状态写入计数。比较器从一个非零值变为另一个非零值时，实体强度可以变化而方块状态不变。不能把两列相除当作准确率。

| 示例 | 方块 | 延迟 RT | 每轮样本 | 预测变化 / 峰值 | Java 变化 / 峰值 | 邻居调用 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| hex_add | 27 | 8 | 258 | 1,004 / 4 | 82 / 2 | 20,538 |
| hex_sub | 18 | 5 | 258 | 805 / 4 | 102 / 2 | 12,136 |
| hex_compare | 18 | 5 | 258 | 484 / 4 | 98 / 2 | 10,828 |
| hex_ge | 24 | 8 | 258 | 758 / 4 | 160 / 2 | 13,018 |
| hex_hold | 47 | 11 | 69 | 995 / 6 | 496 / 3 | 10,240 |
| hex_decode | 507 | 55 | 18 | 1,508 / 7 | 338 / 4 | 6,932 |
| hex_mux | 821 | 61 | 386 | 62,000 / 18 | 15,300 / 16 | 643,176 |
| hex_display | 581 | 68 | 1,029 | 120,268 / 13 | 62,581 / 8 | 820,420 |
| hex_fade | 187 | 28 | 133 | 4,620 / 14 | 2,262 / 7 | 42,141 |
| hex_wrap | 307 | 54 | 258 | 25,921 / 9 | 2,792 / 5 | 108,862 |
| hex_join | 113 | 25 | 18 | 1,042 / 5 | 74 / 3 | 4,304 |
| hex_parallel | 354 | 46 | 258 | 26,741 / 9 | 1,896 / 5 | 107,014 |

`hex_hold` 在清空木桶并冷启动后读出 15，串联示例 `hex_display` 则保持 12，由第 12 路读出 15。`hex_fade` 从原始 SV 合成，在两轮独立重载中逐次核对 56 个比较器。额外冷启动后，空桶实时输出为 0，两个独立锁存回路 `previous` 和 `saved` 均保持 15。`hex_wrap` 覆盖全部 256 组双输入组合，`hex_join` 逐个读取两个中间分支和汇合后的结果。物理坐标、参考输入和详细记录保存在各自工程。模拟实验默认离线，只有另行请求 `--world` 或 `release` 后才启动游戏。
