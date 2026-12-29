# PicoRV32 分簇映射与门控寄存器实验

这里分别记录能回放的整片布线种子、独立的写门控切片实验和输出接点对照。整板验收见[下一阶段实测记录](next-eda-results.md)。切片的等价证明覆盖计算层边界，不能据此声称新存储单元已在整片完成布线或通过 Java 回读。

## 从更新方程生成六个铜灯触发器

[存储切分器](../src/rededa/synth/storage_cut.py)沿带极性的逻辑图查找写入端口依赖的状态位。对最低位的更新式 `D = run & !Q`，铜灯翻转条件为 `T = run | Q`。高位满足 `D = run & (Q xor carry)` 时，翻转条件为 `T = (run & carry) | (!run & Q)`。两种情况下 `Q xor T` 都等于原来的 D，复位也包含在内。只接纳由下位状态产生的进位，禁止引入新的存储读口或借用 ROM 地址线。另有保持选择器 `D = en ? data : Q` 的匹配规则，对应 `T = en & (data xor Q)`。

同源 RTL 命中 `cursor[0..5]`。六位都在写入层使用，省去无人读取的上层回传。每位有独立的减法比较器、铜灯、读出端、反馈副本和时钟抽头。源设计仍有 1,779 个状态位，由 525 个主从触发器、6 个铜灯触发器和 1,248 个阵列位组成。回放时从 RTL 重新推导有序位名并与检查点逐项核对。旧的单灯检查点继续使用单灯规则。

[回归测试](../tests/test_compute_seed.py)穷举 64 个游标旧值、两种复位和两种编程电平，共 256 种组合，另对写入层的全部 91 个输出运行 RedProof。盲烧探针按物理类型逐位取样，直接核对主铜灯的 Q 坐标，避免误读反馈副本。

## 映射期复合单元和局域转角

[映射器](../src/rededa/synth/native_cells.py)在分层布局前枚举二叶和三叶切口，逐位计算真值表，优先选择共享输入且有两个真实输出的算术单元。每个私有汇集点最多归属一个单元，跨单元共享的控制信号保留独立接线。以内部输入弧数和深度排序，`native` 对同一单元内部相连的接点施加 1.45 倍布局拉力。统计项 `private_arcs` 包括进入私有汇集点的边界输入。

本次选择 124 组，含 81 个 MUX2、31 个 XNOR2、4 个 AOI21、4 个 OAI21、3 个 GT1 和 1 个 HA，覆盖 327 个汇集点与 648 条输入弧。FA 有独立真值表测试，本次 CPU 没有选中 FA。这里的组数表示共同参与布局的逻辑锥。实体比较器数量另由[局域绕线器](../src/rededa/pnr/compact_compound.py)统计。

布线时优先保留较长的共享末段，长度相同再优先复合单元的私有连线。生成方块前预约 L 形侧向接入和相邻层之间的共享通路。时序优化移动接点后重新计算预约，逐处检查已有导线、支撑、上方强充能、接点隔离及累计延迟上界。验收仍从最终方块提取逻辑。目前支持这种局部转角和跨层末段合并，未开放任意多拐点迷宫布线。

下表固定 `153×149×27` 网格、种子 27、790 轮协商、密度 4.75、6 个铜灯，统计时序微调前的轨道步数。两种模式均在放置前识别切口，差异是私有连线的布局拉力。

| 模式 | 计算层 | 写入层 | 合计 | 重叠数 |
| --- | ---: | ---: | ---: | ---: |
| grouped | 124,360 | 13,029 | 137,389 | 0 |
| native | 120,618 | 13,335 | 133,953 | 0 |

两层合计减少 3,436 步，约 2.50%。方块、时钟和墙钟收益必须在完整布线后分别测量。

```powershell
$env:OPENBLAS_NUM_THREADS = "1"
$env:OMP_NUM_THREADS = "1"
uv run python -m examples.picorv32.compute_seed --cover grouped --out build/cuts/grouped.json
uv run python -m examples.picorv32.compute_seed --cover native --out build/cuts/native.json
```

## 计算层多位写门控

