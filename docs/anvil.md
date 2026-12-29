# 直接核对存档中的芯片

[Anvil 读取器](../src/rededa/export/anvil.py) 只读已经落盘的 Java 版主世界。可以传入世界目录或含一个世界的 ZIP，读取时不需要启动 Minecraft。建议在保存并退出后检查。游戏仍在写盘时，多个区块可能属于不同的保存时刻。

## 如何使用

```python
import json
from pathlib import Path
from rededa.anvil import audit, read_blocks

folder = Path("build/full_adder")
layout = json.loads((folder / "layout.json").read_text(encoding="utf8"))
world = folder / "full_adder.zip"
report = audit(world, layout)
print(report["status"], report["counts"])
if report["status"] != "PASS":
    print(report["differences"][:10])
    raise SystemExit(1)

blocks = read_blocks(world, report["box"]["low"], report["box"]["high"])
print(blocks[(16, 60, 0)])
```

坐标为 X、Y、Z。low 和 high 都包含在内，默认向六面各扩一格。margin=0 可只读取本体范围，margin=2 可进一步检查周边。返回字典使用坐标元组作为键，方块状态省略 minecraft 前缀，属性按字母顺序排列。读取器返回边界内的每个非空气方块，包括额外导体、地面和标牌。它不按原版图坐标过滤，也不依赖网名、角色标签或测试日志。若要在存档上重新提取逻辑，请使用这些读回的实际状态。

## 审计范围

| 项目 | 判定规则 |
| --- | --- |
| 几何比对 | 从 blocks 的前三列推导边界，用第四列比对材料与静态属性。重复坐标、缺块、错块、错方向、延迟或比较模式错误均失败。 |
| 周边干扰 | 扫描本体与边缘中的未声明方块。额外红石块、粉线、导体或设备都会失败。允许在外框放普通干燥告示牌。兼容旧版模板的 Y=58 规定地面及旧版标牌背板。所有放行的额外方块均单独列入 allowed_extras。 |
| 实体端子 | 版图提供 pads 时，检查每一个输入、输出及 RUN 都有独立的拉杆或灯坐标，核对端口绑定、手动时钟名称、朝外一格的操作空间和接线柱的导电材料。 |
| 自动时钟 | 版图提供 oscillator 时，要求 RUN 拉杆和时钟根中继器均处于关闭状态，且声明周期为正整数游戏刻。报告的 idle.run、idle.clock_root 分别记录静态读数。周期、偏斜与启停行为须由游戏内的连续切换测试确认。 |
| 形态 | 检查铁轨朝向、墙体接边与中柱、活板门半部、朝向和含水状态。堆叠墙段可自动抬高侧边，但不能少一条边。旧版红石粉根据邻居重建四向连接，不能通过删改网名绕过检查。 |
| 锁存与反馈 | 检查侧锁与实际驱动一致、主级解锁、从级锁定和保持的 Q。检查观察者脉冲是否结束、铜灯是否恢复、比较器实际方块实体的 OutputSignal 是否与铜灯一致。逐格核对朝上观察者链，并支持铜灯后仅比较器或比较器再接一级中继器的回传路径。 |
| 空闲状态 | 默认要求拉杆关闭、寄存器清零、接收器静止、检查范围内没有尚待执行的方块刻或流体刻。普通组合电路允许火把常亮、灯亮和中继器激活。可用 layout["idle_state"] 按寄存器位指定初值，并用 layout["idle_outputs"] 按输出位指定期望灯值。 |

报告中的 differences 是完整差异列表。每项给出种类、位置、期望值和实际值。counts 汇总错误类型。idle 记录输入、输出、从级状态和待处理刻。snapshot_sha256 汇总排序后的实际坐标与方块状态，同一块范围在目录和打包文件中应当一致。该摘要不包含区块头时间戳、方块实体或待处理刻，这些项目另行检查。若无法完整读盘，状态为 FAIL，reason 给出失败原因。

## 格式和边界

- 支持 Java 26.4 的 dimensions/minecraft/overworld/region 和 Java 1.21 风格的 region 目录。解析 26.4 纯字符串、混合列表包装、id/properties，以及旧版 Name/Properties 调色板。对目标工艺库中的红石元件展开省略的默认属性，非工艺方块保留存档明确写出的状态。
- 支持正负区块坐标、负 Y、非跨长整数字段、单一方块小节、外置 .mcc、gzip、zlib 和未压缩区块。少见的 LZ4Block 存档另需安装 lz4 和 xxhash，读取时逐块核对校验值。
- 区块解压上限为 32 MiB，ZIP 中单个区域文件上限为 256 MiB。缺少应有区块、坐标不符、损坏的调色板、压缩错误或 ZIP 内多个主世界都无法通过。检查只覆盖指定主世界空间，不覆盖下界、末地、实体运动、区块外部事件或未加载时序。
- 几何与状态一致并不能证明所有输入上的功能等价。应当结合[逻辑形式验证](equivalence.md)和实际游戏中的切换、等待、重载测试。

## 回归

```powershell
python -m pytest -q tests/test_anvil.py
```

用例包含不同版本及压缩方式的临时区域文件、负坐标和位宽边界、错接、额外电源、错误时延、缺失中继器、残留铜灯、反向观察者、错误比较器实体、损坏区块及多世界 ZIP。存在旧版交付包时，还会对照游戏原始读回逐个核验方块属性。
