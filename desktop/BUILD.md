# 从源码构建 MineChip 红石 EDA 桌面版

在仓库根目录用 Windows x64 PowerShell 运行以下命令。发行包包含原生 WPF 工作台、.NET 8、嵌入式 CPython 与两个 Windows x64 布线器。完整解压后运行 `MineChip.exe`，普通启动应显示空工程和灰石浮雕工作台。离线综合、布线、稳定态仿真和投影、NBT 导出无需另装 WSL、编译器或 Python。实机验收另需本地 Minecraft Java 环境。

构建机准备 `uv` 和 .NET 8 SDK。仅重新编译随包布线器时需要能运行 `python3`、`dpkg-deb` 的 x86-64 Ubuntu WSL 及其 `/usr/share/common-licenses`。脚本默认选择 `Ubuntu` 发行版，名称不同时传入 `--distro`。建议单独安排大板布线和工具链构建，避免内存争用。

```powershell
uv sync --locked
$py = '.\.venv\Scripts\python.exe'
```

以下命令沿用 `$py`。请为每次构建选择空闲的新输出路径，保留已有可用版本作为复核基准。只开发桌面窗口时可直接运行仓库根目录的 `MineChip.cmd`，在 `uv sync` 后，它会比较桌面程序集与便携包清单的修改时间。`minechip desktop --print-path` 可检查程序路径。要指定本次构建，请直接运行对应输出目录中的 `MineChip.exe`。

标题与按钮使用仓库内的 Fusion Pixel 字体子集。更改大量中文界面标签后，可用安装了 fontTools 与 Brotli 的 Python 执行 `python tools/pixel_font.py` 重新生成桌面字体。普通构建直接嵌入已有子集。许可随包存放在 `licenses/Fusion-Pixel-Font.txt`。

## 1. 构建两个原生布线器

[构建脚本](../tools/build_desktop_routers.py) 中的 `PINS` 锁定七个 Ubuntu Universe 软件包的相对路径、字节数和 SHA-256。缓存内文件名为 `<包名>.deb`。已有可用缓存时直接离线构建，只需读取它。

```powershell
& $py -B tools/build_desktop_routers.py --offline --cache build/desktop/router-cache --out build/desktop/routers
& $py -B tools/build_desktop_routers.py --verify --out build/desktop/routers
```

首次没有缓存时，将第一条命令的 `--offline` 换成 `--fetch`。只有显式传入 `--fetch` 才会从 `archive.ubuntu.com` 下载缺少的包。下载内容或既有缓存与锁定值不符会中止。在已保存旧版 `build/desktop/cross` 的构建机上，可以把它同时用作缓存和复核基准，输出放在新目录。

```powershell
& $py -B tools/build_desktop_routers.py --offline --cache build/desktop/cross --compare build/desktop/cross --out build/desktop/routers-rebuilt
& $py -B tools/build_desktop_routers.py --verify --out build/desktop/routers-rebuilt --compare build/desktop/cross
```

构建过程先复制并复核缓存，再通过 `dpkg-deb -x` 解包到临时目录。它以低优先级依次编译 [channel.cpp](../src/rededa/native/channel.cpp) 和 [compact.cpp](../src/rededa/native/compact.cpp)，无需 `sudo` 或安装系统包。工具链使用 GCC 13.2.0 的 POSIX 版本、MinGW-w64 13 和配套 binutils。

```text
x86_64-w64-mingw32-g++-posix -std=c++17 -O2 -s -static -Wl,--no-insert-timestamp
```

- `channel.exe` 和 `compact.exe` 为 x64 PE，链接时间戳为零。构建时用 `objdump -p` 检查导入表，只允许 `KERNEL32.dll` 和 `msvcrt.dll`。
- `routers.json` 使用 `minechip/native-win-x64-1`，记录每个 C++ 源文件和对应可执行文件的 SHA-256。`--verify` 在 Windows 上就能核对当前源码、二进制、PE 头和许可，不启动 WSL。`--compare` 额外与已验证的参考目录逐项比对。源码变化时应重新构建并审查差异。
- `licenses/` 包含 `gcc-mingw-w64-base-copyright.txt`、`mingw-w64-x86-64-dev-copyright.txt`、`GPL-3.txt` 和 `LGPL-3.txt`。前两份保留 GCC Runtime Library Exception 3.1 和 MinGW-w64 组件声明。四份文件的 SHA-256 必须匹配[打包脚本](../tools/package_desktop.py)中的 `CROSS_NOTICES`。升级工具链时一并核对许可证全文和哈希，不要跳过检查。

## 2. 发布 WPF 和 Python 运行时

```powershell
dotnet publish desktop/MineChip.Desktop/MineChip.Desktop.csproj -c Release -r win-x64 --self-contained true -p:UseSharedCompilation=false --disable-build-servers -m:1 --output build/desktop/host
& $py -B tools/desktop_runtime.py --out build/desktop/python
& $py -B tools/desktop_runtime.py --verify --out build/desktop/python
```

复现指定 .NET 8 补丁版本时，为 `dotnet publish` 加上对应的 `-p:RuntimeFrameworkVersion=8.0.15` 等参数，并确保 NuGet 缓存有同版本的 .NETCore 和 WindowsDesktop 运行时包及许可。打包器默认使用 `NUGET_PACKAGES` 或用户的 NuGet 缓存，也可传 `--nuget` 指定路径。

