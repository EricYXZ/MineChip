# 余烬井 · 在 Minecraft 里给 RISC-V 编程

[板级 RTL](../examples/falling/serv_well8.sv) · [写入表和地址映射](../examples/falling/README8.md) · [逐帧读数](../examples/falling/evidence/frames8.csv) · [优化对照](../examples/falling/evidence/measure8.json) · [签核摘要](../examples/falling/evidence/verification8.json) · [隔离重建记录](../examples/falling/evidence/native-audit.json)

余烬井是一段原创下落拼块演示。屏幕分为相邻的两口井，各占四列。左井先下落并保持，右井随后下落。CPU 发出消行命令时，底行八格全部点亮才会下移。改变程序可以留下缺口，也可以改变消行后的图案。演示有固定的下落顺序，不含自由移动、旋转、随机生成和计分。

| 第 525 拍，右井正在下落 | 第 667 拍，返回首帧 |
| --- | --- |
| ![左井已落底，右井的拼块位于屏幕下半部](images/ember8.png) | ![8×16 灯屏、板钟和编程拨杆](images/ember8-console.png) |

两张均为验收存档副本中的实际画面，可对照[截图清单](../examples/falling/evidence/ember8.film.json)和灯值核查。原 4×6 面板有 24 盏灯。新版有 128 盏，灯数是原来的 5.33 倍，灯阵占宽 15 格、高 31 格。

## 最快上手

已有 `build/ember/well8` 验收工程时，双击 [Play-Ember.cmd](../examples/falling/Play-Ember.cmd)，等待检查和本机客户端启动。在游戏里按 T 输入 `/well play FC F3`。控制台会拨动四行开关，给出一次同步复位，再打开真实板钟。一轮结束后自动关闭 RUN。这个试玩入口每次新建隔离副本，退出后再次打开会从出厂状态开始。想保留自己拨下的开关，请使用原版存档。

| 试玩副本内的命令 | 效果 |
| --- | --- |
| `/well edit` | 按 T 后点击 2×8 图案格子，选择“只写入”或“写入并运行”。草稿不会直接改变硬件 |
| `/well rate 600` | 调低本次副本的快进上限，最低可设 200 GT/s，最高为启动时的限制 |
| `/well mirror left` | 停钟时设置临时镜像，另可选 `right`、`both` 或 `off`。下一次取图案指令时生效 |
| `/well play F3 FC` | 写入出厂图案并运行。满行后底部留下两侧四格 |
| `/well play FC F3` | 交换两枚拼块的上行，满行后底部留下中间四格 |
| `/well play E1 F7` | 故意留下缺口，验证消行命令不会删除未满的底行 |
| `/well program FC F3` | 写入并复位，保持停钟 |
| `/well next` | 从当前状态运行到下一幅不同的灯图，最迟在 90 个上升沿后停止 |
| `/well step 1` | 发出一个完整的板钟脉冲。可指定 1 至 667 个上升沿 |
| `/well run`、`/well pause` | 从现有状态运行至多 667 拍，或等当前脉冲结束后停钟 |
| `/well view`、`/well desk` | 在正面观屏视角和拉杆操作台之间切换 |
| `/well help` | 在游戏里查看主要命令 |

试玩副本只安装本机 Fabric API 和本项目单独编译的[控制台](../src/minechip/lab/java/eda/WellConsole.java)。它不含建造脚本、测试探针或游戏帧表。控制台只能拨动指定的输入拉杆，读取板钟和灯。观屏命令会移动玩家视角。运行期间不要再手动切换拉杆。

