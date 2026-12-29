# 余烬双井 · 可烧录的 VexRiscv 红石主板

[板级 RTL](../examples/vexrom/flash_open.sv) · [CPU 源码](../examples/vexrom/VexRiscv_flash.v) · [出厂汇编](../examples/vexrom/well.S) · [交替程序](../examples/vexrom/paired.S) · [指令和烧录指南](../examples/vexrom/README.md) · [版图导入](implementation.md)

**`vex_flash8` 是当前推荐板。** MineChip 把五级流水线、寄存器堆、程序 ROM、时钟、输入面板和灯屏做成同一块红石电路。8 列 × 16 行共有 128 盏独立驱动的灯，实际展示面宽 15 格、高 31 格，像素数是旧 4×6 板的 5.33 倍。

演示为原创双井落块玩法。玩家给两块拼片指定形状，处理器依次写入装载、下落与消行指令。左右井合并填满底行时才消除。出厂程序先左后右，第二份程序交替下落。目前没有随机生成、计分或旋转。

## 在原版里启动和编程

打开 Java 26.4 单人世界 **MineChip · 余烬井 8×16 | VexRiscv · 可烧录**。初次进入时手动时钟、八根输入拉杆都应关闭。面向灯屏，只开绿色 RUN，第一帧在第 12 拍稳定。暂停时关 RUN，再等当前时钟脉冲走完。普通存档无需测试模组，取指和显示均由红石完成。

| 控件 | 原版出厂存档坐标 | 投影以最小角为原点的偏移 |
| --- | --- | --- |
| 左上角至右下角 | `(116,109,-22)` 至 `(102,79,-22)` | `(112,55,0)` 至 `(98,25,0)` |
| RUN、STEP | `(108,70,-22)`、`(103,70,-22)` | `(104,16,0)`、`(99,16,0)` |
| RESET、WRITE、S0、S1、D0、D1、D2、D3 | Y=66，Z=−22，X 从 116 递减到 102，间距 2 | Y=12，Z=0，X 从 112 递减到 98，间距 2 |

关 RUN 和 STEP，等稳，开 RESET 与 WRITE。下面的程序把两条 ADDI 立即数改成 `FC F3`。每行先设置选择和数据，等待稳定，开 STEP，等稳，关 STEP，再等稳。每段保守等待 2,064 游戏刻，即 20 GT/s 下约 103.2 秒。D0 到 D3 的位权依次是 1、2、4、8。

| 写入行 | S0、S1 | D0、D1、D2、D3 |
| --- | --- | --- |
| 左块上行 | 0 0 | 0 0 1 1 |
| 左块下行 | 1 0 | 1 1 1 1 |
| 右块上行 | 0 1 | 1 1 0 0 |
| 右块下行 | 1 1 | 1 1 1 1 |

写完关 WRITE、S0、S1 和四根 D，保持 RESET 开，给一次完整 STEP 脉冲。关闭 RESET，等稳后再开 RUN。出厂图案消行后底行是 `C3`，改写后是 `3C`。四个半字节存储在独立的红石寄存器里，普通同步复位保留改写。它们只覆盖字 0 和字 16 中 ADDI 的部分立即数。替换整个程序需用下方烧录器。

## 按机器码烧录，不重做综合

先从仓库根目录生成一次主板。若已有 `build/ember/flash8`，跳过前两行，选择新的烧录目录即可。没有安装游戏也能生成和检查两份投影。

~~~powershell
uv run python -m examples.vexrom.flash_chip --out build/ember/flash8
uv run minechip export build/ember/flash8 --verify
uv run minechip flash build/ember/flash8 examples/vexrom/paired.S --out build/ember/my-pair
uv run minechip export build/ember/flash8 --burn build/ember/my-pair --verify
~~~

需要世界时，先为出厂工程做一次实机验收。已是 `CLOSED` 的出厂工程可省略第一行。第二行复用上一节的烧录目录，在投影之外另生成世界。第三行启动隔离客户端，检查交替程序的 98 个上升沿，第四行按需安装独立副本。

~~~powershell
uv run minechip release build/ember/flash8 --no-install
uv run minechip flash build/ember/flash8 --out build/ember/my-pair --world
uv run minechip flash build/ember/flash8 --out build/ember/my-pair --check 98
uv run minechip flash build/ember/flash8 --out build/ember/my-pair --install
~~~

[两遍汇编器](../src/rededa/synth/rv32_assembler.py)生成 64×32 位机器字。首条 `addi x1,x0,0xF3` 对应 `0x0F300093`。六根地址线来自 `cpu.iBus_cmd_rData_pc[7:2]`。第 `i` 字的第 `b` 位在出厂世界坐标 `(204−2i,60,58+2b)`，其中 `i=0..63`、`b=0..31`。对应位置有火把编码 1，空气编码 0。读取时看火把的输出，存储时看火把是否存在。32 根数据线回到指令口，所有机器字由存档中的实体方块决定。

[烧录器](../src/minechip/flash.py)先检验固定硬件和所有字的合法性。第二份程序改变 50 个机器字、229 个存储位置，新增 59 只、移除 170 只火把。世界副本只需为已选中的第 0 行登记两个原版更新刻，重新读回全部 2,048 位后才发布。CPU、译码、布线和灯屏保持原样。输出投影按新内容计算停钟状态，相关线网的供电属性可随首字一起改变。

## 实机速度和负载

板钟周期 1,568 GT，上升沿后第 1,560 GT 采样。自首次上升沿算，第 `n` 拍需要 `(1,568 × n − 8) / 20` 秒，以下按 20 GT/s 估算。掉速和暂停会额外增加时间。

