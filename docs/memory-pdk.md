# 可复用存储母版

打开存储宏库（本机 `build/memory-pdk/index.html`） · 下载 15 份完整母版（本机 `build/memory-pdk/exports/macros.zip`） · [规格清单](../src/minechip/pdk/library.json) · 各规格接入 RTL（本机 `build/memory-pdk/use`）

## 三种写法

**行为推断**适用于希望 RTL 和工艺解耦的设计。声明一维数组，在同一个正沿写入，用连续表达式异步读。参考 [behavioral_cpu.sv](../examples/processor/behavioral_cpu.sv)，同一设计中可从常量代码映像、双读寄存器堆和数据数组分别推出三块存储。非二次幂数组请明确保护越界访问。推断器只有在能保持原始语义时才使用硬宏。

**参数化实例**适用于已知接口而尚未冻结几何的情形。以下顶层可以直接编译。先把代码保存为 `scratch.sv`，也可以在设计台的存储向导里自动生成。

```systemverilog
module scratch(
    input  wire       clk, we,
    input  wire [3:0] waddr, raddr0, raddr1,
    input  wire [6:0] din,
    output wire [6:0] dout0, dout1
);
    minechip_sram_2r1w #(.DEPTH(13), .WIDTH(7)) bank (
        .clk(clk), .we(we), .waddr(waddr), .din(din),
        .raddr0(raddr0), .raddr1(raddr1), .dout0(dout0), .dout1(dout1)
    );
endmodule
```

**固定母版**适用于需要冻结接口并逐次复用实物的情形。直接写模块名和实例名，参见 [digit_history.sv](../examples/macros/rtl/digit_history.sv)。它将库中的 `rom_digit_segments`、`sram_2r1w_8x8` 与环形寻址和显示逻辑一起综合。只有未在源码中声明、名称匹配本地库的普通实例才会自动绑定。要使用其他目录，自行在命令行显式指定 `--library`。显式库优先。

| 模块 | 每字地址 | 数据与控制 | 读写语义 |
| --- | --- | --- | --- |
| `minechip_rom` | `addr` | `data`、参数 `INIT` | 异步读取掩模，地址零使用 INIT 最低有效字 |
| `minechip_sram` | `addr` | `clk we din dout` | 读写共用地址 |
| `minechip_sram_1r1w` | `waddr raddr` | `clk we din dout` | 写一行的同时可以读另一行 |
| `minechip_sram_2r1w` | `waddr raddr0 raddr1` | `clk we din dout0 dout1` | 两路读同一份真实状态，时钟正沿写入 |

SRAM 的读口为组合输出，写入条件是有效地址、写使能和上升沿。同一拍另一个寄存器从被写地址采样时读的是旧值，写窗关闭且传播结束后异步口反映新值。新建世界起始状态为全零。外部同步复位只执行 RTL 描述的操作，不隐式抹除整个 SRAM。仍兼容已有的 `rededa_*` 实例名。

## 尺寸和时序

`DEPTH` 必须是大于等于 2 的整数，`WIDTH` 至少为 1 位。单母版设置了 4096 行、512 位字宽、65,536 总位数的资源上限。它们是进入生成器的边界。实际可实现规模还受到世界高度、加载区块数、组合路径与写入窗口约束。超出条件会拒绝签核。

每个母版导出局部整数坐标、每位的引脚与插座、禁布体积、朝向、材料、时序约束、逻辑模型与独立证明。可按 R0 放置或按 MY 镜像。母版本体不带玩家拉杆、灯和独立振荡器，外围电路负责最终连接。

| 母版示例 | X × Y × Z | 方块数 | 已证端点 |
| --- | --- | ---: | ---: |
| 5 × 3 SRAM 1RW | 33 × 21 × 36 | 1,339 | 18 |
| 13 × 7 SRAM 1RW | 53 × 21 × 68 | 5,574 | 98 |
| 32 × 16 SRAM 1RW | 93 × 21 × 144 | 25,573 | 528 |
| 8 × 8 SRAM 1R1W | 53 × 21 × 48 | 4,134 | 72 |
| 8 × 8 SRAM 2R1W | 65 × 25 × 49 | 6,529 | 80 |
| 16 × 17 扫描程序 ROM | 49 × 13 × 41 | 2,312 | 17 |

## 生成、导入和复核

```powershell
python -m minechip macro sram_2r1w --name rf13 --depth 13 --width 7 --out build/rf13
python -m minechip masterbook --spec src/minechip/pdk/library.json --out build/new-masters --reprove
python -m minechip examples/macros/rtl/digit_history.sv --library build/new-masters --offline --out build/stock-chip
python -m minechip masterbook --check --reprove
```

批量规格在清单中定义，可限定模块名，也可用 `image` 指定相对清单的 ROM 文件。单个掩模的命令行接口接受 `--image` 和 `--radix 2` 或 `--radix 16`。图册会生成 `use/chip_*.sv` 接入文件。同一命令还会生成 `index.html` 和 `exports/macros.zip`。接入芯片后，其 `library.json` 里的 `source` 标明是 `imported`、`generated` 还是 `cached`，并记录实际使用的母版摘要。

`masterbook --check --reprove` 逐一根据几何提取网表，与真实端口及逻辑模型核对，按归档引擎重建参考与等价性证明。新库默认使用 `redproof-native`，历史 `yosys-z3` 库按其原流程复核。另检查 LEF、Liberty、黑盒、SVG、物料与图册。已交付库中的 15 个母版共验证 1,750 个端点。母版证明不代替集成后的整片证明与实机运行。

[宏交换格式](macro-export.md) · [数组推断](arrayinfer.md) · [双读单写](multiport.md) · [常量 ROM 推断](rominfer.md)
