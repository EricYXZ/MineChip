# PicoRV32 红石处理器

[新版裸 die](../../docs/stacked-results.md)可用 `uv run python -m examples.picorv32.build --stacked --out build/pico-stacked --world --runs 2` 重建。这个入口检查[已签核的布线坐标](evidence/stacked/route.json)，再从原始 RTL 生成完整工程。要从零搜索布局，请按[布线复现步骤](../../docs/stacked-decks.md)运行。新版 34 个接点的坐标见[引脚表](evidence/stacked/pin-map.json)。

当前[分簇工程](pico_board_clustered.minechip)输出一颗带近存阵列的裸 die。使用 `uv run python -m examples.picorv32.build --clustered --out build/pico-die --world` 构建并签核。输出端口名称仍为 `panel[0]` 至 `panel[23]`，实际由寄存器旁的独立中继器引出。请按 `pin-map.json` 接线。下文的显示板操作仅适用于原版和紧凑版。新工程的换码与实测步骤见[验收记录](../../docs/next-eda-results.md)。

[紧凑版工程](pico_board_compact.minechip) · [原版工程](pico_board.minechip) · [板卡 RTL](pico_board.sv) · [上电程序](boot.S) · [可改写程序](ram.S) · [内核来源与许可](upstream/COPYING)

这块板把 PicoRV32、指令 ROM、可执行 RAM、总线握手、拨杆输入和 24 盏输出灯放在同一片红石电路上。CPU 从地址 0 取指，通过 `sw` 向 `0x200` 写灯。上电程序和拨杆程序都由板上的 CPU 执行。游戏内不需要辅助程序逐拍提供指令。

**紧凑版**使用相同的源文件、接口、存储容量和两组启动程序。请参阅[新版实测与复现步骤](../../docs/compact-picorv32.md)。以下坐标、游戏刻数和原始实验数据对应原版工程。使用新版存档时按生成的 `pin-map.json` 定位，手动操作请遵守新版 `closure.json` 中的 `timing.sample_gt` 等待时间。

## 第一次运行

如果拿到的是 **PicoRV32-RAM.zip** 演示存档，进入后已经显示 `0322`，所有拨杆都已关。只开 RUN，再过 12 拍就会显示 `0323`。第一行的 RAM 灯仍然亮，因为 BOOT 只在复位时采样。要回到 ROM，请停钟再按下文执行同步复位。

在 Minecraft Java 26.4 的存档目录下解压已经验收的 **pico_board.zip**，使新世界目录的下一层直接包含 `level.dat`。保留原有存档，遇到同名目录请换新名字。进入世界后等区块加载完毕，面向北侧操作台，**保持其他拨杆全部关闭，只打开 RUN**。出发点约为 `341 65 -38`，朝南看。第一拍自动复位，首行第三盏灯从第二拍起点亮。

| 从上电算起的上升沿 | 下四行的灯值 | 程序刚执行的操作 |
| ---: | --- | --- |
| 13 | `00A5` | 写入第一个种子 165 |
| 22 | `005A` | 写入第二个种子 90 |
| 61 | `00FF` | 将两数和 255 写进 RAM，读回后送到灯 |
| 100 | `0159` | 用 90 与 255 算出下一项 345 |

表中 D0 到 D3 均为 0。前 62 拍是自动时钟验收序列，第 100 拍可用下面的 RTL 仿真复现。循环每 39 拍计算一次 `前两项之和 + 四位拨杆值`，内部按 32 位无符号数回绕，灯显示低 16 位。以 D0、D3 同时开启为例，输入为 9，第 61 拍应显示 `0108`。

**实物很慢。** 一个自动周期为 3,616 游戏刻（GT），在 20 TPS 时约 180.8 秒。首次写灯约需 39 分钟，实际时间随服务器速度变化。观察时可以打开生成的 `PicoRV32.html`，选择两种启动方式，按左右方向键单步或点“下次写灯”。页面不联网，点击任意灯可查引脚和坐标。

### 灯阵与拨杆

面对操作台，灯阵从左上角 `panel[0]` 开始，按行读完 4 列 × 6 行。左上角在 `344 87 -18`，列向右 X 减 2，行向下 Y 减 2。

