# 从 RTL 导出红石版图

用 [MineChip 桌面端](studio.md)的「综合与布线」与「导出版图」，或在仓库根目录执行下面的命令。默认流程在本机综合、布线、提取、证明并导出。它不启动游戏，也不写入玩家存档。已编译的旧工程可以直接用 `minechip export` 重新导出。

~~~powershell
uv run minechip examples/clocked/bcd_counter.sv --clock-source ring --out build/my-bcd
uv run minechip export build/my-bcd --verify
~~~

## 交付优先级

| 顺序 | 文件 | 用途 |
| --- | --- | --- |
| 1 | `exports/bcd_counter.litematic` | 在 [Litematica](https://modrinth.com/mod/litematica) 中加载。一个区域，坐标从硬件包围盒的最小角开始。 |
| 2 | `exports/bcd_counter.nbt` | Java 版整片结构，保留所有非空气电路方块、朝向、属性和比较器输出。 |
| 2a | `exports/bcd_counter-structures.zip` | 任一轴超过 48 格时自动提供。含尺寸最多 48×48×48 的非空分片、偏移清单和摘要。 |
| 2b | `exports/bcd_counter-datapack.zip` | 与分片包同时生成。放入世界的 `datapacks/` 目录后可用一条函数命令放置全部分片。 |
| 2c | `exports/construction.txt` | 放置角点、引脚绝对坐标、加载命令、建议站位和生存备料。 |
| 3 | `bcd_counter.zip` | 可选的已验收世界，另含展示台、出生点和必要的加载区块。 |

同目录下的 `exports/implementation.json` 给出尺寸、原工程坐标、相对引脚、方块数、方块实体数、各文件大小及 SHA-256。以 `ports.run` 为例，投影放在 `(ox,oy,oz)` 后，RUN 的绝对位置等于放置点与该三元组逐分量相加。清单中的端口已包含导出旋转。投影使用顶层原名，结构文件名和结构标识使用小写。默认目标为 Java 26.4，DataVersion 5136。

**导入前先留出空区。** 整片 NBT 只列非空气方块，不会帮你清理旧结构中的多余方块。原版结构方块无法一次加载整块大型 CPU。将分片包中的 `generated/` 放在关闭的目标世界目录内，按 `placements.csv` 的 `name` 加载。每一行的 `dx,dy,dz` 都相对于同一个最小角，不能累加。可在每片附近单独设置结构方块。整片导入和分片手动施工的更新顺序不同，拼接期间应保持 RUN、CLK 关闭，并避免部分区块被卸载。首次尝试推荐使用空白测试世界。

## 指定版本、位置和朝向

~~~powershell
uv run minechip export --list-targets
uv run minechip examples/full_adder.sv --target-version 1.20.4 --out build/adder-120
uv run minechip export build/my-bcd --target-version 1.21.4 --at -16 64 -32 --rotate 90 --replace blue_concrete=blue_wool --out build/bcd-east
uv run minechip export build/my-bcd --out build/bcd-east --verify
~~~

| Java | DataVersion | 数据包版本 | 结构调色板 | 铜灯 | 严格放置 |
| --- | ---: | ---: | --- | --- | --- |
| 26.4.1 | 5141 | 129.0 | `id/properties` | 有 | 有 |
| 26.4 | 5136 | 129.0 | `id/properties` | 有 | 有 |
| 1.21.4 | 4189 | 61 | `Name/Properties` | 有 | 无 |
| 1.21.1 | 3955 | 48 | `Name/Properties` | 有 | 无 |
| 1.20.4 | 3700 | 26 | `Name/Properties` | 无 | 无 |

目标配置用于文件互换。1.20.4 遇到铜灯接收器会明确报错。普通组合设计可用 `--io pads`，需要铜灯的寄存器请用较新版本。编译时可指定目标版本，只有 26.4 能生成实机验收世界。旧版本的投影写入 v6，26.4 和 26.4.1 写入 v7.1。各版本回读检查覆盖调色板、方块实体、分片和数据包路径。旧版客户端及不同版本的 Litematica 仍需各自试贴。

`--rotate` 按俯视顺时针旋转 0、90、180 或 270 度，保持最低角不动。方向属性、墙臂、铁轨、引脚与比较器实体一起移动。旋转的程序 ROM 用 `word_0_bits` 与 `word_step` 表示位坐标和字间距。`--replace` 可重复指定，允许混凝土、羊毛、染色陶瓦之间以及玻璃系列内部的同类替换。黑色陶瓦属于逻辑零器件，禁止替换。Weave 在变换后将器件放回单元局部坐标系做 LVS，比较提取图与延迟。没有对应提取器的布局将旋转检查标成 `UNAVAILABLE`，不能改色。导出不会更改源版图、物理预算或实机证据。

## 区块加载与分片拼装

1. 先在空白测试世界选定最低角，用 `--at X Y Z` 生成放置指引。默认坐标来自原版图的最低角。该选项只影响指引，投影和每个分片仍是相对坐标。检查高度范围、边界和周围空间。
2. 查看 `construction.txt`，记录已有加载票据。按列出的 `/forceload add` 命令加载目标范围，再等区块就绪。单条最多覆盖 256 个区块，分片额外覆盖原版放置命令检查的远端边界。建议站位处的模拟距离已加一圈余量，服务器上限不足时应保留加载票据。
3. 大型版图可把 `*-datapack.zip` 保持压缩放入世界的 `datapacks/`，执行 `/reload`，照抄指引中的 `/execute positioned … run function minechip:模块名/assemble`。也可以站在最低角执行 `/function minechip:模块名/assemble`。函数依次加载 `data/minechip/` 内的结构。包内另有手动施工所用的 `generated/` 和 `placements.csv`，两份结构与手动分片包逐字节核对。不要同时安装同名顶层的多份包。
4. 函数不清场、不拉动 RUN 或 CLK，也不永久改动加载票据。Java 26.4 使用严格放置，较旧版本会触发邻居更新，请检查跨片支撑、接缝和启动状态。停机后只移除本次新增的票据。不要在原有电路上覆盖施工。
5. `implementation.json` 中的 `materials.ingredients` 按整批配方合并原料，`surplus` 列出余量。估算使用切石机、预先涂蜡的铜块和同色染料，不含燃料、施工辅助材料与装填堆肥桶的消耗。未拆分的物品按成品计。

版本依据为对应发行包的 `version.json` 和[旧版数据包格式](https://www.minecraft.net/en-us/article/minecraft-java-edition-1-20-5)、[1.21.4 发布记录](https://www.minecraft.net/en-us/article/minecraft-java-edition-1-21-4)、[严格放置命令](https://www.minecraft.net/en-us/article/minecraft-java-edition-1-21-5)、[新版 pack.mcmeta](https://www.minecraft.net/en-us/article/minecraft-java-edition-1-21-9)。

### 数据包实机验收

在源码仓库配置好[本机 Java 26.4 环境](runtime.md)后，可以对默认位置、未旋转改色的普通 Weave 逻辑工程执行以下命令。工程至少一边要超过 48 格，使用 `parked-layout` 导出。

~~~powershell
uv run minechip examples/clocked/traffic_lights.sv --clock-source ring --effort fast --out build/lights
uv run python -m tools.verify_assembly build/lights --out build/lights-paste
uv run python -m tools.verify_assembly build/lights --out build/lights-paste --verify
~~~

[验收工具](../tools/verify_assembly.py)先重放物理签核，重新生成数据包并与工程导出的 ZIP 逐字节核对。它在隔离的全新空白世界启用重建的包，等全部区块就绪，执行一次指引里的原版函数。装配过程中没有逐块放置指令，RUN 和 CLK 均保持关闭。工具逐格比对游戏读数、磁盘存档和停钟版图，检查比较器实体、加载票据与待执行刻，再从存档重新提取电路并核对证明目标。

第二轮在移除了数据包的存档副本中重放原工程的拉杆序列，核对输出、寄存器、内部探针、时序和活动记录。`assembly.json` 记录两次隔离实验的编号。保留当前工作区 `build/lab/` 下对应的两份实验目录即可用 `--verify` 离线复核。工具不改玩家存档或原工程的签核状态。

| Java 26.4 实测 | 尺寸 X×Y×Z | 分片 | 方块 | 比较器实体 | 加载区块 | 移除数据包后通过的样本 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [BCD 同步复位长线](input-lines.md) | 84×22×21 | 2 | 1,345 | 5 | 12 | 262 |
| [交通灯](../examples/clocked/traffic_lights.sv) | 25×38×49 | 2 | 1,785 | 9 | 8 | 193 |
| [单级流水线](pipeline.md) | 37×63×31 | 2 | 6,026 | 4 | 6 | 193 |

三组分别覆盖 X、Z、Y 方向的接缝。交通灯和流水线的板钟根节点也都保持低电平。此处只验证 Java 26.4 的严格放置。

### 检查旧版 NBT 升级

[原版结构读取工具](../tools/verify_java_structure.py)可把旧版整片和分片交给本机 26.4 的 `DataFixer`，再用 `StructureTemplate` 载入、保存并逐坐标核对。输出中 `source_data_version` 是输入版本，`data_version` 是升级后的版本。此流程不启动游戏，不能证明结构已经在旧版客户端运行。

~~~powershell
uv run minechip export build/lights --target-version 1.21.4 --out build/lights-1214
uv run python -m tools.verify_java_structure build/lights-1214/traffic_lights.nbt --parts build/lights-1214/traffic_lights-structures.zip --source-version 1.21.4
~~~

实测 1.20.4 的无铜灯长线保留 116 个方块、154 个属性值。1.21.1 和 1.21.4 的 BCD 长线各保留 1,345 个方块、1,878 个属性值与 5 个比较器实体。三组均分别核对整片和 2 个分片，重组结果一致。

## 逐层手搭

Linux、macOS 和 Windows 源码版可直接打开 `exports/layers.html`，或从工程的离线 `index.html` 进入「施工图」。文件内嵌方块与引脚数据，不需要服务器或联网。图纸用导出后的 XZ 俯视坐标，Y 从低到高排列。中继器和比较器箭头指向输出，数字为档位。侦测器箭头指向探测面。点选格子能读到完整的原版属性与实体信号强度。窄屏下可先放大，再拖动平移。

点「本层完工」写入本地进度。再次打开时从最低的未完成层继续。某些浏览器限制本地文件保存数据，跨设备或移动 HTML 前请先「导出进度」，在同一版图和原点下「导入进度」。切换到「引脚」可以跳到实体端口，「总备料」和「加载」列出整份设计的原料与命令。

桌面版在「材料」和「导出版图」使用原生分层视图，进度以版图摘要保存在工作区的 `build/desktop-progress/`，不写入签核文件。变换后的施工副本请重新打开投影或 NBT。桌面端无需浏览器和 HTTP 服务。

## 上电状态和复核

| `state` | 初态来源 |
| --- | --- |
| `parked-layout` | 从实体电路计算输入全低、板钟关闭的稳定态。包括锁定状态、墙柱形状、火把和比较器。 |
| `parked-world` | 读取通过签核的出厂世界，并只保留硬件坐标上的方块。 |
| `construction` | 施工态。尚未支持自动计算稳定态的 SRAM、混合宏等设计应按其复位协议启动。需要复现实测启动过程时优先使用验收世界。 |

含[寄存器常量初值](rtl.md)的普通 Weave 设计会在 `implementation.json` 的 `power_on` 中列出寄存器和输出。上电值同时写入从锁存器与回传铜灯，预先计算墙柱、活板门、火把、灯和比较器实体的稳定值。实验室先等待时钟锁定，再放置预置为 1 的从锁存器，待启动脉冲结束后安装接收铜灯和数据通路。出厂存档与离线计算的全部方块状态和比较器值必须相同。手搭或使用会引发方块更新的粘贴工具，开钟前请先按 `construction.txt` 核对灯态。

导出时两种格式都会被重新读取并逐坐标核对。`--verify` 还会从 ZIP 逐片重组，复查每个偏移和文件摘要。`implementation.json` 内的 `PASS` 表示格式回读一致。`LAYOUT_PROVED` 和 `CLOSED` 才是工程的[物理签核状态](physical.md)。修改导出文件不会更新原工程的签核。

~~~powershell
uv run minechip export build/my-bcd
uv run minechip release build/my-bcd --no-install
uv run minechip export build/my-bcd --settled
uv run minechip export build/my-bcd --verify
uv run minechip verify build/my-bcd --rtl
~~~

第二步需要[本机 Java 测试环境](runtime.md)。若希望一步生成地图，在 RTL 命令上加 `--world`。若还希望在单人游戏列表新增存档，显式使用 `--install` 或执行 `minechip install build/my-bcd`。既有 `release` 子命令默认安装，单独导出 ZIP 请保留 `--no-install`。旧参数 `--offline` 仍有效。

## 16×16 可烧录方屏

打开已编译的 `vex_snake` 工程，先从 `exports/vex_snake.litematic` 与 `exports/vex_snake.nbt` 检查硬件。`vex_snake-structures.zip` 提供分片。完整世界另存为 `vex_snake.zip`。交付清单里的 `ports.program_rom` 包含 64 个字的步长、掩模高度、32 根位线和程序摘要。可从同一主板烧录不同的机器码，按 [固件与回读说明](../examples/snake/README.md)独立复核新副本。

在原版世界中，施工指令与验收探针均不参与取指。按 PC 选行并向 CPU 驱动数据的是火把 ROM。原版的程序位可在停钟副本中手动改动。整机放置后必须保证所需区块同时加载。导入投影本身不包含世界的加载票据或展示台。

## 历史 CPU 格式对照

[余烬双井](vex-well.md)的三份整机结构都经过 Java 26.4 的 `StructureTemplate` 实际加载、保存和分片重组。随后在三个独立的空白世界中以 Strict 模式放置整片 NBT，等待 48 GT，保存重载，只开关 RUN。每拍对照取指地址、32 位机器字、438 位寄存器和 128 盏灯。另用 [Litematica 0.30.3](https://modrinth.com/mod/litematica/version/grGye6UL) 和 [MaLiLib 0.31.2](https://modrinth.com/mod/malilib/version/2j9AnLrn) 的实际加载代码，从每份投影逐个核对 7,640,310 个位置、全部比较器实体并恢复 64 个机器字。这里未测试模组内的粘贴按钮、玩家逐片手动施工或所有更新选项。

| 内容 | 方块 | 比较器实体 | 分片 | 实际板钟拍数 | 灯屏变化 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 火把 ROM 出厂程序 | 482,137 | 438 | 72 | 94 | 32 |
| 同板交替程序 | 482,026 | 438 | 72 | 98 | 32 |
| 堆肥桶 ROM 出厂程序 | 481,472 | 2,803 | 73 | 94 | 32 |

[格式实现](../src/rededa/export/delivery.py) · [Litematic 编解码](../src/rededa/export/litematic.py) · [结构 NBT](../src/rededa/export/structure_nbt.py) · [原版加载复核](../tools/verify_java_structure.py) · [整片放置](../tools/paste_java_structure.py) · [盲测](../tools/verify_pasted_board.py)
