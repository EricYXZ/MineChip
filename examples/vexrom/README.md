# VexRiscv 双井板 · 64 × 32 位可更换程序 ROM

从 [well.S](well.S) 或 [paired.S](paired.S) 开始。自研[两遍汇编器](../../src/rededa/synth/rv32_assembler.py)先确定标签的字节地址，再编码每条 RV32I 指令。每个字包含完整的 32 位机器码。没有帧表，显示器只接受 VexRiscv 提交的 Wishbone 字写。

## 用同一块板运行另一份程序

选用 **`vex_flash8`**。这块板把程序数据的 32 根线保留为独立输入，改动程序无需重新综合、布局或布线。原版世界内有 2,048 个存储位，某个位置有红石火把就表示 1，没有则表示 0。火把当前是否发光随地址变化。默认烧录生成可直接交付的投影和 NBT。选择世界输出时才会创建独立副本，保留原始主板和出厂世界。

| 目标 | 适合做什么 | 更换固件 |
| --- | --- | --- |
| `vex_flash8` | 使用同一套 CPU 和物理连线测试不同程序 | [烧录器](../../src/minechip/flash.py)只改副本的火把掩模与必要的原版更新刻 |
| `vex_rom8` | 复核早期固定镜像与上游完整核的对照 | 证明绑定出厂固件，改程序后需要重新构建 |

以下命令从仓库根目录运行。首次生成主板用 `uv run python -m examples.vexrom.flash_chip --out build/ember/flash8`。`LAYOUT_PROVED` 就能离线烧录。生成存档需先执行一次 `uv run minechip release build/ember/flash8 --no-install`，得到 `CLOSED` 出厂工程。首次烧录的目标文件夹必须是新路径且位于出厂工程之外。Windows 也可将固件拖到 [Burn-Ember.cmd](Burn-Ember.cmd) 上。

~~~powershell
uv run minechip flash build/ember/flash8 examples/vexrom/paired.S --out build/vexrom/paired
~~~

烧录器接受 1 至 64 个字。支持汇编 `.S`、`.asm`、逐行八位十六进制 `.hex` 或 `.mem`，以及逐字小端序 `.bin`。不足 64 个字时补齐 `addi x0, x0, 0`。`EXPORTED` 表示已经从投影与结构文件回读机器字。`exports/` 中依次是 `.litematic`、`.nbt`、结构分片 ZIP 和清单，另有 `firmware/` 和 `flash.json`。需要世界时，可给上述命令加 `--world`，也可以稍后运行 `uv run minechip flash build/ember/flash8 --out build/vexrom/paired --world`。后者保留原投影并新增 `vex_flash8.zip`、`changes.json`、`readback.json`。工具从修改后的世界区块逐字读回全部 64 个字，成功后记录 `BURNED`。这一步不启动游戏。

可选的下一条命令会**启动一次隔离的 Java 游戏**。保留原目录，省略源文件即可复用已烧录的副本。若原目录只有投影，`--check` 或 `--install` 会先补充世界。它先在停钟状态读取新首字，再只切换 RUN，采集每拍的灯、Q、字地址和数据。退出游戏后，Python 用已编译的开放 CPU 逐拍核对，成功后记录 `VERIFIED`。验收支持 4 到 4,096 拍，`paired.S` 的第二轮首帧在第 98 拍。

~~~powershell
uv run minechip flash build/ember/flash8 --out build/vexrom/paired --check 98
~~~

需要直接游玩时，可单独运行 `uv run minechip flash build/ember/flash8 --out build/vexrom/paired --install`，把新世界安装到本机存档目录。进入后先让红石稳定，手动时钟和八根输入拨杆都保持关闭，只开 RUN。看完后关闭 RUN，等待末次传播结束再退出。板钟远慢于游戏刻，首帧需要 12 个上升沿。启动期间空屏是正常现象。

**等待时间和负载。** 当前示例的板钟周期是 1,568 游戏刻，稳态采样延迟为 1,560 游戏刻。按原版每秒 20 游戏刻计算，从首次上升沿算到第一帧稳定约 15 分 40 秒，出厂程序到下一轮首帧约 2 小时 3 分。实际耗时还受掉速和暂停影响。只想查看效果时可先打开下文的离线回放，不会启动游戏。