| 出厂板钟拍数 | 画面 | 原版约需 |
| ---: | --- | ---: |
| 12 | 左井出现第一枚 | 15 分 40 秒 |
| 40 | 左块落底 | 52 分 16 秒 |
| 54 | 右井装入第二枚 | 1 小时 10 分 33 秒 |
| 82 | 底部两行读作 FF C3 | 1 小时 47 分 8 秒 |
| 84 | 消行后剩 C3 | 1 小时 49 分 45 秒 |
| 94 | 后续循环的第一帧 | 2 小时 2 分 49 秒 |

可双击 [Play-Ember.cmd](../examples/falling/Play-Ember.cmd) 或运行 `uv run minechip play build/ember/flash8 --rate 600`。限速试玩只在一次性副本里增加开关控制和观察界面。`/well edit` 画图，`/well play FC F3` 拨动实际拉杆后运行，`/well pause` 停钟，`/well next` 前进到下一次变灯，`/well desk` 回到面板。普通存档没有这些命令。此工具不向 CPU 提供机器字，不填屏、不写寄存器。

试玩默认上限 600 GT/s，可降至 200。每 24 GT 让出时间，限制 Java 堆 1,536 MiB、两个可见处理器、4 区块渲染、24 FPS 和较低优先级。关闭世界才能释放常加载区块。机器本身占 218 个区块，带展示台的存档加载 222 个。不能据此保证任何电脑都不会掉帧。

| 同一 94 拍程序 | 原始可烧录布线 | 优化布线 | 变化 |
| --- | ---: | ---: | ---: |
| 方块数 | 494,871 | 482,137 | −2.57% |
| 板钟周期 GT | 1,844 | 1,568 | −14.97% |
| 方块状态变化 | 5,141,597 | 4,212,284 | −18.07% |
| 邻居更新调用 | 73,786,138 | 57,759,634 | −21.72% |
| 单个 GT 的最高变化数 | 1,841 | 1,947 | +5.76% |

[交替轴时钟树](../src/rededa/pnr/htree.py)让寄存器共用时钟干线，[活动驱动回送](../src/rededa/pnr/activity_route.py)选择 25 条墙柱回送，保留其余 413 条原结构。实测锁定时钟偏差为 0 GT，建立余量为 12 RT。外接尺寸从 210×141×255 变为 211×142×255。更新次数反映这段游戏工作负载，不能当作瓦数。和旧版固定程序 `vex_well8` 的 3,640,578 次状态变化相比，可换程序仍有额外代价。

## 堆肥桶是否更紧凑

[堆肥桶阵列](../src/rededa/pnr/composter_rom.py)用 0 到 6 和 8 八个稳定等级存三位，避开会熟化的 7。每个字用 11 个桶，最高填充位为零。共 704 个存储桶，另用 66 个参考桶。共享比较器链选择行，[转换电路](../src/rededa/pnr/composter_adc.py)再把 11 路模拟信号恢复成 CPU 使用的 32 根二值线。

| 实测指标 | 火把 ROM | 堆肥桶 ROM |
| --- | ---: | ---: |
| 独立宏占地，含选择和输出转换 | 12,707 | 11,455 |
| 独立宏方块数 | 18,451 | 16,975 |
| 接口适配及竖线在内的 ROM 方块数 | 22,067 | 21,394 |
| 整机方块数 | 482,137 | 481,472 |
| 整机 94 拍状态变化 | 4,212,284 | 5,098,067 |
| 整机 94 拍邻居更新 | 57,759,634 | 71,066,122 |
| 每 GT 最高变化数 | 1,947 | 2,019 |
| 板钟周期 GT | 1,568 | 1,648 |

独立宏的占地少 9.85%，接入原有 32 线接口后，整机只少 665 个方块，三轴尺寸相同。两台机器按相同测试方法各暂停一次并跑完 94 拍，堆肥桶版比火把版多 21.03% 状态变化和 23.04% 邻居调用。优先减轻负载时选火把版。用 `uv run python -m examples.vexrom.multilevel build/ember/flash8 --out build/ember/analog-copy` 重建实验板。其验证覆盖全 64 地址的静态转换、接口延时和本次整机运行。普通 `flash` 命令目前只面向火把版。

## CPU 来源和证明范围

原始 [VexRiscv](https://github.com/SpinalHDL/VexRiscv) 取自 [LiteX 固定版本](https://github.com/litex-hub/pythondata-cpu-vexriscv/blob/642ecfed1c84460555d6d803d660cc60cfc1ecb6/pythondata_cpu_vexriscv/verilog/VexRiscv_Min.v)。[派生脚本](../examples/vexrom/socket.py)保留流水线、冒险处理、算术、移位、跳转与 Wishbone 写总线，寄存器编号限 x0 至 x3，指令限 ADDI、SLLI、指定地址的 SW 与页内 JAL x0。装载、CSR 和异常等路径未部署。五个总线地址的功能见[编程表](../examples/vexrom/README.md)。

[开放指令口证明](../src/rededa/verify/socket_proof.py)将 32 位数据独立设为自由输入，另有 8 个面板输入。全零启动下，先证 467 位下一状态和 128 个输出，再证明保留的 438 位下一状态与 128 个输出。时序检查覆盖全部 2,048 个潜在存储位。形式结论适用于这一派生核的二值模型。与未裁剪上游的对照为三组共 290 拍的行为测试。

[独立环境重建](../tools/audit_native.py)重放了相位和物理证明，汇编另一程序，并逐字节匹配 18 份文件，包含投影、整片 NBT 和分片包。[早期固定固件板](../examples/vexriscv/README.md)和 [SERV 板](ember-well.md)保留作对照。