| 行 | 左一 | 左二 | 左三 | 左四 |
| --- | --- | --- | --- | --- |
| 1 | 异常 TRAP | RAM 模式 | 复位已释放 | 每次成功取指翻转 |
| 2 | 地址位 5 | 地址位 4 | 地址位 3 | 地址位 2 |
| 3 | LED15 | LED14 | LED13 | LED12 |
| 4 | LED11 | LED10 | LED9 | LED8 |
| 5 | LED7 | LED6 | LED5 | LED4 |
| 6 | LED3 | LED2 | LED1 | LED0 |

第二行是最近一次取指的字地址低四位，包含预取，可能领先于执行中的 PC。下面四行每行一个十六进制数字，灯从左到右的权重是 8、4、2、1。看到 `0000 / 0000 / 1010 / 0101` 就是 `00A5`。

| 面板 | RTL | 默认坐标 X Y Z | 用法 |
| --- | --- | --- | --- |
| RUN | 板载环振 | `320 70 -18` | 自动运行，单步前先关 |
| STEP / CLK | `clk` | `315 70 -18` | 手动上升沿触发，自动运行时保持关 |
| RESET | `reset` | `352 66 -18` | 高电平同步复位，至少一拍，保留 RAM |
| WRITE | `prog` | `350 66 -18` | 与 RESET 同开时每拍写入 4 位 |
| BOOT | `boot_ram` | `348 66 -18` | 复位时采样，关选 ROM，开选 RAM |
| STALL | `stall` | `346 66 -18` | 阻止总线握手，已发出的访问等待应答 |
| D0、D1、D2、D3 | `nibble[0..3]` | X 分别为 344、342、340、338，Y 66，Z −18 | 权重分别为 1、2、4、8 |

手动模式下，关闭 RUN 并等信号稳定。每次设置数据后至少等待 4,710 GT，再把 STEP 从关切到开，等待 4,710 GT，关回 STEP 并再次等待 4,710 GT。20 TPS 下每段约 235.5 秒。等待时不要改动输入。重新从 ROM 运行时，关闭 BOOT、WRITE、STALL 和四个数据拨杆，只开 RESET 单步一拍，再关 RESET，最后开 RUN。热复位不会清空所有通用寄存器，程序应先初始化要使用的值。

## 用拨杆换程序

[ram.S](ram.S) 用 x17 从 `0321` 开始计数。写不满一个 32 位字不会改变对应的 RAM 字。写满 8 字后装载地址回绕，超出部分会覆盖开头。

1. 停钟并关 STEP、STALL、WRITE，开 RESET 和 BOOT，单步一拍，将装载地址归零。
2. 保持 RESET 和 BOOT，打开 WRITE。按下表从上到下、从左到右送入数据，每个十六进制数单步一拍。每个指令字都从最低四位开始。
3. 关 WRITE，D0 到 D3 归零，保持 RESET 和 BOOT 再单步一拍。关 RESET，继续保持 BOOT。待信号稳定后打开 RUN。

| 字节地址 | 32 位机器字 | 依次拨入的 8 个数 |
| --- | --- | --- |
| `00` | `32100893` | `3 9 8 0 0 1 2 3` |
| `04` | `21102023` | `3 2 0 2 0 1 1 2` |
| `08` | `00188893` | `3 9 8 8 8 1 0 0` |
| `0C` | `FF9FF06F` | `F 6 0 F F 9 F F` |

不插入等待时，从开始编程起第 46、58 拍分别写出 `0321`、`0322`。工程自带的 60 拍验收激励在第 37、38 拍拉高 STALL，第一次取指保持两个等待周期，因此改在第 48、60 拍写出这两个数。激励每行的八位按 RESET、WRITE、BOOT、STALL、D0、D1、D2、D3 排列。自动时钟和 STEP 由 MineChip 单独驱动。

### 存储映射

