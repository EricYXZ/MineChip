# 自定义工艺、物理单元与存储宏

先选接入方式。只改变用料或时序保护量可以从工艺文件开始。若重新设计了比较器、火把和中继器的排布，请提交完整的物理单元。可寻址存储器使用单独的宏库和标准接口。

| 目标 | 输入 | 生成与复核 |
| --- | --- | --- |
| 换配色、限制层高、选择扇入 | [工艺示例](../examples/pdk/ocean.json) | `minechip pdk --pdk`，编译时也是 `--pdk` |
| 接入自制组合单元 | [紫晶 XOR2](../examples/pdk/amethyst-xor.cell.json) | `minechip pdk pack`、`characterize` 和 `accept`，编译时用 `--cell` |
| 生成并验证 ROM、SRAM | [存储宏清单](../examples/pdk/library.json) | `minechip pdk --library-spec` 和 `accept-macro`，装配时用 `--library` |

## 生成工艺目录

```powershell
minechip pdk --pdk examples/pdk/ocean.json --cell FA --cell MUX2 --library-spec examples/pdk/library.json --out build/custom
minechip pdk --pdk examples/pdk/ocean.json --cell FA --cell MUX2 --library-spec examples/pdk/library.json --out build/custom --check
```

`pdk/cells/index.html` 是[单元图鉴](cells.md)，`memory-pdk/index.html` 是存储宏图鉴。仅给 `--pdk` 或 `--cell` 时只建单元库，仅给 `--library-spec` 时只建存储宏库。复用已有目录时检查选择范围和证据，换一套配置请使用新的输出目录。`--check` 不会重写图鉴。

工艺文件以 [weave26.json](../src/minechip/pdk/weave26.json) 为起点。支持 2–8 输入扇入、Java 建筑高度范围内的上下限、至少 12 GT 的保护时间和电气作用相同的配色。普通导体可用混凝土、羊毛、带色陶瓦、磨制深板岩或平滑石英，玻璃支撑保持玻璃类。黑色陶瓦常零端、墙柱和铁轨的位置用途固定。不能通过改 JSON 修改器件延迟、栅距、回传方式或发明新方块。独立的 ROM、SRAM 矩阵和宏母版使用各自的已验证工艺。

## 示例验收记录

使用本文示例，在 Java 26.4 各执行两轮独立加载和 `verify --rtl`，三份工程均为 `CLOSED`。紫晶 XOR2 采用 37 个方块，每轮回读 5 组。led_map ROM 为 338 个方块，每轮 5 组。pixel_store SRAM 为 1,353 个方块，每轮 198 组，并在另一次冷启动后用 34 组只读样本核对存储内容。修改单元文件、宏参数或接口后必须针对新工程重做验收。

## 制作与接入物理单元

```powershell
minechip examples/full_adder.sv --mapper compound --out build/my-fa
minechip pdk pack build/my-fa --out build/fa.cell.json
minechip pdk characterize build/fa.cell.json --out build/measured.cell.json
minechip pdk accept build/measured.cell.json --out build/checked-fa
minechip examples/full_adder.sv --cell build/measured.cell.json --out build/linked-fa
```

`pack` 从已签核的独立复合单元生成可编辑的 JSON，坐标归一化到最低角，信号名转成标准单元的引脚名。修改方块或中继器延时后，`characterize` 只在物理规则、引脚和穷举真值均通过时重新生成时序。`accept` 使用内置功能规格生成新的参考 RTL，重新求解 RedProof 并导出实际提交的几何。要在自己的 RTL 上选用该版图，给定 `--cell`，模块名和端口顺序可以不同，逻辑功能必须完全匹配。

### 文件格式 `minechip/physical-cell-1`

文件为 UTF-8 JSON，上限 4 MiB。只接受下列字段，拒绝重复键。输入中没有脚本、命令或可执行路径。参考[完整示例](../examples/pdk/amethyst-xor.cell.json)。

| 字段 | 约定 |
| --- | --- |
| `format`、`function` | 格式名及标准功能。可选 OR2、NOR2、XOR2、XNOR2、AOI21、OAI21、MUX2、HA、FA、GT1 |
| `process_sha256` | 规范化的工艺 JSON 摘要。使用自定义工艺时，从对应工艺生成的工程提取模板，验收与接入均传入同一 `--pdk` |
| `size`、`keepout` | X、Y、Z 各 1–128 格。含两端边界，整块禁布。最低角为三个 0，最高角为各尺寸减 1 |
| `pins` | 每个端口有 `name`、`kind`、`contact`、`socket`、`facing`。输入拉杆、输出灯朝外，可从边界直接触达。接线柱和灯的强驱动均须唯一 |
| `blocks` | 最多 65,536 个 `[x,y,z,方块状态]`，不得重叠。坐标必须在声明范围内，使用完整的电气支撑与水平方向。减法比较器须有独立的侧输入中继器 |
| `timing` | `delay_rt` 是电路最长结构路径。`arcs` 按起终点排序，列出 `source`、`target`、`path_rt`、`sense`。按物理连接重算每项数值 |

接口限定为完整、独立的无粉组合单元。禁止未连接输入、额外器件、锁存和反馈。所有有源器件必须能追溯到输出。新工程中的 `submitted-cell.json`、`physical.json`、源代码和证明均被签核记录绑定。验收会重新提取，不接受提交者提供的通过标记。文件摘要用于检查内容一致性，不证明作者身份。

## 存储宏与实机

存储宏可用 `rom`、`sram`、`sram_1r1w` 或 `sram_2r1w`。清单给出 `name`、`kind`、`depth`、`width`，ROM 另给完整的 `words` 或数据文件。生成的主单元包括行为模型、物理版图、引脚和禁布区、[时序交换视图](macro-export.md)和独立证明。指定 `accept-macro` 时会为真实主单元连接可操作的顶层引脚并验证装配后的行为。用 `--reuse-macros` 可在修改外围 RTL 时保留原位宏。

```powershell
minechip pdk accept examples/pdk/amethyst-xor.cell.json --lab --runs 2 --out build/accepted-xor
minechip pdk accept-macro build/custom/memory-pdk/led_map --lab --runs 2 --out build/accepted-rom
minechip pdk accept-macro build/custom/memory-pdk/pixel_store --lab --runs 2 --out build/accepted-ram
minechip verify build/accepted-xor --rtl
```

默认仅离线验证，状态为 `LAYOUT_PROVED`。指定 `--lab` 后通过[本机 Java 26.4 实验室](verification-lab.md)搭建、回读、保存并重载，成功后才是 `CLOSED`。测试存档保存在构建目录，命令不会安装或替换玩家的世界。新单元也不会写入全局工艺库。接入另一块板后仍须验证该板的布线和实际行为。
