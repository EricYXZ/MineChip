# 4-bit Q 观测原型

此目录的 Java 源和候选补丁独立于生产采集器。默认二值观测、盲刷、RUN、既有冷载和正式 ABBA 均保持原状。补丁只适用于独立、不计分的向量试验。新协议仍需在 Java 26.4 的一次初装和三轮冷重载中验证。

## 三种证据

| 来源 | 实际观测频率 | 可核验内容 |
| --- | --- | --- |
| 已签核的 M2 存盘 | 初装和三轮重载各一次 | 所有方块、原生比较器 OutputSignal、保持值和交接指纹 |
| 已签核的 M2 samples.csv | 每个激励相稳定后一次 | 各反馈环末端真实比较器、环内其他传输比较器、二值读锁、灯与驱动 |
| 可选 voltage.csv | 起始稳态及后续每个 GT 一次 | 真实强度、投影槽位、连续性、每相额外边沿和未选通变化 |

旧存盘与相末记录无法恢复两个观测点之间的全部幅值变化。历史重放器只签发逐相诊断，不插值、不生成历史 GT 表。单独的 Java 自检使用合成输入，不能替代游戏实测。

## 测点和原始流

由独立提取器从每个保持环逆追反馈后端。每环选择最后一个无侧输入、无覆盖的物理比较器。一个 A 项给出坐标和 4 个由低到高的逻辑槽位。一个 R 或 B 项给出真实中继器或铜灯及其单一槽位。坐标不得复用，槽位必须覆盖完整逻辑 Q 且一一对应。清单首行绑定有序触点图摘要。送入游戏的清单不含期望 Q、向量结果或程序。

每次在服务器线程的 GT 尾部调用 capture。启动帧使用向量 −1，随后每个 DRIVE 和 SAMPLE 等待 GT 都有一帧。只允许首次读取产生整幅图像，其余帧按实体编号递增记录变化的十六进制强度。未变化的 GT 仍保留帧和 CRC。比较器的有效范围为 0 至 15。二值读数统一为 0 或 15。逻辑 Q 由同一份快照投影，重叠的旧探针也从缓存取值。每个实体每 GT 只有一次源读取。

Python 按带签核摘要的真实时序文件检查每个 GT、向量号、采样边界和读数计数，以原始幅值自行计算 Q 和 CRC，再逐相核对独立模型与旧实测稳定值。CRC 用于发现投影不一致。整个文件和时间表的完整性由外部采集收据的 SHA-256 绑定。若某一实体出现未选通变化、额外过渡或中间幅值，即使采样点正确也会拒绝。

## 离线重放与准备

完整保留每份归档目录，尤其是原始 CSV、存盘投影、旧证明轨迹和 4 个阶段的衍生表。以下命令从项目根执行，使用已安装项目的 Python 环境。

~~~text
python -m tools.hybrid4.voltage_monitor_archive run <new-case> --source <signed-M2-experiment>
python -m tools.hybrid4.voltage_monitor_archive replay <case>
python -m tools.hybrid4.voltage_monitor_observe prepare <case> <stage> <new-overlay> --reference-sha256 <approved-result-digest>
~~~

只允许向独立试验工程叠加新目录下的 payload 文件。覆盖层保留原有引脚、探针、合规监视范围和驱动顺序，把有答案的测试替换为仅含输入的 observe。每轮重新构造 Java 读头。第 1 至第 3 次重载都应使用紧邻上一轮保存的世界，零重新安装。

## 候选接入

在独立的试验源码副本中审查 observer.patch 和两个运行时类 VoltageMonitor、VoltageMonitorWorld。补丁只增加可选的 voltageTrace 清单摘要和回调。它禁止同时开启旧 levelTrace、振荡器、ROM 编程或其他控制模式。未设置摘要时沿用旧协议。生产工程不会自动加载此目录。

先单独编译 VoltageMonitor.java 和 VoltageMonitorSelfTest.java，再用 eda.VoltageMonitorSelfTest 生成全新的合成夹具目录。自检检查重复调用缓存、旧帧拒绝、重复 GT 拒绝和真实读数次数。跨语言核验入口为下列第一条命令。

对于真实游戏试验，外层采集器还需逐文件封存 contacts.txt、voltage.csv、原有物料、输入、状态、采样、时序、PID、生命周期和存盘投影。将新文件的摘要写入 launch.json 的 raw_sha256，独立保存启动收据摘要。保留任何异常、缺帧或失败的原始尝试。验证器不会把签核前的局部观测或未经批准的摘要变成正式结果。

~~~text
python -m tools.hybrid4.voltage_monitor_chain interop <synthetic-folder>
python -m tools.hybrid4.voltage_monitor_observe verify <case> <stage> <new-capture> --reference-sha256 <approved-result-digest> --launch-sha256 <approved-launch-digest>
python -m tools.hybrid4.voltage_monitor_chain verify <case> <initial> <reload-1> <reload-2> <reload-3> --reference-sha256 <approved-result-digest> --launch-sha256 <h0> <h1> <h2> <h3>
~~~

四轮验证还会检查进程收据、安装次数、上一轮存盘指纹，以及每轮 Anvil 投影和旧签核物料的一致性。该验证独立于 QuietHost、整片时钟与最终晋升门禁，不签发性能结论。
