# 能回看历史的七段计数器

打开世界（本机 `build/v2/digit_history/digit_history.zip`） · [程序源码](../examples/macros/rtl/digit_history.sv) · 整片布局（本机 `build/v2/digit_history/index.html`） · 宏与接线（本机 `build/v2/digit_history/macro.html`） · 签核（本机 `build/v2/digit_history/closure.json`）

![实测第 16 拍，显示 5 和点](images/digit.png)

## 开机

在 Java 26.4 打开 **MineChip · digit_history**。初始各拉杆关闭，只打开 `RUN`。第一拍灯组输出 `3F`，第六拍为 `6D`。从 0 数到 9 后重新开始，并翻转小数点。每拍实测 1,380 游戏刻，正常 20 GT/s 时约 69 秒。可在打开 RUN 后尽快输入 `/tick sprint 8380` 加速至数字 5 附近。需要命令权限，普通运行不需要输入命令。

所有拉杆在 Y=66、Z=−58 的同一行。以下是**接触方块**的 X 坐标。

| X | 拉杆 | 作用 |
| ---: | --- | --- |
| 20 | tap[0] | 选择信号的低位 |
| 24 | reset | 同步复位数字、写指针、点和输出，保留 SRAM 内容 |
| 30 | clk | 手动上升沿，连续运行时保持低 |
| 35 | RUN | 启停板载振荡器 |
| 40 | hold | 上升沿时保持全部状态，reset 优先 |
| 44 | tap[1] | 选择信号的高位 |

`tap[1:0]` 的 00 输出当前字形，01 输出向前三次写入的字形，10 输出向前八次写入的字形，11 熄屏。熄屏时计数和写入仍继续。刚开始时没有填满的历史槽位为零。暂停计数用 `hold`。若要改变输入，建议先关 RUN，等待脉冲和写回结束，保持手动时钟为低，设置输入并稳定后再给上升沿。

游戏内的八盏实际灯是二进制段码。`led[0]` 至 `led[6]` 对应 a 至 g，`led[7]` 为小数点。设计台按灯位把同一份实测数据解码成七段数字。它不影响世界内运行。

## 宏和证据

字形 ROM（本机 `build/memory-pdk/rom_digit_segments`） 有 10 个 7 位字。双读 SRAM（本机 `build/memory-pdk/sram_2r1w_8x8`） 存储 8 个完整段码。写指针指向下一次要覆盖的最旧字。因此八拍回看与写入使用同一行，采样得到更新前的数据。三拍回看由另一个读口完成。两块硬宏合计核对 7,532 个方块、46 个宏引脚。整片 39,454 个方块、80 位状态和 8 个输出，证明覆盖 88 个端点，14 个实体 IO 均有连接。

[独立时间模型](../examples/macros/digit_check.py)逐一核对灯、控制状态和历史字。两轮各 194 次手动采样，每轮 64 个上升沿，包含 2 次复位、31 次保持、3 种读法各 9 次以及 4 次熄屏。冷读回共 34 个样本，存储和外围共 43 位为高。自动段另有 24 拍。第 16 拍 `ED` 解码成数字 5 和点。

```powershell
python -m examples.macros.digit_check build/v2/digit_history
python -m minechip verify digit_history --rtl
```

![Java 中的控制台](images/cabinet.png)

[生成或更换存储宏](memory-pdk.md) · [复现从 RTL 到存档的过程](reproduce.md)