要试出厂程序的拨杆功能，可用 `uv run minechip play build/ember/flash8 --rate 600` 打开限速试玩副本，输入 `/well edit` 画图，或输入 `/well play FC F3` 写入两条立即数。用 `/well pause` 停钟。600 是每秒游戏刻上限，不保证能达到，也不等同于电脑功耗。机器较慢时可把上限调到 200。普通存档使用实体拨杆，不提供这些命令。

### 怎样编写合法程序

[指令检查器](../../src/rededa/synth/rv32_profile.py)与[硬件取指保护](flash_open.sv)分别核对机器码。烧录前拒绝不支持的指令，包括填充区。若有人直接改动世界，硬件将取到的非法字替换为 `0x00000013`，即空操作。板上只有四个架构寄存器编号，`x0` 读出零，`x1` 到 `x3` 可写。顺序执行经过第 63 字后回到第 0 字。

| 支持的操作 | 操作数约束 |
| --- | --- |
| `addi rd, rs1, imm` | `rd`、`rs1` 均为 `x0` 至 `x3`，立即数为 −2048 至 2047 |
| `slli rd, rs1, shamt` | 同样的寄存器范围，移位量为 0 至 31 |
| `sw rs2, offset(x0)` | `rs2` 为 `x0` 至 `x3`，仅允许下表的五个显示地址 |
| `jal x0, label` | 目标为本页内四字节对齐的字节地址 0 至 252，也可使用相对字节位移 |

| 字节地址 | 128 盏灯如何响应一次总线写入 |
| --- | --- |
| `0x100` | 清屏，将数据位 3–0 和 7–4 依次装入左井的前两行 |
| `0x104` | 左井向下移动一行 |
| `0x108` | 将数据位 7–4 和 11–8 依次装入右井的前两行，左井保持 |
| `0x10C` | 右井向下移动一行 |
| `0x110` | 仅当底行八格全亮时，消去底行并将两井同时下移 |

如果希望玩家能在游戏中改图案，请把两条 `addi` 放到字 0 和 16。原有四个槽位分别覆盖这两条指令的低、高半字节，镜像控制继续生效。其他指令即使位于这两个地址也不会被补丁改动。完整的机器字、跳转和写屏顺序由烧录程序决定。

### 两份程序有什么差别

| 原生 RTL 观察 | [出厂程序](well.S) | [交替下落程序](paired.S) |
| --- | --- | --- |
| 两井初值 | F3、FC | FA、F5 |
| 实际控制流 | 左井先落地，右井再开始，字 34 跳回开头 | 字 2 直接跳到字 16，右、左两井交替下落 14 次，字 48 跳回开头 |
| 第一枚出现、两井落地、消行、第二轮首帧 | 第 12、82、84、94 拍 | 第 12、86、88、98 拍 |
| 有效取指、提交、写屏 | 43、36、32 | 47、37、32 |
| 存储火把 | 454 只 | 343 只，变动 50 个机器字、229 个位置 |

第二份程序在字 16 使用 `x2`，字 17 将它左移四位写入 `x3`。第 86 拍底部两行是 `FF 5A`，第 88 拍只剩底行 `5A`，到第 98 拍重新装载左井。两个固件在同一开放 CPU 上运行。上表的拍号从 1 开始，观察日志的 `edge` 从 0 开始。

### 在本地复核 CPU 和离线回放

~~~powershell
python -I -S examples/vexrom/flash_trace.py --compare --out build/vexrom/cpu-factory
python -I -S examples/vexrom/flash_trace.py --patch 0xFC 0xF3 --compare --out build/vexrom/cpu-panel
python -I -S examples/vexrom/flash_trace.py examples/vexrom/paired.S --compare --out build/vexrom/cpu-paired
python -I -S examples/vexrom/replay.py --project build/ember/flash8 --game --burn build/vexrom/paired --out build/vexrom/compare.html
~~~

[原生观察器](flash_trace.py)建立 CPU 时不使用程序内容。每拍按 CPU 的六个 PC 地址位读取机器字，再由独立的 RTL 求值器和综合图分别计算下一状态。日志记录真实的取指、提交、寄存器写回、总线写入和 128 位灯值。指令级模型在执行结束后做核对。命令行与烧录器共用输入格式和补齐规则。自定义程序建议用 `--edges 120` 指定观察拍数，否则默认等到第 32 次写屏。`--compare` 另跑未裁剪寄存器堆及功能单元的两态 VexRiscv 核，逐行对照事件。完整核的 PC 不限于本页，跨页顺序执行时不适用这一对照。

