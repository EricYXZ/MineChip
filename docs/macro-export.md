# 红石存储宏的五种交换视图

[导出器](../src/rededa/export/macro_export.py) 读取单个硬宏的 abstract.json，生成 LEF、Liberty、Verilog 黑盒、SVG 尺寸图和物料表。它只读几何与时序描述，无需启动游戏。多个宏组成的整片布局应由装配器处理。这里的长度、层和事件时延都表示 Minecraft 方块，不能当作 CMOS 工艺、电阻电容或电压特性。

## 生成

当 [macrogen.generate](../src/rededa/pnr/macrogen.py) 开启默认的 exports 时，生成宏库会一并创建这些文件。也可在 MineChip 目录对已有宏的工作副本单独导出。

```powershell
python -m rededa.macro_export path/to/sram_13x7
python -m pytest -q tests/test_macro_export.py
```

```python
from pathlib import Path
from rededa.macro_export import render

result = render(Path("path/to/sram_13x7"))
print(result["files"], result["pins"], result["blocks"])
```

render 返回每份文件的 SHA-256、方块与引脚数、层数、单位换算和是否核过实物清单。重复调用会写回五个同名视图。若要替换已签核库中的内容，请重新生成整个库及其 manifest.json，避免清单中的摘要与导出文件不符。

| 文件 | 用途 |
| --- | --- |
| `<name>.lef` | 逐高度层的 XZ 投影、真实接线柱窗口、不可穿越区和允许的镜像方向 |
| `<name>.lib` | 从抽象文件取得的异步读延时、条件写入约束、最小周期及输出延时 |
| `<name>.blackbox.v` | 与固定位宽宏同名的端口声明，供层次链接 |
| `<name>.svg` | 相同比例尺的 XZ 顶视图与 YZ 侧视图、引脚、外形尺寸、时间换算和主要材料 |
| `bom.csv` | 每种方块的总数与比例，合并同一材料的不同朝向和状态 |

工作目录必须有格式为 `rededa/abstract-1` 的 abstract.json，包含宏名、类型、深度、字宽、地址位数、含两端的坐标范围、core、die、pins、obstructions、timing 和 materials。导出前检查接口完整性、端口方向和用途、边界、材料总量与时延合法性。若另有 layout.json，脚本还核对每个体素都位于界内、位置没有重复、材料分项与声明一致、所有接线柱都有导体。没有布局时，SVG 只画声明的区域并标记 ABSTRACT ONLY。完整布局的图使用顶面及东侧可见的实际方块，并提供每个引脚的坐标提示。很宽的总线只显示部分引线文字，所有端子的标记和名称仍保留在 SVG 中。

## 原位复用与增量编译

下文是 ROM、SRAM 的原位复用。需要冻结普通组合逻辑并连接其他外设时，可用[组合逻辑硬宏与跨宏连线](logic-links.md)，支持目录、ZIP 和固定接口。

原生流程可直接读取已有主单元目录、库目录或 `library.json`。用 `--library` 可复用完整的主单元视图和 RedProof 证据，位置由新装配决定。将工程中的 `exports/macros.zip` 解压到独立目录后也可作为宏库。若还要保留原位引脚和禁布区，请用 `--reuse-macros` 指向已签核工程的根目录。

```powershell
minechip examples/macros/rtl/inline_lookup.sv --macro chip --effort fast --out build/lookup
minechip examples/macros/rtl/inline_lookup.sv --effort fast --reuse-macros build/lookup --out build/lookup-next
minechip verify build/lookup-next --rtl
```

可以在两次构建之间把示例末尾的 `data ^ {4{invert}}` 改成 `data & {4{invert}}`。实测这个 5×4 ROM 的 333 个方块和 7 个引脚保持原位，读延迟上界为 24 RT。原始工程与更改外围逻辑后的工程分别通过 Java 26.4 两次各 17 个采样。两次构建的逻辑功能不同，不能把整片面积差当作映射优化收益。

- `--reuse-macros` 接受 `LAYOUT_PROVED` 或 `CLOSED` 的存储宏装配工程。推断阵列请同时指定 `--macro inferred`。复用按实例路径和主单元身份匹配，ROM 内容也参与身份计算。新实例可以使用新宏。若没有匹配项或无法保留位置，则给出错误。
- 布线器约束方向和横向走线位置，按逻辑层高反推入口高度。宏的绝对边界、引脚与接线柱坐标须全部保持一致。复用期间不重新生成主单元，也不在主单元内部重新搜索证明。会重放已有证据，并对整片重新做物理提取、边界时序检查和顶层等价证明。
- `incremental.json` 列出复用实例、坐标、方块数、时序和父工程签核摘要。`reuse/` 保存复核所需的旧版索引，`masters/` 保存本次使用的主单元。移动或清理父工程不影响新工程的独立验证。父工程的游戏验收不自动延续到新工程，需重新 `release`。

