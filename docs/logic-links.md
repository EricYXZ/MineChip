# 组合逻辑硬宏与跨宏连线

已有 `LAYOUT_PROVED` 或 `CLOSED` 的组合逻辑工程可以直接作硬宏。发送端的方块、引脚和禁布区保留原坐标。接收端整体旋转和平移，原输入拉杆位置改作链路末端，拉杆背后的接线方块和内部电路保留。存储阵列的原位增量流程见[存储宏交换视图](macro-export.md)。

## 复用和替换

以下命令把[请求合并器](../examples/links/request.sv)连到[可反相显示器](../examples/links/polarity.sv)。用 `--connect 发送端输出:接收端输入` 选择一对端口，`--link-span` 指发送中继器到接收接线方块的距离，允许 7 到 256 格。

```powershell
minechip examples/links/request.sv --mapper compound --effort fast --out build/request
minechip examples/links/polarity.sv --mapper compound --effort fast --out build/polarity
minechip link pack build/request --out build/request-lib
minechip link verify build/request-lib
minechip link build/request-lib build/polarity --connect req:req --link-span 69 --io pads --out build/link69-pads
minechip link build/request-lib build/polarity --connect req:req --link-span 69 --io rail --out build/link69-rail
minechip link verify build/link69-rail
minechip compare build/link69-pads build/link69-rail --matched
```

打包可选。若要分享单文件，用 `minechip link pack build/request --out build/request.zip`。命令行可直接传入这个 ZIP，也可以在本地解压后从桌面「模板库 → 连接硬宏」打开目录。重验时使用 `minechip link verify build/request.zip`。

新工程保留两份可独立重放的证据，删除父工程后仍能复核。更换为[带静音的显示器](../examples/links/mute.sv)时，直接把原工程的 `masters/src` 作发送端。

```powershell
minechip examples/links/mute.sv --mapper compound --effort fast --out build/mute
minechip link build/link69-rail/masters/src build/mute --connect req:req --io rail --out build/muted
minechip simulate build/muted --inputs '{"src_a":1}' --gt
```

使用单文件自包含模块、原生 RedProof、同一 Weave 工艺和周边引脚。可以复用同一模块的两个实例。支持普通矩阵、紧凑复合单元和带下标的总线位，例如 `--connect 'sum[1]:req'`。顶层引脚加 `src_` 或 `dst_` 前缀，`a[0]` 展开为 `a_0`，遇重名时拒绝连接。一次连接两个宏的一对端口，其余端口保留。两端合计最多 10 个外部输入位，以覆盖每个单拉杆定向转换。多文件、头文件、外部初始化和非默认参数覆盖不在这一接口内。

## 可复核的边界

- [打包器](../src/rededa/export/logic_link.py)保存 `abstract.json`、`macro.lef`、`macro.lib`、`macro.blackbox.v`、`outline.svg` 和 `bom.csv`。时间弧来自各输入至输出实际通过的器件。Liberty 按标称 20 GT/s 表示，1 RT 等于 100,000,000 ns。重验会重新生成每个视图并按字节比较。
- [装配器](../src/rededa/pnr/logic_link.py)核对签核摘要、原始 RTL、引脚朝向、支撑和禁布区，重放两个主单元的 RedProof 证据。主单元内部不再布局布线或重新搜索证明。新顶层重新提取连接、检查时序，并用实例化原模块的 RTL 证明整片输出。查看 `report.json` 的 `incremental` 和 `layout.json` 的 `masters`。
- [提取与预检](../src/rededa/verify/logic_link.py)检查物理连接，遍历所有只改一个拉杆的定向转换，并在同一条 GT 时间线上复核输出和两个边界探针。每次只改一个拉杆，然后至少等待 `period_gt` 游戏刻。使用铁轨时，发送端须上电为低且每个输入到发送端的全部路径极性一致。混合极性、异步毛刺源或上电为高请用中继器。已签核的 XOR 可作铁轨接收端。
- 打开工程中的 `index.html` 可查看两端禁布区、三维关键路径、波形及施工图。实测后可在波形列表选择「跨宏连线」，对照发送端和接收端。两个主单元的实机状态不会自动延续到新顶层。

## Java 26.4 实测

```powershell
minechip release build/link69-pads --runs 2 --no-install
minechip release build/link69-rail --runs 2 --no-install
minechip verify build/link69-pads build/link69-rail --rtl --reprove
minechip compare build/link69-pads build/link69-rail --matched
```

两份 69 格对照工程均为 `CLOSED`，尺寸 76 × 6 × 7 格，占 6 个区块，复用 48 个原有方块。相同顶层 RTL 和输入轨迹，每轮 25 个样本，含初态及全部 24 个单拉杆定向转换。静态延迟包含两端逻辑。下表实测取第二轮重载。

| 线路 | 方块 | 链路 RT | 整板 RT | 等待 GT | GT 预测变化 / 峰值 | 实测变化 / 峰值 | 邻居调用 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 中继器 | 152 | 34 | 44 | 116 | 450 / 2 | 474 / 2 | 4,236 |
| 铁轨链 | 173 | 7 | 17 | 64 | 1,082 / 20 | 1,114 / 20 | 22,396 |

铁轨方案缩短了 27 RT，代价是多 21 个方块和更多邻居调用。每轮 8 次实际连线翻转都核对了 6 个侦测器的 2 GT 脉宽、铜灯状态及读出，发送到接收为 14 GT。中继器路径为 68 GT。预测不统计外部拉杆本身的变化，铜灯预测按亮灭计次，实机会额外记录铜灯断电。
