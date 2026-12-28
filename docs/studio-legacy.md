# 旧版设计台实验记录

离线工程库（本机 `index.html`） · 标准单元图鉴（本机 `build/pdk/cells/index.html`） · 存储宏库（本机 `build/memory-pdk/index.html`） · 完整工程索引（本机 `docs/catalog.md`）

![MineChip 工程库和实测波形](images/overview.png)

## 从 RTL 得到投影、NBT 和可选世界

1. 仅在需要复现实验时，从终端运行 `python -m rededa.studio`。打开的是本机地址，关闭终端会停止服务。第一次使用新环境时先[检查依赖](runtime.md)。
2. 点**新建设计**，搜索 `march_bist`，或点**导入 SystemVerilog**选择可信的 `.sv` 文件。检查顶层名和右侧编译选项。编辑器只接受单文件输入，多文件设计和外部库可以使用[命令行](reproduce.md)。
3. 点**生成投影与 NBT** 或按 `Ctrl + Enter`。综合、物理搜索和独立证明通过后，点**导出版图**，依次可下载 `.litematic`、`.nbt` 和适用的原版分片包。见[版图放置与初态](implementation.md)。
4. 要在游戏里运行，选**另生成并安装世界**。实机建造、两次加载和必要的板钟或保持测试通过后，工具安装到新目录并保留旧世界。显示**游戏已通过**后，打开 Java 26.4 的单人游戏列表，选择 `MineChip-顶层名` 对应的新世界。存档名以工程报告为准。也可以从设计台下载 ZIP，移动至另一台装有对应版本的机器。
5. 操作有板载时钟的电路时，先关掉 `clk` 和 `reset`，按接线说明设好数据与使能，再打开 `RUN`。手动单步时关掉 `RUN`，等待最后一个脉冲走完，先稳定数据，再给 `clk` 一个低到高的转换。按钮位置、位序和建议等待时间都在**接线与操作**中。

默认选项“MineChip HDL + RedProof”使用原生综合和证明，不启用 ABC 候选。需要重现旧实验时，在“编译与证明”下显式选择 Slang + Yosys + Z3，并安装相应对照工具。

离线编译完成后仍可在同一会话发起游戏验收。直接双击 `index.html` 是只读浏览模式，可以离线看图、回放、下载已交付文件。它不会连接工作台，也不执行编译。

## 看一条信号

- **设计概览**可以旋转方块模型，切换游戏实拍，查看逐拍灯值和十六进制。左右键、屏幕按钮和触控横扫都能翻看有多个视角的相册。照片按需加载，所示为固定时刻，拖动波形不会修改照片。
- **RTL 源码**有行号、语法高亮、顶层模块和映射设置。`Ctrl + K` 查找工程与模板，`Ctrl + S` 保存源码。只读工程的源码可作为新草稿使用。
- **三维版图**支持正视、俯视、分层展开、按材料或用途筛选、网络追踪和时钟分支。点击一个实际方块查看驱动与负载。按住 Shift 拖动平移，滚轮缩放。选择**对比报告**查看逻辑等价、时序和更新活动。
- **平面规划与宏**显示 Die、Core、母版、禁布区和引脚。打开多层设计时自动选择遮挡较少的投影。切换 XZ、XY、ZY 可核实叠层结构。放大或选中网络后再追踪局部走线。
- **存储覆盖**以物理位显示上升、下降、重载与读取敏感性。灰色或未覆盖的格子保留原样，不能据此认定单元失效。**签核报告**显示当前状态、端点数、相位间隔、脉冲窗口和保存后的读回结果。
- **时钟与灯组**读取存档实测数据。选择一个采样点时，游戏刻、灯组和波形光标一起更新。七段解码只对完整单组七位或八位 `led`、`data` 总线开放。它按真实下标排序，`led[0]` 是顶段，`led[7]` 是小数点。`digit_history` 默认显示解码。

![实测段码 0xED 对应数字 5 和小数点](images/digit.png)

## 同时看输入和输出

进入**接线与操作**，用引脚回放的左右按钮或滑轨选择样本。表格把这次记录的开关和灯值贴在对应的端子与接线方块旁。青色边框表示该脚与上一组相邻样本不同。筛选**当前开或亮**能查到所有高电平端子。筛选**与上组不同**可快速找到变化的引脚。点**回看波形**会保留选中的样本。