| 字节地址 | 访问方式 |
| --- | --- |
| `0000–00FF` | ROM 模式下的只读指令区，64 × 32 位，未用位置填充 `jal x0, 0` |
| `0000–001F` | RAM 模式下映射到下方同一组 8 个可读写字。该模式下 `0020–00FF` 不再映射 ROM |
| `0100–011F` | 8 × 32 位读写 RAM，支持字节写使能。RAM 启动时写这里也会改动相应的指令 |
| `0200–0203` | 低 16 位为输出灯寄存器，可读回，写入遵循字节使能 |
| `0204–0207` | 低 4 位读出 D0 到 D3 |
| 其他 | 读零、忽略写入。取到非法指令会触发 TRAP |

更换 RAM 镜像无需重布线。内置小汇编器接受 `addi`、`slli`、`add`、`lw`、`sw`、`jal` 和标签。使用其他 RV32I 指令时可传入 1 到 8 个小端 32 位字的 `.bin`，或每个机器字恰好 8 个十六进制字符、以空白分隔的 `.hex` / `.mem`。更换固定 ROM 则需重编译。

## 在 MineChip 里复现

从仓库根目录执行，环境见[本地配置](../../docs/runtime.md)。使用包含 `banked` 选项的当前源码版工作台。Windows 下可运行以下命令，或把 [pico_board.minechip](pico_board.minechip) 拖到 RTL 工作台。工程内嵌三个 RTL 输入、物理设置和完整手动激励。

```powershell
.\MineChip.cmd --open examples\picorv32\pico_board.minechip
```

也可用下列命令从源码构建。新建输出目录请选空目录。第一组操作无需启动游戏，`--icarus` 对照需要本机的 Icarus Verilog 与 vvp。

```powershell
uv run python -m examples.picorv32.prepare
uv run python -m examples.picorv32.simulate --edges 100 --out build/pico-boot.csv
uv run python -m examples.picorv32.simulate --ram examples/picorv32/ram.S --edges 26 --icarus
uv run python -m examples.picorv32.firmware examples/picorv32/ram.S --out build/pico-loader
uv run python -m examples.picorv32.qualify --icarus --out build/pico-checks
uv run python -m examples.picorv32.build --out build/picorv32
uv run python -m examples.picorv32.build --compact --out build/pico-compact
uv run python -m examples.picorv32.replay build/picorv32 --out build/picorv32/PicoRV32.html
```

工程中的 `exports/` 含 Litematica 投影、Java 结构 NBT、结构分片包、拼装数据包、备料与加载指引。这块芯片超过原版单个结构方块的 48 格边长。需要手工施工时请用分片包或数据包，按 `construction.txt` 保持全片区块加载，在空白位置施工。重新定位应使用 [MineChip 的导出坐标选项](../../docs/implementation.md)。投影不包含完整世界的区块加载票据。

安装游戏测试环境后可分步生成独立世界。使用下列命令会操作隔离的测试世界，保留玩家存档。也可以在空目录上直接运行 `python -m examples.picorv32.build --out build/pico-new --world`。

```powershell
uv run minechip release build/picorv32 --runs 2 --no-install
uv run minechip verify build/picorv32 --rtl
uv run python -m examples.picorv32.replay build/picorv32 --game --out build/picorv32/PicoRV32.html
```

只有 `closure.json` 为 `CLOSED` 且世界校验通过时，回放才接受 `--game`。总线事务是由同一份 RTL 在上升沿前求出的，游戏比对的是沿后全部状态位和灯。若要重用这次的最终布线，在构建时指定 `--floorplan build/picorv32/route.json` 并使用新的输出目录。MineChip 会重新综合、校验接点和电路摘要。修改 RTL 后应重新布局。

用以下命令可另外生成开箱即亮的 RAM 演示存档。它在原始世界的副本上用拨杆写入程序，最后把 BOOT 关回去并保持停钟。脚本重新解压演示 ZIP，核对磁盘中的方块、灯和寄存器，在实际操作输入前读出所有 Q 位，继续计数，再复位回 ROM。演示存档的独立结果写入 `demo.json`。

```powershell
uv run python -m examples.picorv32.demo build/picorv32 --out build/picorv32-demo
```

## 设计与验证范围