[离线回放](replay.py)把出厂程序、拨杆临时改写和已烧录副本放在同一个 HTML 中。程序 ROM 页可以查机器位、火把坐标、改动位置及前一拍稳态字如何对应当前取指。出厂与烧录副本分别核对归档和读回报告。只有带有完整运行证据的片段才显示游戏实测，CPU 内部事件来自原生 RTL。自定义拼块仅在本地预演出厂程序的显示命令。

[硬件派生脚本](socket.py)从固定版本的 [VexRiscv 两态源](../vexriscv/VexRiscv_redstone.v)生成[红石专用变体](VexRiscv_flash.v)，保留流水线、冒险处理、加法、移位停顿、跳转、寄存器写回和 Wishbone 写总线。它缩小寄存器堆与 PC，关闭 CSR、异常、加载等本板不支持的路径。硬件支持受限的 RV32I 指令子集。来源与授权见 [VexRiscv](../vexriscv/upstream/LICENSE.VexRiscv) 和 [LiteX](../vexriscv/upstream/LICENSE.LiteX)。

首次构建入口见 [flash_chip.py](flash_chip.py)。开放 CPU 的相位证明保留全部 32 路自由数据输入，与出厂程序分开。全零初态下，原始 467 个状态位投影为 438 个物理状态位。证明覆盖开放输入与目标逻辑的对应关系，完整核的逐行行为对照覆盖实际运行的测试程序。

### 一键对照新旧 VexRiscv 板

[ab.py](ab.py) 的第一条命令只需要源码与 Python 标准库。第二条读取两个已验收工程和烧录副本，附带 `--lab` 时再核对两次实测使用的计数器和停钟位置。两条命令都不会启动游戏或修改现有工程。输出请使用新目录。

~~~powershell
python -I -S examples/vexrom/ab.py --out build/vexrom/ab-native
python -I -S examples/vexrom/ab.py --old build/ember/vex8 --new build/ember/flash8 --game --burn build/ember/paired --lab build/lab --out build/vexrom/ab-game
~~~

前两组分别对照出厂 94 拍及拨杆写入 FC F3 后的 98 拍。两块板均检查游戏中 94 拍自动运行和前 16 拍手动运行。第三组中，旧板的固定程序无法替换，因此将完整两态核接到与新板相同的指令接口，对照新程序的 98 拍。旧板不计入这一组的游戏样本。

输出含中文 `README.md`、逐拍 `trace.csv` 和携带文件摘要的 `ab.json`。比较器按上升沿核对输入、有效取指、提交、寄存器写回、总线写入和 128 盏灯。状态位翻转、游戏刻间隔及游戏采样范围分别列出。此次两块板的出厂实测显示，方块数从 540,213 减到 482,137，同一轮的方块状态变化从 3,640,578 增到 4,212,284。中继器变化增加了 578,809 次。比较时应同时关注空间、单刻峰值和整轮耗时。

## 固定镜像基线 vex_rom8

本节及下方各节用于复核旧版板卡。两块板共享[汇编命令](assembler.py)、出厂机器码与显示协议。

### 汇编与读取

从仓库根目录运行。下列命令使用 Python 标准库和仓库内的自研 RTL 实现，不需要外部编译器，也不会启动游戏。

~~~powershell
python -I -S examples/vexrom/assembler.py examples/vexrom/well.S --out build/vexrom/assembly
python -I -S examples/vexrom/source.py
python -I -S examples/vexrom/generate.py --out build/vexrom/boot
python -I -S examples/vexrom/generate.py --patch 0xFC 0xF3 --out build/vexrom/changed
~~~

| 文件 | 内容 |
| --- | --- |
| [program.hex](program.hex) | 64 行，每行八个十六进制数字，按 ROM 字地址递增 |
| `program.bin` | 256 字节，逐字小端序。第一个字 `0x0F300093` 的四个字节依次为 `93 00 30 0F`。只随构建输出 |
| `program.lst` | ROM 字号、PC 字节地址、机器码、汇编源行号和指令 |
| [program.sv](program.sv) | 完整的组合逻辑模块 `program_rom`，6 位字地址和 32 位数据。无需初始化文件读取机制 |
| `rom-reads.csv` | 每次有效取指的边沿、完整 PC、ROM 字地址、原始机器字、四个补丁有效位和实际送入 CPU 的机器字 |

