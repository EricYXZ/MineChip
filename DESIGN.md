---
name: MineChip
description: Windows WPF 红石设计工作台的控件、版图与仿真显示规范
colors:
  primary: "#387D2C"
  accent: "#A5E76D"
  selected-stone: "#486736"
  selected-ink: "#E4FFBC"
  warm: "#FFCF68"
  error: "#FF8672"
  canvas: "#171719"
  panel: "#29292B"
  lift: "#39393B"
  rule: "#4C4D50"
  edge: "#0C0B0C"
  stone: "#C6C6C6"
  charcoal: "#292828"
  carved: "#464646"
  main: "#F4F3ED"
  sub: "#C0BFB9"
  button: "#656568"
  tab: "#5C5C5E"
  side-action: "#555557"
  white: "#FFFFFF"
  field: "#101011"
  field-ink: "#F1F1E9"
  picker: "#202021"
  overlay: "#1F2328F3"
  overlay-ink: "#FAFAF5"
typography:
  headline:
    fontFamily: "Microsoft YaHei UI, Microsoft YaHei, Segoe UI"
    fontSize: "20px"
    fontWeight: 600
  title:
    fontFamily: "Microsoft YaHei UI, Microsoft YaHei, Segoe UI"
    fontSize: "15px"
    fontWeight: 600
  body:
    fontFamily: "Microsoft YaHei UI, Microsoft YaHei, Segoe UI"
    fontSize: "13px"
    fontWeight: 400
  action:
    fontFamily: "Microsoft YaHei UI, Microsoft YaHei, Segoe UI"
    fontSize: "13px"
    fontWeight: 600
  label:
    fontFamily: "Microsoft YaHei UI, Microsoft YaHei, Segoe UI"
    fontSize: "12px"
    fontWeight: 400
  mono:
    fontFamily: "Consolas, Cascadia Mono, Microsoft YaHei UI"
    fontSize: "13px"
    fontWeight: 400
rounded:
  square: "0px"
spacing:
  tight: "4px"
  label-gap: "6px"
  inset: "8px"
  group: "12px"
  panel: "15px"
  gutter: "20px"
components:
  button-base:
    backgroundColor: "{colors.button}"
    textColor: "{colors.white}"
    typography: "{typography.action}"
    rounded: "{rounded.square}"
    padding: "6px 13px"
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.white}"
    typography: "{typography.action}"
    rounded: "{rounded.square}"
    padding: "6px 16px"
  button-flat:
    textColor: "{colors.main}"
    typography: "{typography.body}"
    padding: "4px 9px"
  button-side:
    backgroundColor: "{colors.side-action}"
    textColor: "{colors.white}"
    typography: "{typography.action}"
    padding: "6px 9px"
  page-tab:
    backgroundColor: "{colors.tab}"
    textColor: "{colors.main}"
    typography: "{typography.action}"
    padding: "5px 12px"
  page-tab-selected:
    backgroundColor: "{colors.selected-stone}"
    textColor: "{colors.selected-ink}"
  input-field:
    backgroundColor: "{colors.field}"
    textColor: "{colors.field-ink}"
    padding: "4px 8px"
  picker:
    backgroundColor: "{colors.picker}"
    textColor: "{colors.main}"
    typography: "{typography.body}"
  panel:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.main}"
    rounded: "{rounded.square}"
    padding: "{spacing.panel}"
  pin-bank:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.main}"
    rounded: "{rounded.square}"
    padding: "{spacing.group}"
  lamp-bit:
    backgroundColor: "{colors.canvas}"
    textColor: "{colors.warm}"
    width: "76px"
    padding: "7px"
  viewport-badge:
    backgroundColor: "{colors.overlay}"
    textColor: "{colors.overlay-ink}"
    padding: "5px 9px"
---

# Design System: MineChip

## Overview

**Creative North Star: "红石工作台"**

浅灰石板托住源文件和工艺选项。进入版图或仿真后，深色工作区铺满窗口中部，让方块、走线和灯态成为读图的重点。

