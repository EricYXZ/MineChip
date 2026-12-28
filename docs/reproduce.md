# 从源码生成投影、NBT 与可选世界

以下命令在 MineChip 根目录用 PowerShell 7 运行。从 Git 克隆后先生成本地工艺视图。完整本地工程包含 `build/v2`、`build/memory-pdk`、`build/pdk/cells` 和离线页。仓库提供工具、例程、工艺定义和小型回归输入。核对 45 个既有世界、查看整片记录或使用已布好的 SERV 坐标时请用完整工程。

## 检查本机依赖

Windows 用户可以直接解压[桌面包](../desktop/README.md)运行。源码版先安装 .NET 8 SDK，再用 `MineChip.cmd` 构建窗口。新环境先准备 Python 3.11+、C++17 编译器和 PowerShell 7。构建并验收存档还需要本机的 Java Edition 26.4、Fabric Loader 0.20.1、相应的 Fabric API 和 JDK 25。原生编译不依赖外部 EDA 工具。独立对照可使用 Icarus Verilog 或 Yosys。工具不会下载或分发游戏程序。

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
.venv\Scripts\Activate.ps1
python -m minechip pdk
python -m minechip doctor
python -m minechip prepare
python -m minechip desktop
```

如果当前会话没有激活虚拟环境，直接用 `.venv\Scripts\python.exe` 代替 `python`。启动器会优先使用项目内的虚拟环境。`doctor` 区分游戏和编译环境，`prepare` 写入本机类路径与实例位置。非默认位置见[环境参数](runtime.md)。离线编译可以略过游戏部分。

## 复现方形灯阵的 RISC-V 主板

[示例指南](../examples/snake/README.md)列出了硬件、原版装载和换固件的完整顺序。已有签核工程时，用 `--proof` 指向其 `phase` 目录可重放相位证明，用 `--checkpoint` 指向 `route.json` 可复用已验证的轨道坐标。修改硬件后请从原始 RTL 重新证明。仅改变程序时直接使用 `minechip flash`。

## 一条命令

```powershell
python -m minechip examples/clocked/shift_lights.sv
```

默认使用首文件名作为顶层名，目录为 `build/v2/shift_lights`。已有同名工程时自动分配新目录。离线证明通过后，`exports/` 中依次生成 [Litematica 投影和原版结构 NBT](implementation.md)。`--offline` 可省略。加 `--world` 另做实机验收并生成存档 ZIP，加 `--install` 还会安装到新目录。

| 需要的功能 | 命令示例 |
| --- | --- |
| 自动生成 SRAM 自检板 | `python -m minechip examples/macros/rtl/march_bist.sv` |
| 自动推断 3 块宏并运行 2 圈程序 | `python -m minechip examples/processor/behavioral_cpu.sv --cycles 188 --auto-edges 186 --world` |
| 直接绑定随附母版 | `python -m minechip examples/macros/rtl/digit_history.sv` |
| 多层宏阵列 | `python -m minechip examples/macros/rtl/bank_array.sv --banks-per-tier 2 --offline` |
| 新规格的两读一写 SRAM | `python -m minechip macro sram_2r1w --name rf13 --depth 13 --width 7 --out build/rf13` |

生成的母版可供芯片实例化，母版本身没有玩家接线面板。见[宏生成与接入](memory-pdk.md)。工作台只接收可信单文件 RTL。命令行可指定多个输入文件、`--top`、`-P NAME=整数`、`-D 名称` 和 `-I 目录`。完整语法见 `python -m minechip --help` 和[支持范围](rtl.md)。

## 把验证分成两步

在新的输出目录中试编译。检查尺寸、控制与数据布线、时钟、宏与签核记录后，再从同一目录生成世界。如需要自动衔接两步，给上一节的 RTL 命令加 `--world`。

```powershell
python -m minechip examples/clocked/bcd_counter.sv --clock-source ring --objective speed --offline --out build/my_bcd
python -m minechip release build/my_bcd --runs 2
python -m minechip verify build/my_bcd --rtl --installed
```

`release` 只应用于自己生成且信任的工程。它会重查构建边界，执行存档放置与加载测试。不可用下载到的陌生指令文件直接施工。`--out` 指向已存在的完整结果时工具会拒绝覆盖。修改 RTL 后应选择新的输出目录。

```python
from minechip import Options, build