汇编器接受 `addi rd, rs1, imm`、`slli rd, rs1, shamt`、`sw rs2, imm(rs1)`、`jal rd, label` 或 `jal rd, byte_offset`。寄存器写作 `x0` 至 `x31`。支持十进制、十六进制、二进制常数，`#`、`;`、`//` 行注释和跨行 `/* ... */` 注释。立即数和位移越界、未定义标签、重名标签及非四字节对齐跳转均会报告行号。

### 机器码和地址

| ROM 字地址 | PC 字节地址 | 机器字 | 作用 |
| ---: | ---: | --- | --- |
| 0 | 0 | `0F300093` | 将左井图案 F3 装入 x1 |
| 1 | 4 | `10102023` | 写入左井起始图案 |
| 2–15 | 8–60 | `10002223` | 14 次左井下落 |
| 16 | 64 | `0FC00093` | 将右井图案 FC 装入 x1 |
| 17 | 68 | `00409093` | x1 左移四位 |
| 18 | 72 | `10102423` | 写入右井起始图案 |
| 19–32 | 76–128 | `10002623` | 14 次右井下落 |
| 33 | 132 | `10002823` | 检查底行，填满时消除 |
| 34 | 136 | `F79FF06F` | `jal x0, start` 跳回地址零 |
| 35–63 | 140–252 | `10002623` | 与早期版本一致的跳转后预取区 |

`.pad 64, sw x0, 268(x0)` 明确把存储体填到 64 个字。VexRiscv 在跳转生效前还会读取字 35、36、37。这三次取指保留在日志里，指令在提交前被清除。

### 固定镜像的物理接口和游戏内改写

[板级 RTL](board.sv)将 CPU 的 `pc_word[5:0]` 送入程序 ROM。六个地址位依次来自 `cpu.iBus_cmd_rData_pc[2]` 到 `[7]`。上电时四个有效位全为零，默认图案直接取自 ROM。硬件保留 32 × 32 位寄存器堆，八个拨杆、手动时钟和 128 个灯的接口沿用[双井板](../vexriscv/README.md)。

同时打开 `reset` 和 `prog`，在上升沿把 `nibble[3:0]` 写入 `slot` 选择的寄存器，同时置位相应有效位。槽 0、1 分别覆盖字 0 的第 20–23、24–27 位，槽 2、3 对应字 16 的相同位置。只写一行时，其他行继续使用原 ROM 数据。写零也生效。普通复位保留补丁。关闭复位后，`prog` 和 `slot` 还能在下一次取指时镜像所选图案的上行。

改写为 FC、F3 后，PC 0 读出的原始字仍为 `0F300093`，而 CPU 收到 `0FC00093`。这是读数据通路上的补丁，ROM 存储的字保持不变。若要改变整段指令，请修改汇编源，在新构建目录生成镜像，重新编译并验证物理版图。已有版图绑定的是原先的程序镜像。

[开口版本](open.sv)将同一个 ROM 读口替换成独立的 `rom_data[31:0]` 输入，供物理阵列连接和独立核对使用。其余 CPU、补丁和显示逻辑完全相同。[源文件接口](source.py)提供 `sources()`、`open_sources()`、`TOP`、`DEFINES`、`ADDRESS_Q` 与 `words()`。两个板级文件都从已固定的适配器按字节复现。CPU 来源、MIT 许可与两态选择见 [VexRiscv 说明](../vexriscv/README.md#源码许可与两态适配)。

### 固定镜像的验证边界

[观察器](observe.py)从电路读取取指、提交、寄存器写回及 MMIO。每拍核对原生参考模型与综合图的 2,057 个状态位，另行观测真正的 ROM 地址、原始字、补丁有效位及 CPU 指令输入。指令模型只在电路运行后检查结果。

出厂 94 拍，改写 98 拍，两组各有 43 次有效取指、36 条提交和 32 次写屏。它们与此前使用上游四态 VexRiscv 验证的[外部事务记录](../vexriscv/evidence/icarus.txt)逐行一致。该对照验证可观察行为。物理火把阵列、连线和游戏读取仍需各自的版图与实测证据。

~~~powershell
uv run python -m pytest -q tests/test_vexrom_source.py
~~~