像素画用来辨认器件，中文说明操作，等宽字符保留信号和数值的对齐关系。控件的明暗边缘提示哪里能按、哪里能填。

**Key Characteristics:**

- 方角石板、凸起按键和内凹槽位。
- 主操作、当前页和验证结果各有对应的绿色。
- 图形与工程数据并排，离线验证和游戏实测分列。

## Colors

- **操作与选择**　草绿用于添加源码、综合与布线、导出版图等主操作。当前页用苔绿底配浅绿字，亮绿标出就绪、通过或已选的项目。
- **信号与异常**　琥珀黄标出亮灯位值、亮灯数量和待更新提示。珊瑚红用于错误及停止任务。版图的功能色由图例单独解释。
- **底色与文字**　深板岩画布上依次叠放面板、浅一阶的分组标题和灰色细线。深底用暖白正文和浅灰说明，浅石板用炭黑标题和深灰说明。

**The 状态文字 Rule.** 颜色旁保留状态词、数值或位号。验证结果逐项写明“通过”“已证明”或“未运行”。

## Typography

工作台、页签、控件和短标题采用 Fusion Pixel 的 MineChip 子集，工作台标题为 24 DIP。中文长说明使用 Microsoft YaHei UI，依次回退到 Microsoft YaHei 和 Segoe UI。标识、器件、草地方块与远景由本地像素网格绘制。

模块名、日志、坐标和位值采用 Consolas，依次回退到 Cascadia Mono 和 Microsoft YaHei UI。版图浮层的方块计数优先用 Cascadia Mono。长文件名单行省略，悬停显示全名。

## Layout

文首的 px 数值对应 WPF 设备无关单位（DIP），双值内边距按上下、左右排列。首次启动以 1430 × 910 为目标，后续优先恢复已保存尺寸。常规最小尺寸为 940 × 620，初始尺寸和最小尺寸均受 Windows 工作区域限制。自检截图默认使用 1440 × 910。标题栏、页签栏和底栏分别占 53、59、33 DIP，中间区域伸缩。

窗口宽度不足 1240 DIP 时，展开的工程栏从 222 缩至 182 DIP，页签只保留工作台和 RTL 的图标。扣除工程栏后可用宽度不足 968 DIP 时，版图收起右侧概览。工作台使用独立的可用尺寸判断，优先压缩模板行和说明，参数区可滚动。

## Elevation & Depth

桌面与离线报告共用方块轮廓、石砖纹理、凹陷物品槽和草绿色操作键。工作台石板有黑色外框，左上亮、右下暗。文件槽反转这两条边。按键用两层内缘表现厚度，按下时明暗互换，内容下移 1 DIP。版图概览和仿真分区靠底色、边框及分隔线区分层级。

## Shapes

面板、输入框和按钮均为直角。按钮外框通常为 2 DIP，工作台石板外框为 3 DIP。窗口启用布局取整与像素对齐，器件图使用清晰的阶梯轮廓。

## Components

- **按键**　普通键与主键最小高度为 36 DIP。悬停时外框变白，键盘聚焦时外框变金黄，禁用时按键变灰且内容变淡。平面键用于标题栏和日志操作，侧栏操作键靠左对齐。
- **文本框和选择器**　文本框聚焦时内框变亮。选择器右端保留独立箭头区，展开后描绿边，当前选项用亮绿字。
- **页签**　图标配短标签，选中页保持凸边。右侧命令随当前任务及生成结果变化。
- **版图与试验台**　图例对照功能色，概览按行排列名称和数值。输入拉杆可按，输出灯只读。宽总线采用紧凑灯格，悬停可查信号名、位值和已有坐标。

## Do's and Don'ts

### Do

- **Do** 复用 `Theme.xaml` 的控件模板和 `Views/BlockArt.cs` 的器件图。
- **Do** 保留可见的键盘焦点和禁用反馈，让用户看清当前能执行的操作。

### Don't

- **Don't** 用装饰性像素字替代长篇说明、源码或密集读数。
- **Don't** 把离线证明显示为游戏实测通过，或用示例结果填充空工程。
