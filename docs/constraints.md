# 物理预算与重新签核

编译入口使用同一组硬上限检查普通逻辑、专用 ROM、专用 SRAM、推断存储宏和显式宏。候选搜索先剔除超限方案。独立签核和发布还会重新读取方块、测量几何、提取时序，再次比较原始上限。指定上限必须为非负整数，恰好等于上限可以通过。

| 命令行 | Python 的 physical 字段 | 物理测量 |
| --- | --- | --- |
| `--max-area` | `max_area` | 电路闭包围盒 X × Z，单位为平方格 |
| `--max-volume` | `max_volume` | 电路闭包围盒 X × Y × Z，单位为立方格 |
| `--max-delay` | `max_delay` | 全片静态传播延迟，单位为 RT |
| `--max-blocks` | `max_blocks` | 实际电路的非空气方块数，包含引脚和灯屏，排除展示台 |
| `--max-period-gt` | `max_period_gt` | 从环振方块提取的板钟周期，单位为 GT，需要板载振荡器 |

```powershell
uv run minechip examples/clocked/bcd_counter.sv --clock-source ring --effort fast --max-blocks 3000 --max-period-gt 500 --offline --out build/bcd_limited
uv run minechip signoff build/bcd_limited
```

1 RT 等于 2 GT。手动激励的采样等待写在 `report.json` 的 `period_gt`，独立于板钟周期。核对板钟要看 `closure.json` 中的 `timing.oscillator_gt`。外部时钟和纯组合设计没有这个测量值，无法满足板钟上限。方块数可用于限制规模，评估实际运行负担还需看[实机更新统计](activity.md)。

## 约束记录

- `constraints.json` 在后端分派前记录顶层名、五项预算和用户指定的工艺，未设置的预算为 `null`。候选全部失败时仍能查到原始请求。
- `recipe.json` 保留物理上限和约束内容摘要。数组后端的专用调整记录在 `process.json`，例如掩模 ROM 使用两格层距。ROM 和 SRAM 继承指定的采样保护间隔 `clock_guard_gt` 及高度范围。固定阵列不接受自定义布线调色板或门扇入。无法由提取器支持的器件参数会报错。
- `report.json` 的 `constraints.rules` 按已设置的上限报告 `limit`、`actual`、`slack` 和 `unit`。余量为上限减实际值。专用阵列即使已经输出电路，只要超限也不能再通过独立签核。重新编译请使用新目录。
- `signoff.json` 对约束文件和配方进行绑定。签核通过后可在 `closure.json` 的 `constraints` 查看复核结果。旧归档沿用旧的证据结构，复核配方中已有的上限，不补写当时未记录的约束。

使用 `--lamp-panel 4x6` 或 `--lamp-panel 8x16` 时编译器走普通逻辑路径。签核在引脚电气检查之后核对 24 或 128 盏输出灯的方位与端口顺序。正对朝北的面板，从左上角开始，每列沿 X 负方向移动两格，每行沿 Y 负方向移动两格，Z 保持不变。面板整体可以平移，操作开关也应朝北。通过后的 `closure.json` 在 `lamp_panel.rows` 中按尺寸列出六行或十六行输出名。

实现见[预算判定](../src/rededa/synth/constraints.py)、[物理签核](../src/rededa/verify/closure.py)和[回归测试](../tests/test_constraints.py)。
