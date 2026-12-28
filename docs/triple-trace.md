# 双读单写存储器的三地址联合验证

[three_port_ram.sv](../examples/macros/rtl/three_port_ram.sv) 用一个 `rededa_sram_2r1w` 宏提供两个异步读端口和一个上升沿写端口。默认深度 5、字宽 3，只有 15 个存储位。每个地址总线能表示 0 到 7。地址 5、6、7 读出零，写入时不选择任何行。两个读口可以选择同一行，也可以与写地址重合。读写碰到同一行时，上升沿前读出旧字，写入并传播稳定后读出新字。

[测试生成器和实测检查器](../examples/macros/triple_trace.py) 先用整数数组建立独立的读写模型，再用移位和掩码操作一个完整的状态整数，重新核对每行的读数和全部状态位。Icarus 还会仿真正式的 2R1W 行为模型。仿真只在第一个样本之前建立一次全零初态。

## 本次 Java 26.4 实测

编译后的版图包含 3,587 个非空气方块，尺寸为 45 × 38 × 59，无红石粉。独立提取的物理图经 Yosys 和 Z3 证明，6 位输出与 15 位下一状态共 21 位全部通过。下表来自 `build/v2/three_port_ram` 的两次主程序记录和非零状态重载记录。

| 记录 | 样本数 | 上升沿 | 逐位写入窗口 | Q 电平翻转 | 末次采样 GT |
| --- | ---: | ---: | ---: | ---: | ---: |
| placed | 1,874 | 624 | 1,080 | 593 | 191,741 |
| reloaded | 1,874 | 624 | 1,080 | 593 | 191,741 |
| retained | 65 | 0 | 0 | 0 | 12,598 |

两次主测都从同一个安静的全零世界分别加载。每轮有 360 次合法且开启写使能的访问，每次打开所选行的三个存储位。逐坐标检查锁定中继器的事件后，全部 1,080 个窗口的解锁到重新锁定间隔均为 16 游戏刻。没有检测到未选中行、无效地址或禁止写入时的多余 Q 变化。窗口内发生的 593 次电平翻转只统计存储位，不能用作整个芯片的更新成本。

冷读回复用第二轮结束时保存的世界。读取前与读取后的存储快照摘要相同，时钟始终为低。第一个采样已包含非零状态，随后检查两个读口的所有 64 种地址配对，再把拉杆归零。独立 CLI 复核两轮的 3,748 个样本和 65 个冷读回样本，不会启动客户端。

## 样本与覆盖

[主程序 CSV](../examples/macros/traces/three_port_ram.csv) 与[冷读回 CSV](../examples/macros/traces/three_port_ram.readback.csv) 共 1,939 行数据。主程序包含首尾两个静止样本。每次访问分别记录数据建立且时钟低、上升沿后时钟高、下降沿后时钟低三个稳定状态。时钟翻转时其余输入保持不变。

| 主程序阶段 | 上升沿 | 检查内容 |
| --- | ---: | --- |
| 逐位翻转 | 30 | 每行的每一位独立从 0 变 1，再从 1 变 0。两个读口交替观察写入行和邻行。 |
| 预置 | 5 | 两个读口都选中写入行，写入可区分的旧字。 |
| 写使能打开 | 512 | 穷举 W × R0 × R1 的全部三元组。320 种有效写入都改变目标字，192 种无效写都携带非零数据。 |
| 写使能关闭 | 72 | 用 `W = (R0 + R1) mod 8` 覆盖任意两条地址总线的全部有序配对，再单独访问八种三地址一致的情况。 |
| 留存 | 5 | 从行 0 到行 4 分别写入 3、6、1、4、7，供保存重载复验。 |

512 组是**开启写使能时的完整地址三元组覆盖**。禁止写入用两两覆盖和三地址冲突补充。没有声称穷举写数据、旧内容和所有控制组合。任意旧状态的逻辑关系另由形式证明检查。

| CSV 列 | 位序 |
| --- | --- |
| `drive` | `we`、`waddr`、`raddr0`、`raddr1`、`din`、`clk`，默认共 14 位 |
| `expected` | `dout0` 后接 `dout1`，默认共 6 位 |
| `expected_q` | 从 `memory.mem[0][0]` 到 `memory.mem[4][2]`，默认共 15 位 |

每条多位总线的最低位排在左端。结束时 `drive` 全零，两个读口都指向第 0 行，其数值为 3，所以灯串是 `110110`。最终 Q 字符串为 `110011100001111`。

## 离线复验与再生成

在 MineChip 根目录执行。首条命令重新生成并比较默认向量，再由 Icarus 核对 1,939 个观测值。第二条命令编译到新目录并执行物理签核。第三条命令检查端口、状态顺序、签核结果和预期程序。最后一条命令专门核对已有的两轮实测和冷读回，需要完整游戏证据。

```powershell
python -m examples.macros.triple_trace --simulate
python -m minechip examples/macros/rtl/three_port_ram.sv --macro chip --clock-source external --trace examples/macros/traces/three_port_ram.csv --offline --out build/three_port_check
python -m examples.macros.triple_trace --project build/three_port_check
python -m pytest -q tests/test_triple_trace.py
python -m examples.macros.triple_trace --project build/v2/three_port_ram --measured
```

`--measured` 分别核对 placed 和 reloaded 的初态、样本序号、驱动事件、时钟电平、静默窗口、所有灯和 Q。检查器还会把每次有效写入对应到实体中继器坐标，并验证它先解锁、按需翻转、最后重新锁定。最后对照冷重载首读、65 个低时钟样本与前后世界快照记录。缺失日志、错误的写脉宽、错误的位线坐标或冷读期间多出的写事件都会导致检查失败。

## 其他规格

```powershell
python -m examples.macros.triple_trace --depth 8 --width 8 --simulate --out build/triple8
python -m minechip examples/macros/rtl/three_port_ram.sv -P DEPTH=8 -P WIDTH=8 --macro chip --clock-source external --trace build/triple8/three_port_ram.csv --offline --out build/triple8_chip
python -m examples.macros.triple_trace --depth 8 --width 8 --project build/triple8_chip
```

生成器接受整数 `DEPTH ≥ 2`、`WIDTH ≥ 1`。对较宽的字，逐位翻转会同时覆盖部分独立地址三元组，从而省去重复试点。8 × 8 实例使用 1,802 个主样本与 65 个读回样本，已通过 Icarus。主程序与复读若仍超过 2,000 行，生成器明确拒绝该配置。该限制只针对这一套要求完整覆盖的工作负荷。
