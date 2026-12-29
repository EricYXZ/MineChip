# 无粉掩模 ROM

[ROM 编译器](../src/rededa/pnr/rom.py) 把一条地址总线和任意多条组合输出实现为原版红石阵列。每个地址位有独立的西侧拉杆，每个输出位有独立的东侧接线柱与红石灯。重复位、常量位也保留自己的实体端子。数据固化在阵内的红石火把位置，建成后由方块本身完成译码、读取与传输。整块 ROM 没有红石粉、观察者、命令方块或运行时查表脚本。

## 从原始 RTL 生成

在 MineChip 目录运行，需有可调用的 Yosys 和 Python 的 z3-solver。任选一个新目录存放本次证据，已有 report.json 时工具会拒绝覆盖。

```powershell
python -m rededa.rom rtl examples/memory/rom/hex_font16.sv --out build/font_rtl
python -m rededa.rom rtl examples/memory/rom/display64.sv --out build/display_rtl
python -m minechip check build/display_rtl examples/memory/rom/display64.sv
```

- [hex_font16.sv](../examples/memory/rom/hex_font16.sv) 以 `$readmemh` 从 [hex_font16.mem](../examples/memory/rom/hex_font16.mem) 读取十六进制字形。把 `digit[3:0]` 拨为 2，七段码 `segments[6:0]` 应为 0x5B，偶校验位 `parity` 为 1。低七位从 bit 0 开始依次对应 a 至 g 段。
- [display64.sv](../examples/memory/rom/display64.sv) 直接用整除、取余、case 和异或描述一个 0 至 63 的显示译码器。六位输入 `number` 驱动四组八位输出，依次为个位七段码 `units`、十位七段码 `tens`、压缩 BCD 码 `bcd`、格雷码 `gray`。小于十时十位熄灭。输入 42 时四组读数依次为 0x5B、0x66、0x42、0x3F。可与独立的 [display64.hex](../examples/memory/rom/display64.hex) 逐字比较。

原始 HDL 端口名、下标和位序保留到展牌、探针与形式证明。每条总线从声明的最低有效位开始排列，例如 `[4:6]` 从下标 6 开始。多个输出总线按 Yosys 的原始端口顺序连接，第一个输出端口放在镜像最低位。具体次序记录在 layout.json 的 `macro.address_order` 与 `macro.word_order`。镜像文件按正常十六进制书写，测试程序的左右顺序则与现场引脚一致。

### 推断范围

这里按功能判断一个模块能否整块映射到 ROM。只要顶层有一个输入端口、至少一个输出位、没有可见状态、不含双向口且每个地址都有确定的二值结果，就可以尝试。可传多个有序源文件、`--top`、`-P NAME=整数`、`-I 目录` 和 `-D 宏名=值`。暂不在包含多路输入或状态机的大模块中搜索局部 ROM 子图。通用后端仍可用于此类设计。

在展开地址前，工具先检查字级端口和存储器，再从独立金网表进行位并行求值。每个位用两个集合分别表示可能为 0 或 1 的地址，内部未知值只有在能影响输出时才会使推断失败。若 K 位地址需要枚举 2 的 K 次方个取值，推断会先检查 K，再计算表大小，超限直接报错。默认 `--max-address-bits 8`、`--max-table-bits 16384`，可分别提高到 10 和 65536。输出总宽最多 256 位，输入 RTL 内存总位数也受表预算限制。另有 32 MiB 字级网表、十万门及 16,777,216 次门乘地址求值的硬上限。提取后重新读取原始 RTL 进行独立 SAT 比较，不把推断表当作证明的参考。

### 打包相对镜像

`$readmemh`、`$readmemb` 的第一个参数应为字面量相对路径。镜像应位于引用文件的同级目录或其子目录，也须在显式传入的 RTL 源目录中。支持 .hex、.mem、.memh 和 .memb，路径中使用正斜杠。每个依赖不超过 4 MiB，合计不超过 16 MiB。请在分发源工程时保留原来的相对目录结构，特别是字形例子的 .sv 与 .mem 应同时提供。单独复制 input.sv 不能替代原始依赖文件。证明目录中 `formal/gold.assets.json` 记录字面路径、实际副本名、字节数和 SHA-256。重放 `gold.ys` 时需保留同目录的这些副本。

## 从已有镜像生成

```powershell
python -m rededa.rom examples/memory/rom/hex_font16.mem --width 8 --out build/font_image
python -m rededa.rom examples/memory/rom/display64.hex --width 32 --out build/display_image
```

这种入口生成可综合的 case 参考模块和默认的 `addr`、`data` 引脚。镜像以空白分隔无符号字，默认十六进制。二进制文件加 `--radix 2`。支持 0x 或 0b 前缀、下划线、十六进制 `@地址`、行注释 `//` 与 `#`、块注释 `/* ... */`。指定 `--depth` 可固定总字数。空洞默认补零，超位宽、重复写地址、超出指定深度、未知值和空文件均报错。非二次幂深度的剩余地址编码输出零，深度一仍留一位地址拉杆。

