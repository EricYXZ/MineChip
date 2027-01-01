# 在 macOS 上用 Codex 控制 Minecraft

MineChip 使用本机已安装的 Minecraft Java 26.4.1 和 JDK 25。Codex 通过 stdio 调用 Python MCP 服务，服务通过当前用户专用的 Unix 套接字连接 Fabric 客户端。游戏内的读写由单人世界的服务端线程执行。支持 Apple Silicon，未在 Intel Mac 上实测。

## 初次安装

先在官方启动器中运行一次 Java 版 26.4.1，然后退出游戏。安装 Python 3.11 以上版本和 Codex CLI，在项目根目录执行以下命令。如已有 Python 虚拟环境，可直接用其解释器。

```sh
python3 -m venv "$HOME/.local/share/minechip/venv"
PY="$HOME/.local/share/minechip/venv/bin/python"
"$PY" -m pip install -e '.[mcp]'
"$PY" -m minechip minecraft setup --codex
codex mcp get minecraft
```

`setup` 从 Fabric 官方 Maven 下载锁定的 Loader 0.20.1 及配套库，逐个核对 [SHA-256](../src/minechip/minecraft/fabric.json)，用本机 JDK 编译桥接模组。后续启动从本地读依赖，无需 PowerShell、Fabric API 或系统 Java。游戏目录可用 `MINECHIP_GAME_ROOT` 指定，JDK 可用 `MINECHIP_JAVA_HOME` 指定。自定义路径需要在 MCP 进程的环境里也可见。

`--codex` 会在当前用户的 Codex 中注册名为 `minecraft` 的服务，使用本次安装的解释器绝对路径。新开 Codex 会话加载配置。如需移除服务，运行 `codex mcp remove minecraft`，存档会保留。移动源码或虚拟环境后，重新安装并注册。

## 第一次控制

在 Codex 中输入以下请求。

> 用 minecraft_start 打开 MineChip，读取玩家位置。在附近找两格相邻的空气，先放红石灯，再放红石块，最后用 minecraft_get_block 检查灯有没有亮。

也可以在终端运行 `"$PY" -m minechip minecraft start` 和 `"$PY" -m minechip minecraft status`。首次启动会创建一个超平坦创造世界，后续启动复用它。使用本地实验玩家 RedstoneLab。默认不读启动器账号，不改变启动器配置或原版存档。

| MCP 工具 | 用途 |
| --- | --- |
| `minecraft_start` | 启动独立客户端并等待进世界。若已连接，返回当前世界状态 |
| `minecraft_status` | 读取世界、维度、坐标、视角、模式、暂停状态和命令权限 |
| `minecraft_get_block` | 读取指定位置的方块状态和邻接红石信号，坐标顺序为 X、Y、Z |
| `minecraft_set_lever` | 指定拉杆坐标和 `powered` 布尔值。重复设置同一电平不会产生额外翻转 |
| `minecraft_command` | 执行单条玩家命令，支持 setblock、fill、tp、teleport、time、weather、gamemode、give 和 effect。禁止 NBT。命令失败或没有造成变化时可能返回错误 |
| `minecraft_place_layout` | 将 `build/<project>/layout.json` 中的组合电路按最小角平移到指定坐标，返回输入输出的实际位置 |

## 用全加器检查红石

```sh
"$PY" -m minechip examples/full_adder.sv --effort fast --target-version 26.4.1 --out build/adder
```

在新世界中让 Codex 调用 `minecraft_place_layout`，传入 `project="adder", x=2, y=58, z=3`。按返回的坐标设置 `a=1, b=1, cin=0`，等两秒后读取 `sum` 和 `cout`。前一盏灯应熄灭，后一盏应点亮。把 `cin` 改为 1，等两秒后两灯都应点亮。已有电路时可直接使用此前返回的引脚坐标，或选一处新的空地。

版图放置上限为 4096 格，所有目标必须在已加载区块内且为空气。放置前会检查整批位置和方块状态，实际写入会触发原版方块更新，中途异常不自动回滚。涉及时钟、初始状态或存储的设计请使用原有分阶段验收流程。MCP 操作不签发 `CLOSED` 证书。

## 存档与故障排查

- 独立实例位于 `~/Library/Application Support/MineChip/game`，世界位于其下的 `saves/MineChip`。查看 `startup.log` 可排查启动失败。正常退出游戏即可断开。
- 官方启动器直接打开的原版进程没有桥接模组。若已有单独的 Fabric 26.4.1 实例，可在退出游戏后将 `setup` 打印的模组复制到该实例的 `mods` 目录。只运行一个带桥接模组的客户端，进入目标世界后先检查 `minecraft_status`。
- 只支持未对局域网开放的单人世界，写操作还需要启用命令并退出暂停菜单。控制通道位于 `~/.minechip/bridge.sock`，同一系统用户的其他本地进程也可访问。仅对可信实例启用，`fill` 和 `setblock` 会覆盖方块。
- `minechip doctor`、`prepare` 和 `release` 检查的是原有的 [Java 26.4 实机验收环境](runtime.md)。Mac 上的 MCP 入口独立运行。
