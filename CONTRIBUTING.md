# 开发与测试

开发时从仓库根目录运行命令。运行包与测试、基准、示例分开存放。新模块请明确输入、可复核的输出以及失败时保留的诊断。

## 算法开发方向

遵循[全流程算法自研与红石专用优化路线](docs/redstone-algorithms.md)。新增 EDA 算法由项目自主实现，说明它处理的红石器件行为、约束或优化目标。外部 EDA 工具用于独立对照；迁移期间仍在正式流程中的依赖要标明调用位置和替换条件。禁止在自研算法失败或超时时静默切换到外部工具。

提交算法改动时，用相同 RTL、工艺、激励和搜索预算比较新旧结果。记录实际执行的算法、失败样例、证明范围及游戏实测范围。涉及板钟的改动应分别报告板钟周期和手动采样等待时间，涉及活动负载的改动应区分预测值与实测值。

改变交付流程时，保持 [Litematica、原版 NBT、可选世界](docs/implementation.md) 的输出顺序。新增宏需说明停钟初态、体素与实体编码、引脚坐标和可验证的启动程序。可烧录设计要分别验证开放数据端口、所有掩模触点的时序、每个物理机器字和烧录前后 CPU 与布线的一致性。测试期间禁止让夹具代替程序存储、取指或灯屏写入。

### 桌面端和 CPU 示例

正式交互入口是 [Windows 桌面端](desktop/README.md)。打开工程、预览、编译、另存投影和烧录均使用本地文件与进程。不要让这些操作启动 HTTP 服务、浏览器或系统下载器。桌面发行包需要从空工作区做一次原生编译、重新导入投影与 NBT，并读取随包主板的机器码。

修改 [16×16 主板](examples/snake/README.md)时，重新生成桌面端所用的布尔网表，再执行 `python -m examples.snake.machine --check`。同时核对独立队列模型、256 位灯总线、完整胜局、换程序和不写屏的反例。验证阶段只允许从物理端点采样，输入夹具仅能操作公开引脚。任何改变时钟、布局、ROM 驱动或固件的实验都应标明板卡版本和样本范围。

## 目录与职责

| 位置 | 责任 |
| --- | --- |
| [src/minechip](src/minechip) | 公开 Python API、命令行、工作区解析、工艺库生成和签核复核 |
| [src/minechip/pdk](src/minechip/pdk) | Weave 工艺、早期工艺和存储母版规格 |
| [desktop/MineChip.Desktop](desktop/MineChip.Desktop) | 原生 WPF 窗口、三维版图、RTL 编辑、总线波形与固件操作 |
| [src/minechip/web](src/minechip/web) | 早期实验、离线报告和兼容查看器资源 |
| [src/minechip/lab](src/minechip/lab) | Java 探针、PowerShell 隔离启动器、空白测试地形规则 |
| [src/rededa](src/rededa) | 兼容既有导入路径的编译后端，负责 RTL、映射、版图、器件、物理提取和形式验证 |
| [src/rededa/native](src/rededa/native) | C++17 通道布线与压缩求解器，首次使用时编译到工作区 |
| [examples](examples) | RTL、仿真对照模型、固件和复现脚本 |
| [tests](tests) · [benchmarks](benchmarks) | 单元回归、错误注入、独立验证和冻结对照实验 |
| [tools](tools) · [docs](docs) | 维护及打包工具、工艺和使用手册 |

新增对外命令注册在 [cli.py](src/minechip/cli.py)。资源路径统一通过 [paths.py](src/minechip/paths.py) 解析。运行时不要向安装包目录写入文件。源码检出默认使用工程根目录，安装 wheel 后以工作目录为准。可用 `MINECHIP_WORKSPACE` 显式指定资源生成和设计台工作区。CLI 接受的相对 RTL、`--out` 和其他显式输入仍相对调用目录解析。

## 建立环境

```powershell
uv sync --locked --extra browser
uv run minechip pdk
uv run minechip pdk --check
uv run ruff check
uv run python -m pytest -q -rs
```

`uv.lock` 锁定依赖。改动依赖时同时更新 [pyproject.toml](pyproject.toml) 与锁文件。普通使用无需浏览器测试依赖。若不用 uv，可通过 `python -m pip install -r requirements.txt` 在独立虚拟环境中安装。C++17、Yosys、Icarus Verilog、PowerShell 和游戏环境需要单独准备，详见[本地环境](docs/runtime.md)。

### 原生路径回归

默认新建工程和库必须能使用仅安装运行依赖的环境。以 `uv sync --locked --no-dev` 建立独立环境时，把 `UV_PROJECT_ENVIRONMENT` 设到新的目录，避免移除开发环境里的测试工具。命令行、设计台和公共构建 API 统一采用 MineChip HDL 与 RedProof。需要固定重现旧版 Slang、Yosys、ABC、Z3 对照时，应在独立开发环境显式选定入口。

编译显示板时，同时保留无活动优化的布线基线与从相同检查点继续的优化工程。用 [measure.py](examples/falling/measure.py) 核对电路、激励、状态序列与计数器版本，再比较同一段负载。未达到完整实机覆盖的设计应保留离线标识。[演示工程](docs/ember-well.md)说明如何核对游戏采样、视频灯位和暂停恢复。

### 验证层次

1. 先运行相关单元测试，检查逻辑、版图和证据。标准单元与母版可通过 `minechip pdk` 从零生成。生成默认库后，重复运行该命令会核验已有视图。
2. 运行 `uv run python -m pytest -q -rs`。依赖个人存档、历史实测快照、外部工具的用例会说明跳过原因。请在变更说明中区分已运行与跳过的范围。
3. 检查新设计时先运行 `minechip <rtl> --offline --out <dir>`，再运行 `minechip signoff <dir>`。需要实机结论时用 `minechip release <dir> --no-install`，随后执行 `minechip verify <dir> --rtl`。勿对唯一的存档副本进行修改实验。
4. 已有完整的两套本机工程库时，可选做以下历史界面对照。浏览器检查使用本机 Chrome，`--extra browser` 安装 Playwright 接口。

```powershell
uv run --extra browser python -m benchmarks.studio.check --all-templates
uv run python -m benchmarks.studio.verify_library --templates
```

### 维护实验结果

- 改动映射、单元、布线或时钟实现时，同时报告面积、体积、延迟、器件统计、证明与实机覆盖。使用相同 RTL、选项和搜索预算。
- [留出实验](docs/holdout.md)的输入和规则带有冻结摘要。目录迁移仅调整了比较脚本的两个寻址表达式，回归测试会核对变更范围。算法变更应建立新的实验记录，保留原始清单与结果。
- 不要对已签名的 HDL、证据或第三方源码批量执行换行转换。修改 Java 探针或地形规则后，至少跑一次真实游戏内的创建、重载和引脚验证。

## 打包与推送前检查

```powershell
uv build --wheel --out-dir build/packages
uv run python -m tools.check_docs
uv run python -m tools.check_repository
```

`tools.check_docs` 检查当前手册中的默认工具链说明与游戏版本能力表。`tools.check_repository` 读取 Git 暂存区中的数据，检查内部相对链接、工程边界、常见凭据格式、文件类型及允许的离线测试归档。该检查不会解压或执行归档内容。新增测试归档需要同时维护 `.gitignore`、`tools/distribute.py` 中的测试输入清单，并解释其必要性。

存档、游戏运行时、Java 实测采集包、`build/` 与 `dist/` 均为本机数据。打包命令只生成本地文件，详见[构建产物](docs/artifacts.md)。提交前请人工核对 `git diff --cached --stat` 和新增文件。
