# Java 26.4 逐刻标定

三档夹具都在独立的原版平坦世界运行。每路用真实拉杆分别驱动中继器、比较器、动力铁轨和红石粉，旁边的红石灯核对操作结果。每次运行包含 102 组向量，每组 48 GT，共 4,896 GT。比较器密度与区块数分别变化。所有被测区块均已加载，探针在服务端执行原版冲刺时记录单调时钟。

| 并行组数 | 方块 | 区块 | 方块实体 | 实测满载 GT/s | 整段平均 MSPT |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 84 | 1 | 9 | 5,929.65 | 0.1686 |
| 8 | 624 | 8 | 24 | 4,436.38 | 0.2254 |
| 32 | 2,624 | 32 | 224 | 2,347.14 | 0.4261 |

## 复验数据

在仓库根目录运行下面的命令。只需 Python 和项目已有依赖。它会逐项核对原始时间戳、逐向量统计、采样边界与哈希，再从分组中位数拟合系数。压缩包仅含 CSV、JSON 测量记录。复验时根据夹具规格独立生成布置坐标和输入语句，再与原始哈希逐一核对。

```powershell
python tools/calibrate_wallclock.py --verify src/minechip/pdk/wallclock.json --evidence benchmarks/wallclock/samples.json --archive benchmarks/wallclock/evidence.zip
```

如需用本机 Java 26.4 重新标定，先按常规方式准备实验室环境，再执行以下命令。用第一条打印的三个独立目录替换第二条中的占位符。重新拟合时写入新的目录，可保留各次硬件与负载的差异。

```powershell
python tools/calibrate_wallclock.py --capture 1 8 32
python tools/calibrate_wallclock.py --out build/my-profile.json --evidence build/my-samples.json --archive build/my-trace.zip <小型目录> <中型目录> <大型目录>
```

## 计量与拟合

- `wallclock.csv` 的 `start_ns` 来自服务端 tick 开始时的 `System.nanoTime()`。相邻时间戳之差包含调度和测量开销。4,896 个时刻形成 4,895 个实测间隔。满载速率取首末 GT 差除以首末时间差，不裁掉抖动。自动振荡试验按运行段加总，排除两段之间的停钟。
- `tick_ns` 为同一 GT 内从服务端开始到活动采样点的耗时。拟合排除前 256 GT 的预热，用全部计数为零时的中位数表示该夹具的静息负载。静态拟合的列为常量、实际覆盖的区块数、实际放置的方块实体数。
- 活动项按同刻六种事件计数分组。每组至少 3 个样本，采用扣除本组夹具静息负载后的耗时中位数，权重为样本量且封顶 20。特征按加权二范数归一化，使用非负岭回归，正则系数 0.015。所有块状态变化和邻居回调各计一次，动力铁轨、红石粉、红石粉邻居回调及含方块实体的块状态变化为附加项。
- 这三档数据没有分辨出静止比较器独立于区块的额外每刻成本，非负拟合将该项置为 0。方块实体参与状态变化的附加项已实测。模型不含玩家、其他模组、未知方块实体内部工作或任意区块加载开销。参考机的时间只能用作比较，不保证任意机器能达到相同速度。
- 每次运行最多记录 250,000 GT。未完成、存在区间缺口、计数不一致或基准覆盖不足的运行均不能标定。保留 `activity.csv`、`timing.csv` 和 `status.json` 作为交叉核验依据。测量不改变样本合格条件。

## 留出验证

[独立验证档案](trials.zip)仅包含八次运行的状态和逐 GT 时间戳。两份组合逻辑、两份板钟项目取正常验收窗口，另有四轮按 ABBA 顺序运行的 240 拍时钟试验。`python -m tools.check_wallclock_trials` 会检查样本连续性、分段、摘要、时钟边沿数、校准系数、时间换算和实际排序。结果见[墙钟说明](../../docs/wallclock.md)。`short_order` 中的第二项为 false，保留了 24 拍首测与预测不一致的事实。两次反序长测合计 960 个有效板钟边沿，分段合并后 `long_order` 为 true。

## 历史计时包

compact、die、interconnect、stacked 和 weave3 的 20 个原始计时包共约 225 MiB。日常编译、MCP 和汇总检查无需这些文件。若要完整回放，在含历史提交的仓库根目录执行以下命令。将 `weave3` 换成相应的目录名可只恢复所需的一组。恢复的 ZIP 由 Git 忽略，源码分发也会排除它们。

```sh
git restore --source=e4a96d94b2a1256cda698c2fcda4ef680b860fc0 --worktree -- ':(glob)benchmarks/wallclock/picorv32/weave3/take-*.zip'
python -m tools.weave3_replay
```
