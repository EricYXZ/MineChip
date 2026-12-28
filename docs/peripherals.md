# 常用外设 RTL 模板

桌面端「设计模板 → 常用外设」可打开可编辑副本。所有位号按 RTL 下标书写。示例可单独编译，也可作为子模块加入自己的工程。

| 模板 | 输入输出与时序 |
| --- | --- |
| [seven_segment](../examples/peripherals/seven_segment.sv) | 四位 `digit` 译成高有效段码。位 6 至 0 依次为 g、f、e、d、c、b、a。0 至 9 显示数字，10 至 15 全灭 |
| [button_debounce](../examples/peripherals/button_debounce.sv) | 输入保持同一值达到 `SAMPLES` 次采样后更新 `down`，默认 3 次，最小 2 次。首次按下时 `pressed` 高一拍，持续按住不会连发。同步 `reset` 清除历史。用于稳定后采样的拉杆输入 |
| [pixel_buffer](../examples/peripherals/pixel_buffer.sv) | 4×4 像素。写口 `draw_x, draw_y, color` 在 `we=1` 的上升沿写入。读口 `scan_x, scan_y` 独立异步选址，待传播稳定后读 `pixel`。同址写入后会读到新值。默认每像素 2 位，参数为 `BITS` |
| [uart_tx](../examples/peripherals/uart_tx.sv) | 8-N-1 逻辑电平发送器，每拍一位。空闲时 `tx=ready=1`。在 `ready && valid` 的上升沿锁存数据并输出低起始位，接下来八拍低位在先，第十个比特为高停止位。忙时改变输入不影响当前帧。电路用于演示串行时序，实际速率由板钟决定 |
| [tick_divider](../examples/peripherals/tick_divider.sv) | 每累计 `DIVISOR` 个已使能时钟输出一拍 `tick`，`enable=0` 时暂停计数并拉低脉冲。同步复位。`WIDTH` 至少为 1 且 `DIVISOR` 在 1 至 2 的 WIDTH 次方之间。将 `tick` 用作同步使能即可 |

## 编译和试验

```powershell
minechip examples/peripherals/seven_segment.sv --effort fast --out build/digit
minechip simulate build/digit --bits 1001
minechip examples/peripherals/button_debounce.sv -P SAMPLES=3 --effort fast --out build/debounce
minechip simulate build/debounce --inputs '{"button":1}' --steps 3
minechip examples/peripherals/pixel_buffer.sv --effort fast --out build/frame
minechip examples/peripherals/uart_tx.sv --effort fast --out build/serial
minechip examples/peripherals/tick_divider.sv -P DIVISOR=5 -P WIDTH=3 --effort fast --out build/divider
```

`--bits` 遵循工程输入表顺序。分次调用仿真时将上次返回的 `state` 交给下一次 `--state`，或在桌面试验台连续推钟。串口空闲高使用[常量上电初值](rtl.md)。帧缓冲使用内置 `minechip_sram_1r1w`，工程内附独立的存储行为模型和可复用的[硬宏](macro-export.md)。内存工程的交互试验使用稳态仿真，暂不适用普通逻辑的 GT 预检。

## Java 26.4 验收记录

使用各模板的默认参数和 `--effort fast`，在独立世界执行 `release --no-install --runs 2` 后再执行 `verify --rtl`。五份工程均为 `CLOSED`。每轮样本包括测试计划为恢复初态安排的额外采样。变化与邻居调用取自重载轮手动驱动记录。各模板激励不同，累计量不能直接比较。

| 模板 | 方块 | 结构延迟 RT | 每轮样本 | 累计变化 | 邻居调用 | 单刻峰值 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| seven_segment | 1,705 | 73 | 17 | 4,626 | 101,760 | 20 |
| button_debounce | 884 | 97 | 378 | 44,280 | 798,800 | 17 |
| pixel_buffer | 5,119 | 110 | 210 | 58,894 | 847,806 | 31 |
| uart_tx | 4,275 | 146 | 193 | 83,260 | 1,355,040 | 52 |
| tick_divider | 1,162 | 115 | 234 | 33,362 | 601,732 | 17 |

帧缓冲还经过冷启动后 34 次只读采样，写入的 20 个高电平位全部保留。去抖和分频模板使用板钟，周期分别为 224 和 260 GT。串口采用外部推钟。

[回归用例](../tests/test_peripherals.py)从提取出的实际网表驱动五个模板，覆盖全部 16 种显示输入、不同去抖窗口、暂停与复位、多个连续字节和所有像素地址。每次改动工程后，可用 `minechip release 工程目录 --no-install` 另做 Java 实机验收。