- [原始 PicoRV32](upstream/picorv32.v) 来自 [YosysHQ 固定提交](https://github.com/YosysHQ/picorv32/tree/ef203c2b0a3fb793280f5114941416c425c5b461)。[prepare.py](prepare.py) 校验 SHA-256 后生成[两态内核](picorv32_redstone.v)，保留译码器、ALU、移位器、寄存器、总线控制和 CPU 状态机。固定参数移除关闭的分支、调试与断言，显式展开读口，用组合线表达时钟块内的临时量，将无关的 X 选择为零。可用 `uv run python -m examples.picorv32.prepare --write` 重新生成。
- RV32I 配置有 32 位数据通路，x0 恒零，x1 到 x31 共 992 个可写位。寄存器组单读口，使用迭代移位。开启非法指令与非对齐异常，关闭 M、C、PCPI、IRQ 和性能计数器。上电采用全零停钟态。ROM 由组合逻辑实现，RAM 由寄存器组成。
- [build.py](build.py) 使用 MineChip 原生 HDL、parity 映射、`banked` 分层和折叠网格、H 树时钟、关键回传和 RedProof。将写入选择器分组分层，限制同层扇出，按位对齐完整字，同时保留面板锁定的位置。布线先缩短相邻层之间的走线，再拆分冲突轨道。分层只改变组合逻辑的物理位置，CPU 没有增加流水拍。
- 默认参考版图有 2,610,171 个电路方块，尺寸 640 × 155 × 605（X、Y、Z），34 层，1,779 个状态位，24 个输出。RedProof 对匹配初态、信号稳定、每步一次上升沿的两态模型检查全部 1,803 位。DRC、LVS、时序和等价证明分别记录在 `closure.json` 与 `formal/equivalence.json`。这是适配 RTL 对物理提取电路的证明。
- [bench.sv](bench.sv) 还让未改动的上游内核接收相同的总线应答，逐拍比较请求、写入、异常和寄存器，再核对适配 RTL 与 MineChip 的全部状态和输出。[资格测试](qualify.py) 覆盖 ROM 62 拍、拨杆编程 60 拍、四位输入为 9 的 178 拍和 [12 段独立测试](checks.S) 的 1,632 拍，共 1,932 拍。这组测试是有限的上游对照，不构成任意程序下的上游等价证明。
- 游戏验收从未运行程序的停钟世界开始，核对存盘后的电路，然后操作 RUN，检查 62 拍及暂停恢复。手动部分从同一干净世界独立加载两次，每次核对初态和 60 拍的输入建立、上升沿、下降沿，共 181 个样本。交付世界保持停钟，用户可以从第一拍开始。

重新生成 ROM 用 `uv run python -m examples.picorv32.firmware --write-rom`，更新工作台快照用 `uv run python -m examples.picorv32.build --write-project`。参考测试固定了示例程序的写灯值与拍号，更换示例时需要同步更新对应预期。

### 可选的内核单拍等价证明

在装有 Yosys 的环境中运行以下命令。此对照独立于 MineChip 的原生综合与 RedProof 签核。参考环境使用 Yosys 0.67。

```powershell
uv run python -m examples.picorv32.equivalence --out build/pico-equivalence
```

[比较脚本](equivalence.py)和[接口封装](proof_wrap.sv)分别展开上游与红石版内核。对照使用 Verilog 的分支优先级，从上游临时副本移除 16 处含 `parallel_case` 的综合提示，保留所有行为语句。在任意设置译码寄存器时，互相矛盾的指令标志可能同时为真，综合提示允许工具在这种情况下选出不同结果。原始文件保持不动。未定义值和无效访存宽度按零处理。

比较器把同名寄存器的当前值接到共同的任意输入，对所有 `resetn`、`mem_ready`、`mem_rdata` 取值，逐位证明 1,449 个公共下一状态位和 71 个总线、异常输出位一致。原内核未使用的 x0 存储位可任意取值。这个数字是独立展开并优化后的 CPU 内核位数，整板的 1,779 位还包含 RAM、灯、装载器等。第二次检查把 x31 的最低下一状态位强制为零，必须得到反例。输出目录保存配对清单、证明脚本、原始日志和结果摘要。
