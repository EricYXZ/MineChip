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
| 3 | `bcd_counter.zip` | 可选的已验收世界，另含展示台、出生点和必要的加载区块。 |

同目录下的 `exports/implementation.json` 给出尺寸、原工程坐标、相对引脚、方块数、方块实体数、各文件大小及 SHA-256。以 `ports.run` 为例，投影放在 `(ox,oy,oz)` 后，RUN 的绝对位置等于放置点与该三元组逐分量相加。保持朝向不变。投影使用顶层原名，结构文件名和结构标识使用小写。目标为 Java 26.4，DataVersion 5136。

**导入前先留出空区。** 整片 NBT 只列非空气方块，不会帮你清理旧结构中的多余方块。原版结构方块无法一次加载整块大型 CPU。将分片包中的 `generated/` 放在关闭的目标世界目录内，按 `placements.csv` 的 `name` 加载。每一行的 `dx,dy,dz` 都相对于同一个最小角，不能累加。可在每片附近单独设置结构方块。整片导入和分片手动施工的更新顺序不同，拼接期间应保持 RUN、CLK 关闭，并避免部分区块被卸载。首次尝试推荐使用空白测试世界。

## 上电状态和复核

| `state` | 初态来源 |
| --- | --- |
| `parked-layout` | 从实体电路计算输入全低、板钟关闭的稳定态。包括锁定状态、墙柱形状、火把和比较器。 |
| `parked-world` | 读取通过签核的出厂世界，并只保留硬件坐标上的方块。 |
| `construction` | 施工态。尚未支持自动计算稳定态的 SRAM、混合宏等设计应按其复位协议启动。需要复现实测启动过程时优先使用验收世界。 |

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

[格式实现](../src/rededa/delivery.py) · [Litematic 编解码](../src/rededa/litematic.py) · [结构 NBT](../src/rededa/structure_nbt.py) · [原版加载复核](../tools/verify_java_structure.py) · [整片放置](../tools/paste_java_structure.py) · [盲测](../tools/verify_pasted_board.py)
