# 余烬双井 · 8 × 16 红石灯屏

屏幕由 **128 盏独立的红石灯** 排成两条相邻的四列竖井。左井先落下一枚拼块，右井再落下一枚。只有两边把同一底行的八格全部点亮，消行命令才会把整屏下移一行。两枚图案都能在游戏中重新编程，还能临时镜像它们的上行。

## 想尽快看到屏幕动起来

已有验收工程时，双击 [Play-Ember.cmd](Play-Ember.cmd)，然后在游戏内输入 `/well play FC F3`。它在独立副本里实际拨动开关，自动给出四次写入和一次复位，之后开启板钟。一轮结束后会自行停钟。输入 `/well pause` 可提前停止。控制台命令只在这个副本中可用。[操作与实测报告](../../docs/ember-well.md)给出了全部命令、坐标和负载对照。

## 初次启动

1. 在经过验收的世界副本中，面向大屏。先确认手动时钟 `clk`、`reset`、`prog`、两只 `slot` 和四只 `nibble` 拨杆都关闭。
2. 只打开 `RUN`。CPU 在第 1 个上升沿完成上电复位，在第 22 个上升沿第一次写屏。启动后有一段正常的黑屏时间。
3. 展示结束后关闭 `RUN` 和手动 `clk`，等待电路稳定再离开。屏幕保持最后的灯值。需要继续时只开 `RUN`。

每个板钟周期以工程 `closure.json` 的 `timing.oscillator_gt` 为准。手动设置输入、打开 `clk`、关闭 `clk` 后，**每步都要等够 `timing.sample_gt` 个游戏刻**。在正常 20 GT/s 下，秒数约为游戏刻数除以 20。掉速时应延长等待，暂停时游戏刻不前进。离线回放页可在约 12 秒内看完一轮，网页速度不影响世界。

### 灯多久才会动

从首次自动上升沿开始，出厂程序第 `n` 拍的稳定读数需要 `(n - 1) × period_gt + sampleDelay` 个游戏刻，两个参数都在 `osc.json`。下表以连续运行且稳定在 20 GT/s 估算，向上取整到秒。灯可能提前亮起，表中给出可以可靠读取灯值的时间。不同版图请按各自记录换算。

| 板钟周期 / 自动采样延迟 | 首帧 · 第 22 拍 | 第一次下落 · 第 41 拍 | 消行 · 第 620 拍 | 下一轮首帧 · 第 667 拍 |
| --- | ---: | ---: | ---: | ---: |
| 1,124 / 1,116 GT | 20 分 36 秒 | 38 分 24 秒 | 9 小时 40 分 44 秒 | 10 小时 24 分 45 秒 |
| 1,324 / 1,316 GT | 24 分 16 秒 | 45 分 14 秒 | 11 小时 24 分 4 秒 | 12 小时 15 分 55 秒 |

先在回放页检查想要的图案，可以节省反复拨动开关的时间。进游戏体验时，只需观察到目标帧就能关掉 `RUN`，不必保持世界运行一整轮。停钟后让信号传播结束，灯屏会继续显示最终图案。自动运行只驱动一块板，手动时钟保持关闭。

## 用拨杆编程

两条 `addi x1,x0,立即数` 指令分别位于 PC 0 和 PC 64。每条有 8 位可改写立即数，定义一个宽 4 格、高 2 格的图案。每行从左到右权重是 1、2、4、8。上行占低四位，下行占高四位。

先关 `RUN` 和 `clk` 并等稳，再开 `reset`、`prog`。按下表依次设置 `slot` 和 `nibble`，**两组均从编号 0 的开关开始，1 代表开**。每行都要在 `clk` 关闭时设置输入，等稳后打开 `clk`，等稳后再关闭，继续等稳再换行。

| 行 | slot 0→1 | 出厂图案 A=F3、B=FC | 改写图案 A=FC、B=F3 |
| --- | --- | --- | --- |
| A 上 | 0 0 | 1 1 0 0 | 0 0 1 1 |
| A 下 | 1 0 | 1 1 1 1 | 1 1 1 1 |
| B 上 | 0 1 | 0 0 1 1 | 1 1 0 0 |
| B 下 | 1 1 | 1 1 1 1 | 1 1 1 1 |

写完四行后，关 `prog`，把两组开关全部归零，保留 `reset`。按相同规则给一次完整的手动时钟脉冲。关 `reset`，等稳后打开 `RUN`。普通复位不会清除刚写入的指令。改写后从第一次自动上升沿算起，第 21 拍首次写屏。加上前面 4 个写入沿和 1 个复位沿，手动验收共 26 拍。