**直接打开原版世界时，使用实体开关。** 存档只启用 vanilla 数据包，没有命令方块，也没有 `/well` 命令。Java 26.4 的游戏列表中选择“MineChip · 余烬井 8×16 | SERV RV32I”。保持 STEP、RESET、WRITE 和六只数据开关关闭，开启绿色 RUN 即可启动出厂程序。结束后关闭 RUN。手动编程前务必停钟，按照[四行写入表](../examples/falling/README8.md#用拨杆编程)依次写入。

| 本次优化版的物理端口 | 世界坐标 |
| --- | --- |
| 屏幕左上角至右下角 | `(102,109,-22)` 至 `(88,79,-22)`，灯中心间隔两格 |
| 绿色 RUN、红色 STEP | `(98,70,-22)`、`(93,70,-22)` |
| 从左往右 RESET、WRITE、S0、S1、D0 至 D3 | Y=66，Z=−22，X 依次为 102、100、98、96、94、92、90、88 |

实机板钟周期为 1,124 GT。按正常 20 GT/s，每拍需要 56.2 秒，出厂程序第 22 拍的稳定读数约在 20 分 36 秒后，第 667 拍约在 10 小时 25 分钟后。手动改变输入、开 STEP、关 STEP 后分别等 1,616 GT，约 81 秒。不要把手动等待时间当成板钟周期。

## CPU 和屏幕之间的连接

使用 [Olof Kindgren 的 SERV](https://github.com/olofk/serv) 固定版本 [f200eb2](https://github.com/olofk/serv/tree/f200eb2ed7b69ac1c6b8eddd47654522aeee5ce8)。[清单](../examples/frontend/evidence/serv-source.json)逐个校验 17 份上游文件。SERV 本身是轻量位串行内核，选它是为了在单机内存预算内完成从源文件到实机的闭环。中等规模在这里指包含接口、固件和灯阵的红石设计，不能把它归类为中型乱序 CPU。

本配置采用 32 位 RV32I 数据、每拍处理 4 位，关闭 CSR。板上提供常零的 x0 和可读写的 32 位 x1。固件包含 35 条指令。PC 0 和 PC 64 两条 ADDI 各有八位立即数由玩家写入，其余指令固定。它没有完整寄存器堆、通用 RAM 或任意二进制装载器。

取指总线连接板上指令存储，数据总线对齐的 32 位 SW 写入显示外设。0x100 清屏并装入左井，0x104 下移左井，0x108 装入右井，0x10C 下移右井，0x110 按满行条件消行。右井数据先在 SERV 中执行 SLLI。最后由 JAL 回到 PC 0。每盏灯接一个独立的 Q，显示外设在有效总线写入时移位或保持。静态灯阵省去了扫描刷新时钟。

| 自动上升沿，从 1 开始 | 游戏内观察 |
| ---: | --- |
| 22 | 左井首次写屏，低 16 位为 `0x0F03` |
| 288 | 左井到底，图案保持 |
| 335 | 右井开始下落，左井不动 |
| 601 | 最后两行的高 16 位为 `0xFFC3`，底行全亮 |
| 620 | 消行完成，底行变成 `0xC3` |
| 667 | CPU 已跳回开头，再次写出第一帧 |

## 优化实验与低负载边界

两版使用同一份 RTL、网表、寄存器位序、布线起点、测试输入和计数器。基线使用全侦测器列。优化版重放基线的布线检查点，按 667 拍稳态翻转估计调整 942 次轨道位置，选择 56 根时序关键墙柱与 2 根额外的高活动墙柱。新方案仍需重新物理提取和等价证明。两个存档各自完成建造、磁盘回读、自动板钟、暂停恢复和两次独立的手动加载。

| 指标 | 基线 | 优化版 | 变化 |
| --- | ---: | ---: | ---: |
| 真实板钟周期 | 1,324 GT | 1,124 GT | −15.11% |
| 静态传播延迟 | 895 RT | 794 RT | −11.28% |
| 手动采样间隔 | 1,818 GT | 1,616 GT | −11.11% |
| 电路方块 | 461,668 | 461,375 | −0.06% |
| 外包尺寸 X × Y × Z | 196 × 146 × 243 | 197 × 147 × 243 | 体积 +1.20% |
| 加载区块 | 194 | 194 | 两版均从 204 降至 194 |
| 累计方块变化 | 25,597,894 | 24,931,851 | −2.60% |
| 侦测器状态变化 | 2,309,716 | 1,688,680 | −26.89% |
| 邻居调用次数 | 369,513,494 | 363,495,896 | −1.63% |
| 单个游戏刻变化峰值 | 1,708 | 1,646 | −3.63% |
| 计数窗口内服务端线程 CPU 时间 | 35.36 秒 | 43.25 秒 | 本次测量上升 |

表中活动数据来自 [基线计数](../examples/falling/evidence/baseline-activity.csv) 和 [优化版计数](../examples/falling/evidence/optimized-activity.csv) 的两个自动运行区间。每次都包含一次中途停钟与恢复。物理尺寸不计展示台，区块数包括展示台。两版没有红石粉。优化版的建立余量为 13 RT，最小反馈保持为 135 RT，712 个锁定端的实测偏差为 0 GT。

**这些数字不能换算成瓦数，也不能保证其他机器的帧率。** 同样的 667 拍用更少的游戏刻完成，单位时间内的平均更新量可能更高。CPU 时间来自一次计数器采样，包含服务端工作及观测开销。更短的周期和更少的方块更新没有在本次采样中转化为更低的线程总时间。

试玩入口限制 1,536 MiB Java 堆、两个可见处理器、4 区块渲染距离、24 FPS 和较低进程优先级。物理内存不足时会等待。限速以 24 GT 为一组，当前默认上限为 600 GT/s，早期验收使用 2,400 GT/s，服务端繁忙时增加让出时间。建议先用 `/well next`，或在命令行加 `--rate 200`。这只约束试玩副本，不会修改系统电源设置和原版实例配置。关闭世界才会卸载其常加载区块。

## 减少时钟树更新

第三版 SERV 在上面的优化版基础上使用 [H 树时钟规划](physical.md#交替分支的-h-树)。它与第二版有完全相同的 `pin-map.json`、`osc.json`、`states.json`、`vectors.json`、`netlist.json` 和提取的二值物理图。时钟分配和实际方块不同，需单独运行完整的 Java 验收。

| 同一 SERV 出厂程序，667 拍 | 原始基线 | 轨道与回送优化 | 再加 H 树 |
| --- | ---: | ---: | ---: |
| 实际板钟周期 / GT | 1,324 | 1,124 | 1,124 |
| 时钟器件数 | 10,065 | 10,065 | 6,139 |
| 电路方块数 | 461,668 | 461,375 | 450,909 |
| 最坏静态延迟 / RT | 895 | 794 | 798 |
| 每次手动拨杆等待 / GT | 1,818 | 1,616 | 1,624 |
| 方块变化 | 25,597,894 | 24,931,851 | 19,694,567 |
| 邻居调用 | 369,513,494 | 363,495,896 | 269,785,064 |
| 单刻方块变化峰值 | 1,708 | 1,646 | 1,646 |
| 服务端线程时间，单次 / 秒 | 35.36 | 43.25 | 29.50 |

与原始基线相比，H 树版少了 23.06% 的方块变化和 26.99% 的邻居调用。它保留 194 个加载区块、13 RT 建立余量和 0 GT 实测偏差。与第二版相比，手动等待增加 8 GT，自动时钟周期无变化。见[新旧方案对比](../examples/falling/evidence/measure8-quiet.json)和[新增实机计数](../examples/falling/evidence/quiet-activity.csv)。原有的影片、改写程序的实测回放和安装记录仍绑定第二版存档。

~~~powershell
uv run --no-dev python -m examples.falling.build8 --out build/ember/well8-quiet --checkpoint build/ember/well8-base/route.json --cts htree
uv run --no-dev minechip release build/ember/well8-quiet --no-install
uv run --no-dev python -m examples.falling.measure build/ember/well8-base build/ember/well8-quiet
~~~

## 从源码复现

先完成[本机配置](runtime.md)。以下命令从仓库根目录运行，所有输出目录都应是新的。先用 `uv sync --locked --no-dev` 安装基础依赖。两条 build 命令只做离线编译，release 和 photo 才会启动隔离的游戏客户端。建议串行运行。

~~~powershell
uv run --no-dev minechip doctor --native
uv run --no-dev minechip prepare
uv run --no-dev python -m examples.falling.build8 --out build/ember/well8-base --baseline
uv run --no-dev python -m examples.falling.build8 --out build/ember/well8 --checkpoint build/ember/well8-base/route.json
uv run --no-dev minechip release build/ember/well8-base --no-install
uv run --no-dev minechip release build/ember/well8 --no-install
uv run --no-dev minechip verify build/ember/well8 --rtl --reprove
uv run --no-dev python -m examples.falling.measure build/ember/well8-base build/ember/well8 --out build/ember/measure8.json
~~~

[活动比较器](../examples/falling/measure.py)还会读 `build/lab` 中对应的两份原始计数记录，核对归档、计量器字节码、完整状态和全部灯值。做完对照前请保留实验目录。要安装已发布的存档，执行 `uv run --no-dev minechip install build/ember/well8`。若目标已存在，安装程序会保留它并停止。

~~~powershell
uv run --no-dev minechip play build/ember/well8 --check
uv run --no-dev minechip play build/ember/well8 --check-loop
uv run --no-dev minechip play build/ember/well8 --rate 600
~~~

第一条命令检查写入、单步和中途停钟。第二条会从头运行改写程序并核对 666 次自动采样，执行时间较长。第三条才会打开可交互的窗口。

### 隔离重建

另建一个空目录，运行[原生审计](../tools/audit_native.py)。它会从工艺定义和 RTL 开始重建，使用 Python 审计钩子检查比较工具的导入与外部进程调用。只放行编译和执行仓库内的两项 C++ 布线工具。它不会启动游戏，也不会向被比较的发布目录写文件。

~~~powershell
uv run --no-dev python -I tools/audit_native.py --out build/native-rebuild --release build/ember/well8
~~~

[本次实测](../examples/falling/evidence/native-audit.json)在仅有生产依赖的独立环境中重新证明 27 个标准单元、15 个存储宏和 8 个设计。重建的 8×16 优化版与已发布世界的网表、布线、版图、方块放置、物理图、引脚、板钟、状态和测试向量共 9 份文件逐字节一致。该核对不要求两个独立游戏存档的时间戳相同。

### 改写程序的第二次实机验证

[试玩日志](../examples/falling/evidence/programmed/play-status.json)记录了游戏内输入 `/well play FC F3` 的完整运行。通过实体输入读回的四行编程值与复位值为 `C3 F7 3B FF 01`。随后 [666 个板钟采样](../examples/falling/evidence/programmed/player-lamps.csv)全部匹配，每个 4 位行片段都与出厂图案左右镜像。运行段第 600 拍两行合成 `FF3C`，第 619 拍消行为 `3C`，第 666 拍回到首帧 `0F0C`。加上前面的五次输入脉冲，共 671 拍。

这次限速副本的写入和运行共用 389.45 秒，不含启动、检查及世界加载。服务端线程计时约 19.98 秒，不含渲染、其他线程或系统负载。结果只代表本次环境。它与上表的全速计量任务有不同的指令、节流和采样开销，不宜直接相减。离线页显示改写程序时，前 26 拍的灯和 Q 来自独立读档，后续只显示实测灯值。重叠的 21 拍已在两份记录间交叉检查。

## 审计、回放与实拍

[原生 RTL 观察器](../examples/falling/native8.py)只在私有源码副本上增加只读探针，重建完整的取指、串行写回、总线、Q 和灯值。独立的指令模型再核对 35 条指令及每次写屏。可选 `--engine both` 会另调 Icarus 作逐行对照，原生模式不需要安装它。出厂程序的 667 个实测状态均逐位核对。手动改写测试每次用 4 次写入、一次复位及 21 次处理器上升沿观察首帧，共 78 次稳定采样。

~~~powershell
python -I -S examples/falling/audit8.py build/ember/well8 --game --out build/ember/audit8.json
python -I -S examples/falling/replay8.py --project build/ember/well8 --game --console examples/falling/evidence/programmed --out build/ember/replay8.html
uv run --no-dev minechip photo build/ember/well8 --clocked --full --out build/ember/frames8
python -I -S examples/falling/replay8.py --project build/ember/well8 --game --frames build/ember/frames8 --out build/ember/photos8.html
python -I -S examples/falling/film.py build/ember/well8 build/ember/frames8 --out build/ember/ember8.mp4
~~~

上述第一条回放命令用本次发布的灯值记录，只能绑定相同的世界 ZIP。重新生成存档后，改用 `--check-loop` 输出的独立试玩目录作为 `--console` 参数，或省略该参数。加 `--frames` 和 `--console` 可同时展示两份记录。

[摄影器](../src/minechip/lab/java/eda/BoardCamera.java)在另一个干净副本中只开一次 RUN。它观察真实根时钟，在指定上升沿后的采样点暂停，等待客户端灯值与服务端一致再保存画面。影片编码需要本地 FFmpeg，最后一条命令也可用 `--ffmpeg` 指定路径。成片由 35 张原始截图顺序组成，长 21.56 秒，播放节奏经过压缩。[成片核对记录](../examples/falling/evidence/ember8.film.json)涵盖 32 个正面画面、4,096 个灯位的解码亮度检查。
