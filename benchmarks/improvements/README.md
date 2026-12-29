# 改进验收记录

## 26 份扩展工程

[扩展实测表](expansion.csv)涵盖 5 个存储与混合宏、5 个门控或时钟网络、5 个硬宏互联、3 个复合逻辑、2 个重定时与读流水线、4 个强度设计及 2 个墙钟对照。每份均经过两次独立加载与重新证明，共 8,168 个常规样本。存档与冷启动验证、额外板钟冲刺单独统计。

从保留工程目录的工作区可执行 `python -m tools.verify_expansion build/expansion --output build/recheck`，按表中相对目录重新提取并回放原始 RTL、物理证明和两轮证据。没有本地世界时仍可用 `python -m tools.check_wallclock_trials` 复核[时钟对照](wallclock-trials.json)以及 240 拍的长测结果。短测与持续负载的差异见[测量说明](../../docs/wallclock.md)。

## 原 20 项对照

[Java 实测表](java26.csv)覆盖 4 个时钟主干、2 个跨宏互连、6 个独立时钟和锁存器工程、8 个信号强度工程。20 个工程均通过 Java 26.4 干净存档的两轮独立加载，合计 7,700 个采样点。保留非零强度后追加的冷启动、板钟启停、装配数据包和以前的器件验收另行统计。

## 离线复现

从仓库根目录执行。使用空目录，已有结果可反复复核。

```powershell
uv run python -m tools.verify_improvements build/comparison --baseline --index --csv build/local.csv
uv run python -m tools.verify_improvements build/comparison --verify --baseline
```

打开 `build/comparison/index.html`。左侧切换四组同条件对照，右侧检查两个方案的开销。工程列表里的链接可以查看实际版图、分层施工图和证明。整个目录可离线移动。只跑离线编译时，实际更新量留空，结果为 `LAYOUT_PROVED`。

- `--baseline` 比较固定输入和硬件结果。包括模块名、参考 RTL、物理证明图、逐方块装配命令、采样计划、尺寸、体积、延迟、手动等待、板钟周期和每轮样本数。装配与采样文件的摘要统一换行符，仍逐条绑定方块、引脚、测试向量和探针。不同时间重建时，父工程的签核摘要可能改变。
- `--verify` 重放已有目录中的证明。检测到 `CLOSED` 时一并核对两轮实测、世界 ZIP 与实际存档，不启动游戏。指定 `--index` 或 `--csv` 才会写出新的汇总文件。
- `--lab` 需要预先配置[本机实验环境](../../docs/runtime.md)，将依次启动隔离客户端，在新的目录中重新制作和验收全部 20 份世界。不会安装到玩家存档。此选项耗时明显长于离线编译，与 `--verify` 互斥。

## 读数

`manual_wait_gt` 是一次手动操作的保守等待时间。只有板载环振具有 `board_period_gt`。时钟线与数据线的物理开销不能互换。四组配对同时要求 `minechip compare --matched` 通过。两侧采用相同 RTL、激励和预算。更新次数和峰值来自第二轮 Java 活动记录，在新的实测中独立报告。

- [外部和板载时钟主干](../../docs/input-lines.md)均比较 69 格的中继器与铁轨。
- [逻辑硬宏](../../docs/logic-links.md)对照使用同一对已证明的发送和接收模块。
- [四位门控寄存器](../../docs/events.md)与显式保留 D 端回送的实现对照。
- [Hex 电路](../../docs/hex.md)覆盖饱和加减、比较、阈值、保持、译码、选择和串联显示。