### 临时镜像

游戏进行中，可以先停钟，等稳后保持 `reset` 关闭，打开 `prog`。`slot[0]` 打开时镜像左井上行，`slot[1]` 打开时镜像右井上行。`nibble` 保持关闭。等稳后再开 `RUN`。镜像在该井下一次执行 ADDI 取指时生效，已经下落的拼块保持原样。停钟后把 `prog` 和 `slot` 都关闭即可取消。整个操作保留原先写入的立即数。

| 尝试 | 最底行结果 |
| --- | --- |
| 出厂 A=F3、B=FC | 消行后保留 `0xC3`，两边亮、中间空 |
| 改写 A=FC、B=F3 | 消行后保留 `0x3C`，中间连续四格亮 |
| 出厂图案只镜像左井 | 消行后保留 `0xCC` |
| 缺口 A=E1、B=F7 | 最底行是 `0xFE`，不消行 |

## CPU 与显示外设

[板级 RTL](serv_well8.sv) 连接[固定版本](../frontend/evidence/serv-source.json)的原始 [SERV](../serv/rtl/serv_top.v) 内核，许可见 [ISC](../serv/LICENSE)。默认 W=4，每拍串行处理四位。板上提供 x0 和一个完整 32 位 x1。只有两条 ADDI 的立即数字段可编程。该板没有完整的 32 项寄存器堆或通用 RAM。

固件共 35 条指令。左井由 ADDI 和 SW 加载。右井由 ADDI、SLLI 和 SW 对齐并加载。CPU 给两条井各发送 14 次下落命令，再发送一次消行命令，最后用 `jal x0,-136` 跳回零。每个灯位直接来自一个保持寄存器。下落由 MMIO 写命令触发，屏幕没有独立的扫描时钟或预存帧表。

| 地址 | 有效字写入 | 控制效果 |
| --- | --- | --- |
| 0x100 | SW x1 | 清除旧图，按 x1[7:0] 在左井装入两行 |
| 0x104 | SW x0 | 仅左井下一行，顶部补零 |
| 0x108 | SW x1 | 按 x1[11:4] 在右井装入两行，左井保持 |
| 0x10C | SW x0 | 仅右井下一行，顶部补零 |
| 0x110 | SW x0 | 底行全亮时共同下移一行，否则保持 |

面向北向灯屏，像素编号按行递增，左上角为 `led[0]`，右下角为 `led[127]`。灯字用 32 个十六进制数字记录，最右两个数字是最上面一行，每行最低位在左。下表是零初态、出厂指令、W=4 的关键拍，拍号从 1 开始，JSON 里的 `edge` 从 0 开始。

| 上升沿 | 总线动作 | 观察 |
| ---: | --- | --- |
| 22 | 写 0x100 | 左井前两行，灯字低 16 位为 `0F03` |
| 288 | 第 14 次写 0x104 | 左井落地，高 16 位为 `0F03` |
| 335 | 写 0x108 | 实际写数据 `0x00000FC0`，右井顶部亮起 |
| 601 | 第 14 次写 0x10C | 两枚落地，高 16 位为 `FFC3` |
| 620 | 写 0x110 | 底行消除，高 8 位为 `C3` |
| 667 | 再次写 0x100 | 开始新一轮 |

## 复现与核验

### 只用 Python 运行 CPU

在仓库根目录使用项目支持的 Python 版本。前三条命令分别执行出厂程序、拨杆改写程序和左井临时镜像程序。最后一条生成能离线打开的出厂与改写回放。这里用 `-I -S` 隔离环境变量、用户包和第三方包，默认只使用 Python 标准库、仓库内的 HDL 代码与自研求值器，无需安装或调用 Icarus、Yosys、Slang 或 Z3。这些命令不会启动游戏。

~~~powershell
python -I -S examples/falling/well8.py --out build/twin/boot
python -I -S examples/falling/well8.py --patch 0xFC 0xF3 --out build/twin/patched
python -I -S examples/falling/well8.py --steer 1 --out build/twin/left-mirror
python -I -S examples/falling/replay8.py --out build/twin/preview.html
~~~

[只读观察器](native8.py)在板级 RTL 的临时副本上并联一组探针。这样可以保留 PC 和写数据高位等会被综合优化掉的信号。每次运行都从同一批 SERV 和板级源文件开始，原始 RTL 与签核世界保持不变。