![处理器第六拍的引脚、实测状态和端子坐标](images/pads.png)

板载时钟和手动输入各有一条记录。切换**板钟**和**手动**时，设计台分别记住上次停留的位置。板钟的两段测试中间有一次关钟、保持和恢复，段末读灯时 RUN 已关。手动序列中的编号从 1 开始，在有状态的电路中重现实验时要从相同初态依次施加输入。表中长横线表示没有记录，不能当作低电平。

带**定位实拍**的相册可跳到拍摄前实际重放的手动样本。以原工程库的 `march_bist` 为例，打开**游戏实拍**，选择操作面板，再点击**定位实拍**，波形会切到手动记录第 98 组并显示 `0xB6`。在**接线与操作**中可核实 `fault` 处于打开状态。这个样本属于故障注入，正常运行时请关掉 `fault`。

![定位实拍后查看同一次手动测试的灯值](images/replay.png)

游戏实拍显示固定的画面。回放、快进和传送控件都不会操纵游戏。设计台只把命令复制到剪贴板。涉及板钟的快进建议按当前世界实测周期估算，玩家开钟后到执行命令的时间会影响落点。

## 在真实布线结果间选择

从**设计概览**打开**比较布局**。横轴可选水平面积、体积、方块数，纵轴是重新提取的延迟。点选散点或表格，再用方向键在重合方案间切换。选择**仅非支配**可找出没有其他候选同时在五个维度上都不差且至少一项更优的方案。CSV 按当前筛选和排序导出。只有标记为**已采用**的方案经过该工程后续证明及实机测试。

![处理器的版图搜索记录](images/compare.png)

在有时钟的普通折叠网格上，进入 **RTL 源码 → 垂直回传 → 关键墙柱·网格**。右侧的**墙柱上限**只在该模式下显示。留空按时序选择最少的必要列，填 0 保留侦测器列，填正整数则在上限内求最短周期。版图生成后，在概览的“更多实测与宏信息”里查看实际转换数和约束变化。含存储宏的装配请使用自动、侦测器列或墙柱策略。[算法与实测](wallgrid.md)

![按时序选择回传墙柱及其数量上限](images/budget.png)

## 自己生成存储宏

**新建设计 → 存储宏**可选共用地址 SRAM、独立读写 SRAM、两读一写 SRAM 或掩模 ROM。输入深度与位宽后，向导会算出地址线数并生成可修改的 RTL。ROM 采用十六进制，地址零排在最前。深度可以不是二的幂。显式宏约定非法地址读零、写忽略。

**存储宏库**包含已生成并分别验证的母版。点**在设计台中使用**可直接把真实实例及端口连接带入编辑器。也可在离线页下载接入 RTL。导入固定母版时，工具先检查清单及视图摘要，再复制原始几何和时序视图。参数化宏或推断数组会按设计需求生成新的母版。见[存储母版接口](memory-pdk.md)。

![局部坐标与存储引脚](images/library.png)

## 批量复验模板

通过设计台的实际编译队列可以反复构建内置模板。以下命令在新目录中验证一种专用 SRAM 和一种掩模 ROM。省略 `--only` 和后面的名称会遍历当前模板库。默认只做离线证明。输出包含每份工程、输入摘要、布局与引脚统计以及 `templates.csv` 和 `templates.json`。复查原有结果时改用 `--check`。

```powershell
python -m benchmarks.studio.templates --build build/template-smoke --only sram_16x8 display64
python -m benchmarks.studio.templates --check build/template-smoke --only sram_16x8 display64
```

要同时验证真实世界，在新的 `--build` 和相应的 `--check` 命令中都添加 `--game`。构建会依次启动隔离客户端，每片加载两轮，保留签核和世界 ZIP，不向玩家目录安装任何存档。核对游戏结果时可以再加 `--rtl` 独立重做证明。这些命令只用于可信的本地模板和结果。见[复验程序](../benchmarks/studio/templates.py)。

## 模板实测库