[Python 构建脚本](../tools/desktop_runtime.py) 首次会下载并校验 CPython 3.14.11 的嵌入式发行包、[uv.lock](../uv.lock) 锁定的运行依赖和许可。缓存齐全后可加 `--offline --cache build/desktop/cache`。保持 `runtime/python`、`runtime/Code` 和 `runtime/routers` 的相对位置，嵌入式 Python 按 `._pth` 文件寻找代码。

## 3. 打包工作台和可选参考板

普通桌面开发包使用 `--no-board`。它保留 RTL 模板、编译和导出功能，无需预先生成 CPU 主板或世界，也可完成第 4 节的离线自检。

```powershell
& $py -B tools/package_desktop.py --app build/desktop/host --python build/desktop/python --routers build/desktop/routers --no-board --out dist/MineChip-dev
& $py -B tools/package_desktop.py --verify --out dist/MineChip-dev
```

若发行包需要附带「模板库」末尾的系统级演示板，可用 `--board` 指定与本版 [vex_snake](../examples/snake/build.py) 源码和固件匹配的完整工程。先用 `& $py -B -m examples.snake.machine --check` 复核参考工程的证据。已有 `CLOSED` 且实机验收为 `PASS` 的干净工程时，直接核对该工程。从头构建时，先按[本机环境说明](../docs/runtime.md)准备隔离测试实例，再单独执行下列步骤。大板可能需要按布线结果调整 `--grid`、`--seed` 和迭代数。`--no-install` 生成世界 ZIP 并保留已有存档。

```powershell
& $py -B -m examples.snake.build --out build/snake/board
& $py -B -m minechip release build/snake/board --no-install
& $py -B -m minechip verify build/snake/board --rtl
```

参考板通过上述检查后，再打带有该板的包。`LAYOUT_PROVED` 仅表示通过离线版图证明。使用前面离线对比构建的产物时，将 `--routers` 指向 `build/desktop/routers-rebuilt`。

```powershell
& $py -B tools/package_desktop.py --app build/desktop/host --python build/desktop/python --routers build/desktop/routers --board build/snake/board --out dist/MineChip
& $py -B tools/package_desktop.py --verify --out dist/MineChip
```

检查 `dist/MineChip/MineChip.package.json` 和 `dist/MineChip-win-x64.zip`。参考板位于 `samples/snake`，包含签核文件、整机投影、完整 NBT、分片包和世界归档。该板由用户在模板库中按需打开。两种包的启动页均为空工程。验证时应同时保留解压目录和相邻 ZIP。

## 4. 回归与离线自检

下面使用第 3 节生成的开发包。若要检查带参考板的包，将 `$app` 改为 `'.\dist\MineChip'`。两种包均只编译一个由两份 RTL 组成的 `counter_panel` 工程。

```powershell
$env:MINECHIP_DESKTOP_RUNTIME_TEST = (Resolve-Path -LiteralPath build/desktop/python).Path
& $py -B -m pytest tests/test_desktop_routers.py tests/test_package_desktop.py tests/test_desktop_runtime.py -q
$app = '.\dist\MineChip-dev'
& "$app\runtime\python\python.exe" -B -X utf8 -u -P -m minechip --version
& "$app\MineChip.exe" --self-test --workspace build/desktop/test-work --capture build/desktop/test-report | Out-Null
Get-Content -LiteralPath build/desktop/test-report/check.json -Encoding utf8
```

`--self-test` 使用独立工作区和软件渲染，`--capture` 指定截图和报告目录。传入 `--library` 可额外截取模板库。自检通过生产窗口和本地引擎执行以下流程。

1. 检查普通启动为空工程，未导入源文件时禁用顶层选择和编译，并检查小窗口能否添加源码。
2. 导入 `bcd_counter.sv` 与 `counter_panel.v`，切换顶层候选，选定 `counter_panel`、板载红石环振和快速搜索。保存并重开 `counter_panel.minechip`，检查两个文件的顺序、当前编辑文件、顶层和板钟设置。编译后核对输入文件保持不变，状态为 `LAYOUT_PROVED`。
3. 读取版图提取的物理网表，推进五拍检查计数，再将 `reset` 拉高并推进一拍，确认输出归零。将试验台的三次采样切换到波形页核对，查看引脚、材料、签核与导出页，检查材料数量之和与方块总数一致，写出 `materials.csv`。
4. 保存并复核 `.litematic` 和 `.nbt`，重新打开投影并比对方块数，最后新建空工程，检查上一工程已解除选择。

加上 `--extended` 还会切换导出版本后再编译同一工程，截取大、小窗口的构建对比视图，另建带嵌套路径头文件、ROM 初值与 CSV 的便携工程，修改原始依赖后验证内嵌副本可单独编译，并检查非法路径与受保护的历史记录。

便携包的 `check.json` 应显示 `status=PASS`、`Packaged=true`、`runtime=true`，并记录工程顶层、源码清单、方块数、尺寸、板钟周期（GT）、区块数、材料种类和输出文件。源码版运行时 `Packaged=false`。若启动或编译失败，查看同目录的 `failure.txt`。这项自检不启动 Java 客户端，实机更新顺序、存盘与重载另按[验收说明](../docs/verification-lab.md)检查。