两种入口都支持 `--base 68` 指定底层 Y、`--no-merge` 禁止相邻地址合并、`--no-display` 只建电路、`--timeout-ms` 调整 SAT 总预算。推断入口的预算与镜像入口的数据大小彼此独立。直接使用大镜像时需要考虑可用内存、区块加载范围和最大传播延时。

## 物理读法

西侧接线柱为黄绿色，拉杆连在接线柱外表面。东侧每个黄色接线柱由末级中继器直接强充能，旁边的灯显示读数。接入其他电路时，可从接线柱上方或空闲的侧面用中继器读取，新增线路需重新检查相邻耦合。操作时保持地址不变，等待所有位稳定再读取。地址切换途中可能出现短暂中间值。

| 高度相对底层 | 元件与功能 |
| --- | --- |
| 0、1 | 地址接线柱和火把得到地址位的真、反两条支路 |
| 2 | 青色导体和中继器沿 X 分发地址，按实际负载截短 |
| 3 | 选中的地址支路向上反相，产生该位不匹配信号 |
| 4 | 沿 Z 的蓝色行线汇合不匹配信号，橙色方块标出译码接点 |
| 5 | 写入 1 的交叉点放置火把，当这一行没有不匹配位时点亮 |
| 6 | 沿 X 传输输出，黄色掩模标出下方的编程火把，每一位都单独接至边界 |

对每条行线，`(addr & care) == value` 时，其 `mask` 中的 1 会送到对应位线。合并器从非零字开始，在仅一位地址不同、且两行数据掩模之一包含另一行时，将公共位提到忽略此地址位的共享行。原行只保留剩余位，空行删除。每轮优先减少行数，再减少写 1 的交叉点数。由此同一地址的每个置位输出仅有一条匹配路径。不同输出仍可由多个匹配行共同给出。可在 layout.json 的 `macro.cubes` 核对实际 X、care、value 和 mask。选择 `--no-merge` 时，每个非零地址对应一条独立行。全零行始终省略，未使用的引脚仍保留。

若压缩后有 R 行、N 个地址位和 W 个输出位，本体按 X、Y、Z 的外框为 `(2×max(1,R)+5) × 7 × (4N+2W−1)`。展台另行统计。下表为两个随附样例的默认离线结果，延迟单位为红石刻 RT，1 RT 等于 2 个游戏刻 GT。

| 模块 | 本体尺寸 | 方块数 | 编程火把数，合并前 → 合并后 | 最长路径 | 建议等待 |
| --- | --- | ---: | ---: | ---: | ---: |
| hex_font16 | 37 × 7 × 31 | 1,523 | 86 → 66 | 35 RT | 98 GT |
| display64 | 133 × 7 × 87 | 15,354 | 910 → 893 | 109 RT | 246 GT |

默认合并是有界的局部优化，不保证达到最小面积。例子中两块数据均无重复整字，压缩主要减少交叉点。若 64 个字都为 0x81，只需要一条常匹配行和两个编程点，本体宽度为七格。两种样例的功能和结构由[回归测试](../tests/test_rom.py)检查。

## Python 调用与签核

```python
from pathlib import Path
from rededa import rom, lvs

src = Path("examples/memory/rom/display64.sv")
table = rom.infer(src, "display64")
layout = rom.make(list(table.words), table.width, top="display64",
                  input_names=table.inputs, output_names=table.outputs)
graph = lvs.extract(layout)
report = rom.build_rtl(src, "display64", Path("build/rtl_demo"))
assert report["formal"]["status"] == "PROVED"

data = rom.read_mem("examples/memory/rom/hex_font16.mem", 8)
visual = rom.make(data, 8)
reference = rom.verilog(data, 8)
rom.build(data, 8, Path("build/image_demo"), top="font")
```

- `make` 只给出版图。`build` 与 `build_rtl` 还会写出实际材料、端口、版图、物理提取网表、独立证明、每个地址的输入向量、施工与测试文件和 index.html。编程点坐标上的火把决定实际结果，配色、网名和掩模元数据都不能替代电气检查。
- 将原始 RTL 送入[参考前端与等价检查](equivalence.md)，检查每一位的全部二值组合。镜像模式还逐地址校验独立 RTL 读数与源字的关系。测试会在地址 2 的 bit 0 增加一支错误火把，确认反例能回溯到该坐标。另有污染推断表的测试，确认错误的推断不能通过原始 RTL 的证明。
- 离线结果保留 `game.status = NOT_RUN`。已配置本项目 Java 26.4 测试环境时，可执行 `python -m minechip release build/display_rtl --no-install` 构建世界、重新加载、遍历地址并进行[存档读回审计](anvil.md)。实机测试会在最后再读一次地址零，故 64 字 ROM 每轮有 65 次采样。以本次对应 report.json 中的实机状态为准。

```powershell
python -m pytest -q tests/test_rom.py tests/test_formal.py
```