out = build(
    "examples/clocked/bcd_counter.sv",
    physical=Options(objective="speed", clock_source="ring"),
    return_path="critical", wall_budget=4,
    offline=True,
)
print(out["directory"], out["closure"]["status"])
```

## 选搜索方式

| 参数 | 作用 |
| --- | --- |
| `--mapper auto` / `select` / `refine` / `portfolio` | 默认使用原生映射、结构筛选或额外多输出优化。联合 ABC 搜索仅供显式对照。原生参考由 ReferenceRTL Native 生成 |
| `--objective compact` / `speed` / `quiet` / `balanced` | 调整面积体积、延迟、活动器件或均衡权重。实际开销要看实验计数 |
| `--effort fast` / `normal` / `high` | 改变候选预算。速度优先或高搜索力度会对适用的网格尝试不同回送方案 |
| `--return-path column` / `wall` / `critical` / `auto` | 保留侦测器列、转换所有合法墙柱、按时序挑选、自动选择。critical 仅限折叠寄存器网格 |
| `--wall-budget 12` | 与 `--return-path critical` 合用，最多转换 12 条。零也合法 |
| `--cts buried` / `tree` / `trunk` | 下沉时钟树、平衡树或主干。可用性受布局拓扑和板钟约束 |
| `--clock-source ring` / `external` / `auto` | 板载振荡器、外部手动时钟或自动。专用字阵列和纯组合电路有各自的适用范围 |
| `--cycle settled` / `capture` | 等全片静稳，或按各下一拍的捕获端及读出预算。后者适用于静态控制、自运行的支持网格 |
| `--max-area` / `--max-volume` / `--max-delay` | 对真实几何和提取延迟施加上限。单位分别为格²、格³和红石刻 |

`route.json` 记录已选映射与排程、网格、寄存器位置和逐层布线坐标。新文件还记录相关的映射目标、垂直回传策略及已设置的预算。旧文件仍能读取。重放会重新展开 RTL 并验证指纹。板钟、控制面板、工作负载和时序口径从 `recipe.json` 中查取，复现时还要明确传入。显式 `--return-path` 可以覆盖所保存的策略。不要将单独的坐标文件当成完整工艺或验证报告。

## 重放三种 SERV 布局

完整工程中已有三版结果。以下例子在同一份压紧的网格上重新生成混合版，所有文件按原编译单元顺序送入，不修改已交付工程。

```powershell
$recipe = Get-Content build/v2/serv_compact/recipe.json -Raw | ConvertFrom-Json
$rtl = $recipe.files | Where-Object { $_ -like '*.v' } | ForEach-Object { Join-Path 'examples/serv/rtl' $_ }
$top = 'serv_hybrid'
$policy = 'critical'
$depth = 6
python -m minechip $rtl examples/board/serv_board.sv "examples/board/$top.sv" --top $top --floorplan build/v2/serv_compact/route.json --clock-source ring --power-on --cts buried --cycle capture --console --console-depth $depth --trace examples/board/serv_counter --cycles 74 --auto-edges 1239 --return-path $policy --offline --out "build/replay-$top"
python -m minechip release "build/replay-$top" --runs 2 --no-install
```

| 顶层 `$top` | `$policy` | `$depth` | 实测周期 |
| --- | --- | ---: | ---: |
| serv_compact | column | 10 | 756 GT |
| serv_hybrid | critical | 6 | 584 GT |
| serv_wall | wall | 6 | 584 GT |

修改三个变量后重新执行两条 `python` 命令。旧存档的展台署名和证据摘要会随软件版本变化，比较时以新提取的方块、轨迹及签核为准。[同程序实测与复核](wallgrid.md)

## 复验已有成果

下列命令读取既有结果，不启动 Minecraft。`src/minechip/verify.py` 通过存档重新提取物理实现。`--rtl` 按原始编译单元建立新证明。额外使用 `--installed` 时会逐文件比较本机存档，玩家进游戏产生自动保存后，安装副本可能与初始归档不同。

```powershell
python -m minechip verify build/v2 --rtl
python -m minechip cells --check
python -m minechip masterbook --check --reprove
python -m examples.processor.behavioral_check --project build/v2/behavioral_cpu --require-generated --cycles 188 --auto-edges 186 --measured --simulate --proof
python -m examples.macros.bist_check --project build/v2/march_bist --measured --simulate --proof
python -m examples.macros.digit_check
python -m benchmarks.compaction.serv --reprove
python -m benchmarks.catalog_report
python -m pytest -q
```

用 `python -m minechip photo build/v2/serv_hybrid --sample 210 --full --out build/new-photos` 可在游戏副本上重放到第 210 个手动样本再截图。该命令会启用本地实验客户端，照片不会改写世界 ZIP。前端只读回归另需 Playwright 和本机 Chrome，可用 `python -m benchmarks.studio.check --snapshots build/screens`。详见[游戏实验](verification-lab.md)。

## 离线工程库与打包

如果同时保留原工程和 32 个默认模板的实测库，使用下面的命令。它会重做模板签核复核，读取已有的原工程验证记录，刷新两库的离线入口和对照数据，再生成发布包。只看结果可直接打开 模板实测库（本机 `templates.html`）。[模板重建与拍摄](studio-legacy.md)

```powershell
python -m benchmarks.studio.delivery --extend-kit
```

只发布原有工程库时使用以下命令。它们会把主入口和完整包刷新为单库版本。

```powershell
python -m minechip catalog
python -m tools.distribute --validate-only
python -m tools.distribute --reuse-validation
```

`catalog` 从 `build/v2` 的已闭合工程刷新 `index.html`。设计台工作目录 `build/studio` 和私有草稿不会进入离线发布。验证默认要求有序源码与归档的参考、真实存档、形式解和记录相符。打包器对缓存和当前证据再次比对，为完整工程、仅世界、源码包分别生成 SHA-256 清单。只打源码可运行 `python -m tools.distribute --only source`。同一次发布中应避免重复的顶层名。

[桌面端操作](studio.md) · [本机接口](studio-api.md) · [时钟与工艺原理](physical.md) · 完整清单（本机 `docs/catalog.md`）