[分组算法](../src/rededa/synth/word_gate.py)在 525 个计算层状态位里查找同一极性使能、同一捕获层且保持支路恰为自身 Q 的更新式。跳过输出、ROM 地址及预置位。按原始位序将每组拆成 2、4、8、16 或 32 位的[单字门控单元](../src/rededa/pnr/gated_word.py)。各单元只用一条正沿脉冲，写使能落在平衡时钟树根部，Q 无须读地址译码。

| 位宽 | 实例数 | 每个单元方块 | 时钟插入 RT | 使能建立 RT | 组内偏斜 RT |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | 4 | 136 | 15 | 26 | 0 |
| 4 | 4 | 228 | 19 | 30 | 0 |
| 8 | 4 | 420 | 23 | 34 | 0 |
| 16 | 1 | 828 | 33 | 44 | 0 |
| 32 | 6 | 1,692 | 49 | 60 | 0 |

从方块独立提取的五种单元均为 4 RT 写窗、0 粉。按 5 条共享使能选出 19 个实例，覆盖 264 位。将各单元提取图的使能、数据、读出和下一状态逐位接回计算层，分层前的组合门从 4,467 降至 4,335。RedProof 在任意旧状态和自由数据输入下证明 525 个 D 和 24 个输出等价，回放核对了 61,023 步归结。[发布摘要](../examples/picorv32/evidence/gated-words.json)绑定分组、参考图、重连图及证明摘要，以下命令重新生成并比对。

```powershell
uv run python -m examples.picorv32.gated_words --out build/cuts/words --check examples/picorv32/evidence/gated-words.json
uv run python -m pytest -q tests/test_compute_seed.py tests/test_gated_word.py tests/test_compact_compound.py
```

该切片使用独立单元和计算层逻辑图，尚未在整片内完成 19 个单元的物理端口重排和跨组时钟补偿。组内零偏斜不能代表 19 组互相对齐，减少的组合门也不能折算成整片方块或动态更新收益。

## 24 路输出收口对照

[端口排列](../src/rededa/pnr/output_face.py)在布局前锁定各输出对应的寄存器，同时约束 Q 和 D。ROM 地址列保持原位，兼作写入层信号的位必须留有贯穿通道。单排和双排均从寄存器区东侧开始，按逻辑输出次序向西排列。这里的收口位于寄存器区边缘，接点仍在整片包络内。

对照采用相同的 `native` 六灯种子、11 层写入网格和堆叠存储层，先预留折叠墙线空间，进行 64 轮关键路径优化，再局部修复冲突和选择关键墙线。固定半周期为 480 RT，保证两组用同一物理振荡器。以下数字来自最终方块的独立 LVS 和 34 个接点的物理检查。区块数取 256 种平移相位中的实际最小占用数，均未启动 Java 试验。

| 接点排列 | 轨道步数（上层 + 写入层） | 关键墙线 | 方块 | 区块 | 反馈 RT | 最短半周期 RT |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [1 × 24](../examples/picorv32/evidence/output-row-1.json) | 127,728 + 12,893 | 17 | 730,654 | 347 | 772 | 392 |
| [2 × 12](../examples/picorv32/evidence/output-row-2.json) | 123,607 + 13,021 | 16 | 718,969 | 342 | 697 | 355 |

两组均为 `305×209×307`，实际时钟插入 185 RT，偏斜 0 RT，主通路 0 粉。24 个出口均在 Y=101，单排 Z=54，双排 Z=54 和 60，每排 X 节距为 8。双排相对单排减少 11,685 方块和 75 RT 反馈延迟。两种固定排列的反馈延迟均高于主线时序优化结果，保留可选参数，未用于主线签核。

在未使用过的输出目录中运行，`--check` 比对所有端口坐标、方块计数、时序和局域绕线记录。

```powershell
$env:OPENBLAS_NUM_THREADS = "1"
$env:OMP_NUM_THREADS = "1"
foreach ($n in 1, 2) {
    $out = "build/cuts/face-$n"
    uv run python -m examples.picorv32.compute_seed --cover native --output-rows $n --out "$out/route.json"
    uv run python -m examples.picorv32.measure_seed "$out/route.json" --critical --rounds 64 --save-route "$out/refined.json" --out "$out/report.json" --check "examples/picorv32/evidence/output-row-$n.json"
}
```