1. [原生 RTL 参考解释器](../../src/rededa/frontend/reference_rtl_native.py)展开模块，得到独立的门级方程。观察器只接收开关序列，每拍在上升沿前采集取指、串行写回、MMIO 地址、字节使能与数据，再同时更新所有 Q 并读取 128 盏灯。若有效探针或下一状态含未知位，运行会失败。
2. [自研综合前端](../../src/rededa/frontend/native_hdl.py)独立读取未加探针的原始 RTL，逐拍复算所有灯、Q 与 D。默认 W=4 时有 356 个状态位，按寄存器名对应。
3. [指令与双井模型](well8.py)提供外部激励和预期结果，用来检查指令、总线事务和屏幕行为。原始数值来自门级求值，汇编文本来自已核对的固件。

输出目录的 `simulation.log` 按实际发生顺序记录 `FETCH`、`RF`、`STORE`、`EDGE`。在 `edges.csv` 可以逐拍检查输入、上升沿前后的 Q 和灯值。`summary.json` 记录求值来源、日志摘要、事件和核对结果。`program.S` 与 `program.hex` 展示本次运行对应的指令。

### 可选外部对照

`well8.py`、`audit8.py`、`replay8.py` 都支持 `--engine native`、`--engine icarus` 和 `--engine both`。默认使用 `native`。选用外部模拟器时才需要系统中的 `iverilog` 和 `vvp`。`icarus` 使用[原始 Icarus 测试台](bench8.sv)采集探针。`both` 会再独立运行测试台，逐行比较全部事件、输入、上升沿前后 Q 与灯值，任何差异都会终止生成，并单独保留 `icarus.log`。单元测试使用 pytest，缺少 Icarus 或 Node 时会跳过对应的可选对照。

~~~powershell
python examples/falling/well8.py --engine both --stores 2 --out build/twin/compare
uv run python -m pytest -q tests/test_well8.py
~~~

### 实体版图与游戏证据

[编译入口](build8.py)生成实体版图。[补充审计](audit8.py)重新执行两种程序，按真实引脚顺序核对所有 Q、灯和手动编程向量。版图生成及全工程校验使用项目环境。

~~~powershell
uv run python -m examples.falling.build8 --out build/twin/board
python -I -S examples/falling/audit8.py build/twin/board
~~~

已经完成游戏验收的工程可以检查游戏采样。下方 `build/twin/board` 指带 `CLOSED` 记录的完整工程，`build/twin/frames` 指含 `photo-capture.json`、`photo-views.json` 和全部原始 PNG 的时钟实拍相册。没有实拍相册时省略 `--frames` 及其路径。

~~~powershell
uv run minechip verify build/twin/board --rtl
python -I -S examples/falling/audit8.py build/twin/board --game --out build/twin/game.json
python -I -S examples/falling/replay8.py --project build/twin/board --game --frames build/twin/frames --out build/twin/replay.html
~~~

### 怎样读回放

[回放页](replay8.py)可以离线打开。先在出厂程序里点播放，或拖动时间轴，点小灯阵跳到对应的写屏时刻。切换到网格后，点任一盏灯就能看它的编号和已绑定的方块坐标。打开 CPU 追踪可以逐拍查看取指、寄存器写回片段和总线写屏。128 位灯值以 32 位十六进制文本传入网页，再用大整数运算。

| 页面内容 | 数据来源 |
| --- | --- |
| 游戏实测 | 只覆盖游戏探针实际读取的灯和 Q。典型出厂验收有 667 拍，改写验收到首次写屏为止，只有前 26 拍 |
| RTL 仿真 | 选定的 RTL 求值器捕获 CPU 内部总线和串行写回，也补充改写程序第 27 至 671 拍的灯与状态 |
| 实拍 | 相机与验收分别运行，按上升沿、采样延迟和 128 位灯值对齐。灯值不变的拍沿用最近一张匹配的原图 |
| 本地预测 | 自定义或临时镜像时按指令语义推演，保留固定节拍，隐藏未测量的写回与 Q 数据 |

编程助手可以下载拨杆表或复制试玩命令。复制的 `/well play FC F3` 等命令只适用于通过 `examples/falling/Play-Ember.cmd` 打开的试玩副本。普通存档请照拨杆表手动写入。网页本身不控制游戏。

本次发布还附有 [666 个改写程序的限速实机采样](evidence/programmed/player-lamps.csv)。用 `--console` 指向同一 ZIP 生成的 `minechip play --check-loop` 目录，可以在手动验收的 26 拍后继续读到全部灯值，页面标作“实测灯值”。这些追加采样不含内部 Q。详见[来源及复现命令](../../docs/ember-well.md#改写程序的第二次实机验证)。
