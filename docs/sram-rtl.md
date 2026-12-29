# 单端口 SRAM 的 RTL 和读写验证

[生成器](../src/rededa/frontend/memrtl.py) 提供单地址总线的 1RW 存储器。地址改变后，DOUT 随该字的当前内容变化。WE 为高时，CLK 上升沿把 DIN 写入选中行。若地址保持不变，沿前能读到旧字，沿后稳定时能读到新字。WE 为低时，所有行保持原值。CLK 保持高电平期间改变地址和 DIN，不应写入任何行。

本页讲解的专用阵列后端要求深度为至少 2 的二次幂，字宽为正整数。任意深度、分离读写或双读口请使用[存储母版生成器](memory-pdk.md)，例如 5 字 × 3 位的 2R1W SRAM。RTL 没有复位和初始化。形式证明允许任意相同二值初态。实体工作负载从已审计的全零存档开始。Icarus 通过外部引脚先逐行写零，不修改 DUT 内部变量。

## 生成和连接

在 MineChip 目录运行以下 Python。

```python
from pathlib import Path
from rededa import memrtl
from rededa.rtl import read_design

out = Path("build/sram_8x8")
info = memrtl.write_workload(out, 8, 8, retain=True, profile="full")
source = out / "sram_8x8.sv"
source.write_text(memrtl.source(8, 8, top="sram_8x8"), encoding="utf8")
g = read_design(source, "sram_8x8")
assert list(g.inputs) + [g.clock] == info["input_order"]
assert list(g.state_bits) == info["state_order"]
drives = memrtl.patterns(8, 8)
```

| 接口 | 序列 |
|---|---|
| 输入 | WE、ADDR 从低到高、DIN 从低到高、CLK。图的 inputs 字段独立于 clock。 |
| 输出 | DOUT 从低到高。 |
| 存储状态 | 从 mem[0][0] 到 mem[0][W−1]，然后进入下一行。单比特字命名为 mem[行]。 |
| [workload.csv](../examples/memory/sram/evidence/workload.csv) | 每行是一次拨杆后稳定采样。drive、expected 和 expected_q 分别为完整拉杆串、输出和全体存储位。 |
| [readback.csv](../examples/memory/sram/evidence/readback.csv) | 按地址递增复读，WE、DIN、CLK 始终为零。 |
| [memory.json](../examples/memory/sram/evidence/memory.json) | 容量、引脚和状态名、上升沿与写入次数、初态、终态和逐字十进制结果。 |

例如 4×4 留存示例的四个字依次是 5、10、4、15。字符串从左侧开始数物理引脚。因此读地址 2 的 drive 为 `00100000`，期望 DOUT 为 `0010`。当前字的数字值是 4。

`profile="full"` 对全部地址做初读、写全一和邻行读、逆序覆盖零、交错位图、时钟高电平时改变数据和地址、WE 关闭时产生完整脉冲，然后逐位做 walking-one 和 walking-zero。最后写入地址相关签名，再倒序复读全部行，回到全零拉杆。对深度 D、字宽 W，向量总数为 22D + 8W，写入为 4D + 2W 次。

`profile="smoke"` 在最后一行同址覆盖两次，检查高电平期间的邻行保持，再写入全部签名和复读。共 4D + 9 个向量。两种模式默认保留非零状态。传入 `retain=False` 时，结尾逐行清零。

## 独立验证与证据

```powershell
python examples/memory/sram/qualify.py --out build/sram-proof
python -m pytest -q tests/test_memrtl.py
```

需要项目 Python 依赖、Yosys、Z3、Icarus Verilog 及 vvp。[校验脚本](../examples/memory/sram/qualify.py) 先检查已提交的 RTL 与生成器输出一致，分别用自研 Slang 前端和 Yosys 构造状态转移图。Z3 对所有输出位与下一状态位检查差异。随后将同一输入序列交给 Icarus 和 Yosys 金网表，并与独立字数组模型逐样本比较所有 Q 和 DOUT。四种规格合计 1,604 条样本，含 60 条复读。

| RTL | Q 位数 | 证明位数 | 序列样本 | 上升沿 | 有效写 | 复读 | 形式结果 |
|---|---:|---:|---:|---:|---:|---:|---|
| [4×4](../examples/memory/sram/sram_4x4.sv) | 16 | 20 | 120 | 28 | 24 | 4 | PROVED |
| [8×8](../examples/memory/sram/sram_8x8.sv) | 64 | 72 | 240 | 56 | 48 | 8 | PROVED |
| [16×8](../examples/memory/sram/sram_16x8.sv) | 128 | 136 | 416 | 96 | 80 | 16 | PROVED |
| [32×8](../examples/memory/sram/sram_32x8.sv) | 256 | 264 | 768 | 176 | 144 | 32 | PROVED |

4×4 另有一项故障注入，将第 0 行最低位的下一状态接到第 1 行最低位的驱动。即便当下所有输出相同，也能找到下一状态不符的反例。见[结果表](../examples/memory/sram/evidence/results.csv)和原始证据（本机 `examples/memory/sram/evidence/sram-proofs.zip`）。压缩包按规格保留前端图、Yosys 脚本和金网表、SMT 证明、Icarus 测试台、输入和日志。通用证明报告中的 physical_graph 在这组测试中指 Slang 前端图。实际方块网络还须独立提取和证明。

## 留存复读

首次写入可将 `memrtl.patterns(D,W)` 直接交给 `patterns.Oracle.drive`。该方法固定从全零存储状态启动。复读时应使用已经保存的状态。可用下列语句检查复读期望。

```python
q = memrtl.retained_bits(8, 8)
for drive, expected in memrtl.readback(8, 8):
    assert oracle.step(drive[:-1], q) == (expected, q)
```

上述复读检查在 RTL 模拟中连续执行。只有完成实际存档、重载和实体复读后，才可以判断游戏中的存储单元是否跨存档保持。