在左侧点击**模板实测库**，可以另开一个标签页查看同一顶层的新版工程。手机上从左上角的工程选择器进入。原工程库保留 45 份发布工程。模板库的 32 份工程按当前设计台的默认设置从 RTL 重新生成，全部使用 MineChip 世界名。两库含有同名设计，请看对应版本的时序、实体坐标和下载链接。

![默认模板实测库中的 micro8](images/templates.png)

32 份新版工程共有 374 张游戏实拍。每片都先将自己的原始世界 ZIP 解压到隔离目录，运行到选定的手动样本，读取所有灯和 Q 后再拍摄。相机与重放信息在各目录的 `photo-capture.json` 和 `photo-views.json`。每张图片和对应世界均保留 SHA-256。

在**设计概览 → 两版对照**里，左右分别显示原工程和默认模板。下拉列表只显示两次拍摄共有的视角。可以同步切到俯视、输入、时钟和存储等画面，两版的采样时刻与拍摄比例各自独立。每行色条按本行较大值缩放。差值按新版减原版，变化率以原版为基准。导出的 CSV 包含两份世界的 SHA-256、尺寸、面积、体积、方块数、延迟与周期。

![两次实际生成的 micro8，连同面积、体积和周期对比](images/versions.png)

[手机上的两版对照](images/versions-mobile.png) · [手机上的波形回放](images/mobile.png)

这里的“RTL 文本一致”只比较去除工具自动附加的存储模型、统一换行和末尾空行后的用户文本。`display64` 两版源码不同，窗口隐藏差值和变化率。正式的同 RTL 对照与活动明细（本机 `build/template-validation/comparison.md`）还核对参数、条件定义、端口和状态位顺序。比较更新量时进一步要求完整的输入、灯值和寄存器序列逐行匹配。

离线实测库（本机 `templates.html`） · 模板参数与签核明细（本机 `build/template-validation/templates.json`） · 每片数据 CSV（本机 `build/template-validation/templates.csv`） · 两版数据 CSV（本机 `build/template-validation/comparison.csv`）

重建整套模板时需要一个全新的 `build/template-validation` 目录，可以在源码包的独立副本中操作。对完整工程包里的已有结果做检查时，跳过前两条生成命令。拍摄可选，使用游戏存档副本逐片重放到有灯亮起的手动样本，核对灯与寄存器后，再用实际客户端截图。所有步骤都不会向玩家目录安装存档。

```powershell
python -m benchmarks.studio.templates --build build/template-validation --game
python -m benchmarks.studio.photograph capture
python -m benchmarks.studio.templates --check build/template-validation --game --rtl
python -m benchmarks.studio.photograph check
python -m benchmarks.studio.delivery
```

[模板发布器](../benchmarks/studio/delivery.py)重新验证每片的源文件、形式证明、引脚、布线和游戏证据。通过后刷新 `templates.html`，并写入 `dist/templates/MineChip-template-worlds.zip`。使用 `--extend-kit` 时会把原工程库和模板实测库一起写入完整包，需要 45 份既有发布工程及匹配的验证记录。以下命令用于复核这次双库发布。第二条命令用 Icarus 交叉核对每个灯位和存储位。如果重新打包时已有 `rtl-replay.json`，发布器也会重跑这项检查。[RTL 重放方法](equivalence.md)

```powershell
python -m benchmarks.studio.compare
python -m benchmarks.studio.replay
python -m benchmarks.studio.verify_library --templates
python -m benchmarks.studio.check --snapshots build/screens --all-templates
```

## 显示、字体和声音

界面采用原创方块芯片图标、立体像素按钮、深色图纸区和中文点阵字。标题、工具图标及方块投影由项目自绘。点阵字体来自 [Fusion Pixel Font 2026.11.10](https://github.com/TakWolf/fusion-pixel-font/releases/tag/2026.11.10)，使用随项目提供的[开源许可](../src/minechip/web/MineChip-LICENSE.txt)。查看器嵌入字体子集，离线无需字体服务。

标题栏音量按钮控制原创的短机械按键声，默认静音。声音使用浏览器音频接口实时合成，偏好保存在当前浏览器来源中，不改变系统音量。回放速度只影响查看记录的速度，不会加速正在运行的世界。

[HTTP 接口](studio-api.md) · [查看器操作](inspector.md) · [引脚与展台](showcase.md) · [签核方法](physical.md)
