# 长距离外部输入

在「RTL → 布局」设置「输入距离」后，所有数据拉杆位于矩阵入口以西相同距离。可选周边引脚（中继器）或动力铁轨（侦测器链）。只对矩阵的稳定数据输入使用，支持 7 到 256 格。留空保持默认布线。现有不指定距离的 `--io rail` 仍使用原先的竖向接收器。

```powershell
minechip examples/long_input.sv --input-span 69 --io pads --mapper factor --effort fast --trace examples/long_input.csv --out build/wire69
minechip examples/long_input.sv --input-span 69 --io rail --mapper factor --effort fast --trace examples/long_input.csv --out build/rail69
minechip compare build/wire69 build/rail69 --matched
minechip export build/rail69 --rotate 90 --out build/rail69-east
```

[示例激励](../examples/long_input.csv)连续改变并重复保持电平，最后回到 0。两份版图均为 75 × 6 × 1 格，含相同的读出和支撑。下列为 LVS 提取与 RedProof 核对后的离线结果。

| 输入路线 | 方块 | 延迟 RT | 手动采样等待 GT |
| --- | ---: | ---: | ---: |
| 中继器 | 116 | 39 | 106 |
| 6 段动力铁轨 | 137 | 12 | 64 |

本例用 21 个额外方块换取 27 RT 延迟缩短。铁轨链中每段 2 至 9 格，中间侦测器只转发 2 GT 脉冲。末端铜灯恢复持续电平，比较器读出。6 段链的输入部分耗时 7 RT，表中 12 RT 还包含其后的逻辑和输出。

[提取器](../src/rededa/verify/fastline.py)从读出器件反查至外部拉杆，要求每段有独立支撑、正确方向、唯一驱动和无分支线路。`physical.json` 的 `rail_paths` 逐段列出坐标。`closure.json` 的 `timing.rail_check` 记录四次边沿的离线脉宽、复原与更新预测。预测只覆盖输入链。整板更新量与峰值以实际完成 Java 验收的 `report.json` 中 `activity` 为准。

## 实机对照

两种 69 格输入线分别连接直通模块和 [BCD 计数器](../examples/clocked/bcd_counter.sv)的同步复位，四份工程均在 Java 26.4 完成放置、重载、`verify --rtl` 和 `compare --matched`，状态为 `CLOSED`。计数器采用外部时钟、矩阵和墙柱，命令将上方示例的源文件换为计数器，去掉 `--mapper factor --trace examples/long_input.csv` 并加 `--clock-source external --return-path wall`。下表按中继器 → 铁轨排列，统计重载轮的整板活动。

| 设计 | 回读样本 | 方块 | 延迟 RT | 手动等待 GT | 累计变化 | 邻居调用 | 单刻峰值 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 直通 | 2 × 13 | 116 → 137 | 39 → 12 | 106 → 64 | 328 → 968 | 2,592 → 20,752 | 2 → 20 |
| BCD 同步复位 | 2 × 262 | 1,324 → 1,345 | 60 → 52 | 148 → 132 | 24,658 → 33,618 | 314,148 → 568,388 | 26 → 26 |

铁轨直通线的 968 次变化中，铁轨占 792 次、侦测器占 96 次、铜灯占 16 次。速度收益伴随更新开销，优先留给需要缩短传播时间的长线。时序矩阵将两种输入线下移四格，在入口使用两次反相恢复，避免邻近反馈火把串扰。

保持拉杆至少一个 `period_gt` 再切换下一次，确保全部区块一直处于模拟范围内。中途拆改线路、快速连续拨动或局部卸载可能造成漏脉冲。恢复时先将拉杆归零，清空链上脉冲并确认接收铜灯未点亮。该模式不接入可能有毛刺的内部逻辑、时钟主干、环振或存储宏。
