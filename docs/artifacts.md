# 本机构建物与复核

[快速开始](../README.md#快速开始) · [实机环境](runtime.md) · [签核说明](verify.md)

新检出的源码库没有游戏世界、个人环境配置或历史实测包。下面的路径均相对于本机 MineChip 工作区。

| 路径 | 如何产生 | 可以检查什么 |
| --- | --- | --- |
| `build/memory-pdk/` | `minechip pdk --only memory` | 母版目录、尺寸、端口位置、抽象视图、模型与证明 |
| `build/pdk/cells/` | `minechip pdk --only cells` | 标准单元、测量夹具、逻辑表和端口时序 |
| `build/bin/` | 首次使用原生布线器 | 根据源码、选项和目标平台缓存的程序 |
| `build/runtime/` | `minechip prepare` | 本机 JDK、游戏实例及校验后的类路径 |
| `build/studio/` | 在设计台编译 | 每次操作独立的源码、进度、结果和日志 |
| `build/v2/` | 命令行未指定 `--out` 时的默认产物 | 按设计归档的网表、版图、证明和实测状态 |
| `build/lab/` | `minechip release` 或一步生成 | 每轮独立的临时游戏实例、日志与读回数据 |
| `build/template-validation/` | 批量实测模板 | 模板工程的签核证据和对比数据 |
| `dist/` | 本地打包工具 | 源码包、完整工程和世界归档，均不纳入 Git |

## 从版图查到实机

以 [BCD 计数器](../examples/clocked/bcd_counter.sv)为例。指定的输出目录须未使用，游戏验收前先完成 `minechip prepare`。

```powershell
uv run minechip examples/clocked/bcd_counter.sv --effort fast --clock-source ring --return-path critical --wall-budget 2 --out build/bcd-test --no-install
uv run minechip verify build/bcd-test --rtl
```

打开 `build/bcd-test/index.html` 查看版图。`layout.json` 记录实际器件与坐标，`report.json` 汇总实现和测试，`closure.json` 记录签核依据。`osc-status.json` 验证板载振荡器，`placed.csv` 和 `reloaded.csv` 是两轮游戏实测。世界归档可在同一目录找到。

`minechip verify` 会重新校验归档和证据。`--rtl` 从原始 RTL 重走参考设计验证，`--installed` 还会比对已安装世界的文件。游玩会改变存档字节，核对安装副本应在首次进入该世界前进行。

## 完整工程的本机入口

- 根目录的 `index.html` 和 `templates.html` 是已有两套实验数据时的离线工程库。`docs/catalog.md` 与 `docs/handbook.md` 为本机版本，包含本地文件链接。
- 使用 `uv run minechip catalog` 可为当前 `build/v2/` 的已签核项目生成离线入口。如果已有模板对比库，使用 `uv run python -m benchmarks.studio.delivery --extend-kit` 保留两个入口及其对比关系。完整打包需要已有签核清单和两套验收数据。
- 使用 `uv run python -m tools.distribute --only source` 在本机制作源码与已生成工艺视图的压缩包。Python 包请使用 `uv build`。两者都不会向外部服务上传文件。
- 对开发机进行清理前先备份个人工作区、实测数据与世界。构建目录包含无法仅靠源码还原的用户设计和游戏观测值。
