# MineChip

<!-- impeccable:product-schema 1 -->

## Platform

Windows x64 原生桌面应用，中文工作界面。目标环境为 Minecraft Java 版。

## Users

编写 Verilog 和 SystemVerilog 的设计者，以及需要搭建、调试、复用红石系统的工程师和玩家。

## Product Purpose

保留真实 RTL 的输入形式。将逻辑、时钟、存储与信号传送映射为游戏允许的物理器件和方块摆放，生成可以核查、搭建和运行的红石电路。

## Operating Context

每次普通启动从空工程开始。用户选择一个或多个 RTL 文件、确定顶层模块、配置红石工艺并执行编译。在同一个桌面工作台查看三维版图、引脚、仿真、波形、材料用量和签核证据。

## Capabilities and Constraints

默认用自研工具链对支持的语言子集进行综合、布局、布线和证明。投影与结构 NBT 优先。玩家世界和 Minecraft 验收按需启动。真实程序由世界内的实体 ROM 取指。CPU 贪吃蛇仅为可选的系统级演示。

## Brand Commitments

MineChip 使用原创的 Java 版工作台和背包风格，灰石浮雕按键、像素图标、深色工作区。避免浏览器或网页式操作。

## Evidence on Hand

工程的 `layout.json`、`physical.json`、`pin-map.json`、`closure.json`、采样文件及导出清单是显示设计状态的依据。没有生成的结果必须保持空白，分开标示离线结果和进游戏后的实测。
