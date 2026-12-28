# 早期工作台的 HTTP 兼容接口

[MineChip 桌面端](studio.md)无须 HTTP 服务。下文仅供重放历史实验。

在 MineChip 目录运行。

```powershell
python -m rededa.studio
python -m rededa.studio --no-open --port 8765
```

第一条命令使用空闲端口，并在浏览器打开终端打印的地址。第二条命令指定端口，保留手动打开浏览器的选择。工作台只绑定 `127.0.0.1`，按 Ctrl+C 关闭，无后台常驻服务。使用终端输出的完整地址，包括端口。

**只编译自己信任的 RTL。** 工作台对文件、指令和参数设有限制，但没有为 Slang、Yosys、布局工具或 Java 建立操作系统级沙箱。极大的参数或展开规模仍可能消耗大量 CPU、内存或磁盘。不要把端口代理到其他主机。

## 操作流程

1. 挑选模板，编辑单文件 SystemVerilog 和顶层名。**生成并安装到 MC** 通过单次 build 请求依次执行编译、游戏验证和安装。**离线编译与证明** 采用以下分步流程。工作台生成全新随机目录 `build/studio/s_<24位十六进制标识>/`，在该目录内运行固定参数的 `python -m minechip source.sv --top ... --out . --offline`。源码、日志、正式证明及版图都保留在工程目录中。离线编译不会启动游戏。
2. 通过查看器检查版图、等价性和测试覆盖。形式证明通过且产物齐全后，当前会话才可发起独立的实机验收。既有 `build/v2` 工程和前次会话工程均可查看。需要重新发布时，将可信源码在本次会话中重新编译。
3. 发布请求必须明确是否安装和复验次数。服务端复核离线产物的文件指纹，然后调用 `python -m minechip release . --runs N`。不安装时追加 `--no-install`。此步骤由现有验收流程启动独立 Java 客户端、生成实验副本和存档，可能持续较长时间。安装时发布器会为重名世界追加独立标识，复制目标必须是新目录。离线工程只允许发起一次发布，失败后请查看日志并重新编译。
4. 只有实机状态为 PASS 的工程才可下载 ZIP 或查看实测波形。波形播放仅读取已有记录，不干预正在运行的电路。

## HTTP 契约

每次启动重新产生会话令牌。首页响应把 `__STUDIO_TOKEN__` 写入 `meta[name="studio-token"]` 的 content 属性。所有 POST 请求须由工作台同源页面发起，使用 `Content-Type: application/json`、浏览器自动生成的同源 Origin、单一 Content-Length 和 `X-Studio-Token` 头。禁止在 URL 中传递令牌。Host 必须是绑定地址及端口。接口不提供跨域授权。

| 请求 | 响应 |
|---|---|
| GET /api/masters | 已登记存储母版的实例模板和编译设置。 |
| GET /memory/index.html | 带局部坐标和引脚的存储母版库。 |
| GET /memory/exports/macros.zip、GET /memory/bundle | 核对母版目录后返回 ZIP，或带文件名、摘要和 Base64 内容的 JSON。 |
| GET /api/templates | templates 数组，每项包含 id、top、source、options。 |
| GET /api/projects | projects 数组按更新时间倒序排列，active 为当前任务或 null。hasTemplateLibrary 表示存在整套模板实测索引。 |
| GET /templates、GET /api/template-projects | 用同一工作台打开模板实测库与相应清单。已验收模板使用独立的 tpl_ 标识，返回实际工程信息和世界下载。 |
| GET /api/projects/{id} | project 摘要、report 完整报告、source 源码、options 设置、signoff、photos、heatmap、binding、search 与本次会话的最近 job。 |
| GET /api/projects/{id}/viewer | 单文件 HTML 查看器，允许行内脚本和本地下载，浏览器将其放在独立沙箱内。 |
| GET /api/projects/{id}/photo | 已有 overview.png。若缺少图片，项目摘要中 photoUrl 为 null。 |
| GET /api/projects/{id}/photos/{name} | 已登记且通过拍摄记录核对的指定相机 PNG。 |
| GET /api/projects/{id}/macro | 宏装配与引脚平面图。 |
| GET /api/projects/{id}/library | 本工程导出的母版 ZIP。 |
| GET /api/projects/{id}/archive、GET /api/projects/{id}/bundle | 分别返回世界或本工程母版的 filename、sha256 和 Base64 payload。此形式限制为 64 MiB。 |
| GET /api/projects/{id}/zip | 已完成实机验收的存档附件。 |
| GET /api/projects/{id}/trace | 优先返回板钟数据，其次为手动重载记录。 |
| GET /api/projects/{id}/manual | 只读手动重载记录，保留拉杆与灯值的实际顺序。 |
| GET /api/projects/{id}/pads | 实体引脚位置、插座、朝向、NC 标记和出生坐标。 |
| GET /api/jobs/{id} | job 任务对象，日志为最近 64 KiB，建议约每秒查询一次。 |
| POST /api/build | 请求体同 compile。执行完整流程，复验两轮并安装新存档。 |
| POST /api/compile | 接收编译请求，成功排入时返回 202 和 job。 |
| POST /api/projects/{id}/release | 接收实机验收与安装请求，返回 202 和 job。 |
| GET /MineChip.woff2、GET /MineChip-LICENSE.txt | 点阵字体和许可。 |
| GET /Geist.woff2、GET /Geist-LICENSE.txt | 工作台字体和许可。 |