## 坐标与 LEF

使用 [LEF/DEF 5.8 的宏、端口与障碍几何语法](https://coriolis.lip6.fr/doc/lefdef/lefdefref/LEFSyntax.html)。宏采用 CLASS BLOCK，左下角是西南方。一个方块映射到一个 LEF 显示单位，数据库标度为 1000。这里借用 LEF 的 MICRONS 语法作为交换容器，一个方块没有物理微米含义。层名 MCYk 表示相对宏底面的第 k 格，层方向及线宽字段仅用于几何显示。

原始方块坐标为 `(x,y,z)`，下界为 `(x0,y0,z0)`，上界为 `(x1,y1,z1)`。MC 的 +Z 指向南方，所以 LEF 的纵轴需要反向。转换如下。

```text
U = x - x0
V = z1 - z
k = y - y0
LAYER MCYk
RECT U V (U+1) (V+1)
SIZE (x1-x0+1) BY (z1-z0+1)
```

同一 XZ 的不同高度端子仍位于不同层。导出器按层计算所有阻挡盒的并集，再精确扣除本层的引脚窗口。相邻窗口间剩余的阻挡材料会保留。对于支持 R0 与 MY 的宏，LEF 声明 SYMMETRY Y。额外一格 halo 属于实例放置间距，记录在注释中，不增加宏本体尺寸。实际 Minecraft 装配仍以原始三维抽象、器件方向与引线接入规则为准。每个文件自带抽象层定义，适合单宏独立读入，合并多个 LEF 时应只保留一份共同层定义。

## 接口与时间

SRAM 端口按 clk、we、addr、din、dout 顺序声明，ROM 端口为 addr、data。总线声明为 `[N-1:0]`，位宽为一的端口直接使用标量名。黑盒没有存储行为。仿真和等价验证使用同一宏的行为 RTL，两份同名模块应在不同的读取阶段使用。

Liberty 使用[标准的标量时序组和相关引脚](https://zao111222333.github.io/liberty-db/2020.09/reference_manual.pdf)。事件模型按标称 20 GT/s 换算，1 RT = 2 GT = 0.1 s = 100,000,000 ns。文件采用 `time_unit : "1ns"`，所以 70 RT 的时延写成 7,000,000,000 ns。服务器低于 20 TPS 时，游戏刻数不变，墙钟时间会延长。

| 路径或约束 | 条件及来源 |
| --- | --- |
| 地址到每个数据输出位 | read_rt。逐地址位保守建模，覆盖异步读，SRAM 的读路径不按 we 门控 |
| we 相对 clk 的建立和保持 | 对写使能本身无条件检查上升沿的 setup_rt、hold_rt |
| addr、din 相对 clk 的建立和保持 | we 为 1 时，分别检查数据的上升和下降变化 |
| clk 到 dout | we 为 1 的上升沿使用 clock_to_q_rt，该上界已含传播至外部接线柱的时间 |
| 时钟最小周期 | period_rt，针对 clk 上升沿 |

宏抽象中给出的时延是物理路径提取和保守时序预算的结果。所有同类端点采用共同的上界。Liberty 用零过渡时间表达离散事件，未测量模拟斜率、负载或功耗。内部写脉冲宽度与外部时钟最小周期含义不同，导出器不会将内部脉冲宽度误写成外部占空比要求。

## 可复核的工具检查

[回归用例](../tests/test_macro_export.py) 在临时目录从真实的非二次幂 13×7 ROM 和 SRAM 生成几何，并另用人工构造的小宏逐格核对负起点坐标、重叠阻挡区的并集、引脚开窗和各条条件时序弧。Yosys 可用时还会分别以 read_liberty 和 read_verilog 读入并链接一个顶层实例。OpenROAD 可用时，回归直接加载 LEF 和 Liberty，通过 OpenSTA 的路径报告核对读延时、写时钟到输出、建立时间、保持时间和最小周期。为确认约束确实生效，测试中给出了零外部输入延时以观察正保持时间约束。工具链接成功不能代替实体电路的逻辑证明与游戏内取样。
