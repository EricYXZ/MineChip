# 第三方资源与归属

## 界面字体

- [Fusion Pixel Font](https://github.com/TakWolf/fusion-pixel-font/releases/tag/2026.11.10) 的 12px 简体中文比例字体用于像素界面，独立版图查看器和工作台嵌入了子集。桌面字体使用 [MineChip Pixel UI](desktop/MineChip.Desktop/Fonts/MineChipPixel.ttf) 字体名。[生成脚本](tools/pixel_font.py)从仓库内原字库提取界面字形。[版权与 SIL Open Font License 1.1](src/minechip/web/MineChip-LICENSE.txt)
- [Geist](https://github.com/vercel/geist-font) 由 The Geist Project Authors 提供。[版权与 SIL Open Font License 1.1](src/minechip/web/Geist-LICENSE.txt)

再分发含嵌入字体的页面时，请保留对应的版权与许可声明。

## RTL 示例

[PicoRV32 板卡](examples/picorv32/README.md)使用 [YosysHQ/picorv32 固定版本](https://github.com/YosysHQ/picorv32/tree/ef203c2b0a3fb793280f5114941416c425c5b461)的[原始内核](examples/picorv32/upstream/picorv32.v)及[适配版本](examples/picorv32/picorv32_redstone.v)。原始文件、派生 RTL 和工程内嵌的内核保留 Claire Xenia Wolf 的版权和 [ISC 许可](examples/picorv32/upstream/COPYING)。

[examples/serv](examples/serv) 中的 SERV 来自 [Olof Kindgren 的 SERV 工程](https://github.com/olofk/serv/tree/f200eb2ed7b69ac1c6b8eddd47654522aeee5ce8)。[ISC 许可](examples/serv/LICENSE)适用于这些文件及其测试副本。[上游版本与文件摘要](examples/frontend/evidence/serv-source.json)用于核对输入。

[双井演示板](examples/falling/serv_well8.sv)在处理器外部实现存储、总线握手、可编程指令字段和灯屏控制。SERV 作为待综合的第三方 RTL 输入使用。影片工具可以调用用户本地的 FFmpeg，将实机截图按顺序编码为静音视频。

[VexRiscv 示例](examples/vexriscv/README.md)使用 [LiteX 固定版本](https://github.com/litex-hub/pythondata-cpu-vexriscv/tree/642ecfed1c84460555d6d803d660cc60cfc1ecb6)的 [VexRiscv_Min.v](examples/vexriscv/upstream/VexRiscv_Min.v) 和从它生成的两态适配版本。保留 [VexRiscv MIT 许可](examples/vexriscv/upstream/LICENSE.VexRiscv) 与 [LiteX 数据包 MIT 许可](examples/vexriscv/upstream/LICENSE.LiteX)。上游 CPU 是被编译的电路。红石映射、物理设计与证明由 MineChip 实现。

## 外部工具与游戏

Python 依赖见 [pyproject.toml](pyproject.toml) 和 [uv.lock](uv.lock)。Yosys、Icarus Verilog、编译器、JDK、Fabric 和 Minecraft 由用户在本机配置，各自适用原有许可。本仓库不分发游戏客户端、游戏资源包、启动器账户、第三方模组二进制或存档。

MineChip 是独立的社区项目，与 Mojang Studios 及 Microsoft 没有隶属、赞助或背书关系。Minecraft 名称仅用于说明兼容目标。

以上许可仅覆盖相应的第三方材料。