服务端决定所有文件名和命令行。请求中不能传入目录、路径、命令、任意编译标志或工具名。项目读取仅对应固定文件，重定向目录、符号链接和硬链接文件不作为成果提供。项目 id 使用响应中的原值。

### 编译请求

```json
{
  "top": "demo",
  "source": "module demo(input a, b, output y); assign y = a ^ b; endmodule",
  "options": {
    "macro": "auto",
    "mapper": "auto",
    "returnPath": "auto",
    "wallBudget": null,
    "banksPerTier": null,
    "objective": "balanced",
    "effort": "normal",
    "clockSource": "auto",
    "display": true,
    "autoEdges": 24,
    "cycles": null
  }
}
```

选项可省略，缺省值如上。请求体最多 256 KiB，源码 UTF-8 编码最多 64 KiB。顶层名限 1 至 64 个 ASCII 字母、数字或下划线，首字符不能是数字，不能使用系统保留设备名。

| 参数 | 可用值 |
|---|---|
| macro | auto、logic、sram、rom。display64 模板使用 rom。 |
| mapper | auto、select、refine、portfolio。 |
| returnPath | auto、column、wall、critical。critical 限折叠寄存器网格。 |
| wallBudget | null 或非负安全整数。仅 critical 可指定上限，零表示保留全部侦测器列。 |
| banksPerTier | null 或 1 至 256 的整数。 |
| objective | balanced、compact、speed、quiet。 |
| effort | fast、normal、high。 |
| clockSource | auto、ring、external。专用 ROM 和 SRAM 宏不支持 ring。 |
| display | 布尔值，false 会添加 --bare。 |
| autoEdges | 4 至 1024 的整数。 |
| cycles | null 或 1 至 512 的整数。 |

单文件入口拒绝预处理指令、外部 include、读写存储文件、仿真系统调用、DPI 和库导入。双引号、反引号和反斜杠在整个文件中都受限制，包括注释。允许的纯表达式系统函数为 `$clog2`、`$bits`、`$signed`、`$unsigned`，仍需满足[综合前端支持范围](rtl.md)。采用参数、生成块或者多个模块时，请将模块放在同一文件内。

### 发布请求

```json
{"install": false, "runs": 2}
```

两个字段均为必填。install 是布尔值，runs 是 1 或 2。任务对象包含 id、projectId、action、status、started、finished、log、error。action 取 build、compile 或 release，status 取 running、succeeded 或 failed，时间采用 Unix 秒。正在运行时 finished 和 error 为 null。

项目摘要包含 id、top、origin、updated、status、blocks、area、volume、size、delay_rt、registers、vectors、formal、game、canRelease、hasSource、hasViewer、hasZip、viewerUrl、zipUrl、photoUrl。origin 为 v2 或 studio。status 为 ready、running、failed 或 verified。尚未生成的指标或资源地址可能为 null。

