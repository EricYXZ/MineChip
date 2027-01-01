# 本地实验环境

在 Mac 上使用 Codex 控制 Java 26.4.1，请使用[独立 MCP 入口](macos-mcp.md)。本页介绍 Java 26.4 的自动验收环境。

[src/rededa/export/runtime.py](../src/rededa/export/runtime.py) 读取本机已有的 Java 版 26.4 客户端、Fabric Loader 0.20.1、Fabric API、资源索引和 JDK 25。两个命令均不启动游戏，不下载或安装依赖，不使用启动器的账号、凭据或玩家配置，也不写入游戏版本、用户实例或现有存档。

## 首次使用

按[快速开始](../README.md#快速开始)安装后，在源码根目录执行。检测器本身只依赖 Python 标准库。项目的其余 Python 依赖列在 [requirements.txt](../requirements.txt)。

```powershell
python -m minechip doctor
python -m minechip prepare
```

- `doctor` 只读检查环境。客户端实验条件与 EDA 依赖分别报告。它检查 Python 版本与包、PowerShell 7 及以上和 C++17 编译器。默认采用自研 HDL 与 RedProof。要同时检查对照工具 Slang、Yosys 和 Z3，运行 `minechip doctor --comparison`。Windows 下优先使用本地 g++ 或 clang++，否则尝试已有的 Ubuntu WSL 中的 g++。语法测试从标准输入读取一小段 C++，不生成目标程序。Icarus 和 pytest 分开列为可选测试工具。
- `prepare` 检查客户端实验所需的文件和 PowerShell，核对通过后生成本机配置。生成类路径本身不需要 Yosys 或 C++。源码综合、独立证明和原生布局优化仍需相应工具。
- 两个命令都支持 `--json`。返回码 0 表示本次操作成功，1 表示环境缺失或不匹配。JSON 诊断包含本机绝对路径，分享日志前请移除这些字段。

## 独立源码包

游戏根目录包含 versions、libraries 和 assets，游戏实例目录包含 mods 和 saves。二者可以是同一个目录。JDK 根目录包含 bin 和 release 文件。以下示例中的变量对应用户本机位置。

```powershell
$game = Join-Path $env:APPDATA '.minecraft'
$instance = $game
python -m minechip doctor --game-root "$game" --instance "$instance" --java-home "$env:JAVA_HOME"
python -m minechip prepare --game-root "$game" --instance "$instance" --java-home "$env:JAVA_HOME"
```

若实例下有多份兼容的 Fabric API，使用 `--fabric-api` 明确选择本地 JAR。生成配置后，在同一源码目录中再次执行命令会复用已记录的位置。迁移源码目录、升级组件或换用其他实例时重新执行 prepare。配置生成器不创建用户实例的 saves 目录。自动安装存档需要选定的实例已有该目录。

| 参数 | 环境变量 | 作用 |
| --- | --- | --- |
| `--game-root` | `MINECHIP_GAME_ROOT` | 本机游戏数据根目录 |
| `--instance` | `MINECHIP_INSTANCE` | 用户选择的游戏实例，决定 mods 和存档安装位置 |
| `--java-home` | `MINECHIP_JAVA_HOME` 或 `JAVA_HOME` | 包含 java、javac、jar 的 JDK 25，Windows 还需要 javaw |
| `--fabric-api` | `MINECHIP_FABRIC_API` | 指定一份兼容的 Fabric API 聚合 JAR |
| 无 | `MINECHIP_PWSH` | PowerShell 7 的可执行文件绝对路径。首次配置的终端能找到 pwsh 时可以省略。 |
| `--rebuild` | 无 | 忽略旧类路径缓存，按本地版本元数据重新生成 |

测试客户端沿用启动 MineChip 的 Python 环境。双击启动器后，若登录环境没有 pwsh，工具会复用本机 prepare 核对过的 PowerShell 路径。迁移项目或程序路径改变时请重新执行 prepare。

环境变量也兼容旧的 `REDSTONEEDA_` 前缀。两个前缀同时设置时，`MINECHIP_` 优先。命令行显式指定的位置优先于环境变量。

## 类路径如何产生

工具优先使用工作区父目录下的 tools/build/26.4.cp、tools/build/full.cp 和 game-26.4。它从旧类路径识别可能的游戏根目录，仍会依据本地版本 JSON、当前操作系统规则和实际 JAR 重新核对依赖。只有文件列表、顺序和内嵌 API 模块内容全部一致时才复用旧缓存。缺少父目录时可自动检查系统的常用游戏数据位置，也可使用上表的显式参数。

- 检查 versions/26.4/26.4.json 与客户端 JAR 内的版本标识。按当前系统选择本地库，核对已声明的文件大小和 SHA-256 或 SHA-1 摘要。
- 检查 Fabric 继承版本、Loader 标识、启动类和 Mixin。没有继承版本 JSON 时，可以直接读取已安装的 Loader JAR 内的 fabric-installer.json，使用其 common 和 client 依赖。工具不会搜索或下载替代版本。
- 按客户端版本 JSON 中的资源索引编号，核对本地索引文件与每个资源对象的存在性、声明大小。这里不逐个重算所有资源对象的内容摘要。
- 从选中的 Fabric API 读取 fabric.mod.json，只处理其中明确声明的 META-INF/jars 下的 JAR。检查目标版本与必要的生命周期事件类。重建时只在 build/runtime/api 下解包这些依赖。客户端运行时由实验脚本复制本机的聚合 API，独立编译类路径才包含内嵌模块。

## 生成文件和交付边界

| 本地文件 | 用途 |
| --- | --- |
| build/runtime/26.4.cp | 启动客户端用的 Loader、游戏依赖和客户端 JAR |
| build/runtime/full.cp | 编译实验端 Java 源码用的完整类路径 |
| build/runtime/runtime.json | `rededa/runtime-1` 格式的本机运行配置，最后写入 |
| build/runtime/api/ | 需要重建时保存的本机 API 编译模块，以所选 API 的摘要隔离 |

`runtime.load()` 验证已准备配置、类路径摘要、文件位置、选定的 API 和编译模块。缺少配置时抛出 FileNotFoundError。出现损坏或迁移时重新运行 prepare。`runtime.saves()` 按配置返回存档目标，未生成配置时优先采用 REDSTONEEDA_INSTANCE，随后使用工作区既有实例。

**整个 build/runtime 目录只属于当前机器。** 源码包和世界 ZIP 均不要收入这些文件、版本 JSON、本机类路径、JDK、游戏资源、第三方 JAR 或实验客户端目录。接收者使用自己的已安装游戏生成配置即可。原版世界游玩无需配置本地编译实验端。

## 可复现检查

```powershell
python -m pytest -q tests/test_runtime.py
python -m minechip doctor --rebuild
```

测试使用独立临时目录中的合成 ZIP 和元数据，不依赖任何机器的真实游戏安装。doctor 成功表示本机必要文件与探测条件就绪。实际的 Java 编译、实机切换、世界重新加载和逻辑签核由后续实验完成。