同一工作台一次只执行一个任务。请求错误形如 `{"error":"说明"}`。常见响应有 400 参数无效、403 来源或授权无效、404 成果不存在、409 正忙或产物已变更、413 体积超限和 415 内容类型错误。任务执行失败时，查看 job.error 及 job.log。完整日志保存在相应的 studio-build.log、studio-compile.log 或 studio-release.log。

若请求头无效，工作台立即发送错误 JSON 并关闭发送方向。随后最多用 0.2 秒丢弃 256 KiB 在途数据，避免 Windows 因尚有数据未读而重置连接。丢弃的数据不会参与解析，原有来源校验、请求大小限制和超时保持不变。

## 方案比较

search 只从本工程的 candidates.json 中读取受限的几何、时延、评分、映射和搜索标记。只展示至少两行合法候选且胜出行逐项匹配报告的记录。id 保留原文件中从 1 起的编号。attempted 与 rejected 包含被排除的试验，rows 只含有分数的合法点，不向浏览器传送内部错误路径。只对最终采用的版图显示工程的证明和世界。

## 实体引脚

```json
{
  "pads": [
    {"name": "clk", "kind": "clock", "contact": [-10, 64, 8], "socket": [-9, 64, 8], "facing": "west", "nc": false},
    {"name": "q[0]", "kind": "output", "contact": [-10, 69, 1], "socket": [-10, 69, 1], "facing": "west", "nc": false}
  ],
  "spawn": [2, 59, 34]
}
```

该只读接口从 layout.json 获取顺序和坐标，每个坐标均为 [X, Y, Z]。kind 取 input、output、clock 或 run，facing 是朝向外侧的水平法线。某些灯本身就是强供能插座，因此 contact 和 socket 可以相同。spawn 为世界出生点。

工作台优先读取 pin-audit.json，缺少该文件时读取 pin-map.json。仅当对应检查结果为 PASS，且数据输入名位于 nc 名单中时，才将该脚标为 NC。NC 表示该输入在提取图中没有抵达任何输出或下一状态端。旧工程没有检查记录时 nc 保持 false，不能据此单独判定已连通。缺少引脚或出生点数据时相应数组为空。

## 实机波形

```json
{
  "kind": "clock",
  "total": 1,
  "outputs": ["q[0]", "q[1]", "q[2]", "q[3]"],
  "inputs": ["reset", "clk"],
  "points": [{"index": 0, "sample": 1, "tick": 821, "bits": "1000", "drive": "00", "phase": "run", "run": "1"}]
}
```

kind 为 clock 时，选用 run-trace.csv 中的 sample_gt 与 observed。没有合格自动记录时使用 reloaded.csv 中的 tick 与 observed，kind 为 manual。仅返回状态为 PASS、宽度正确且和期望一致的二值样本。位串顺序与 outputs 一一对应。total 为筛选后完整样本数，points 最多返回前 4096 条，所有位串总计不超过 1,048,576 位。拖动回放的范围应按 points.length 设置。未完成实机验收或缺少有效记录时返回 kind=none、total=0 及空的 points 数组。

端口顺序取自布局中的 inputs 和 outputs 字典，对应 test.txt 中的实际驱动端和读出端。只有输入位串完整、宽度匹配且输入输出总位数在限制内时才给出 inputs、drive 和 sample。sample 是从 1 开始的原始数据行号，index 从 0 开始，跳过不合格记录后两者可能不再相邻。缺少 drive 时保留灯值，不补零。板钟记录另含 phase 和 run，分别表示运行段或恢复段、采样时的 RUN 拉杆位置。

当板钟和手动的实测文件同时存在时，工程摘要中的 hasManualTrace 为真。详情中的 photoFrame 仅在有对应归档摘要、拍摄通过且重放与测试向量相符时给出，包含 sample、inputs 和 bits。此处的 sample 始终指向手动记录。相册按实际视角读取，切换波形不会生成新画面。

## 测试

```powershell
python -m pytest -q tests/test_studio.py
```

HTTP、路径和任务测试使用临时目录及本机临时端口，发布器用替身。真实离线全加器测试需要可用的 Yosys 和 Z3，全程不启动游戏。
