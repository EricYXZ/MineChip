# 8×32 字节阵列双接口核验

## 直出异步读口

外部驱动按低位在前排列，依次是 32 位数据、3 位写地址、3 位读地址、4 位字节使能和时钟。A 使用原生 256 位 W3 锁存阵列，B 使用 64 个 4-bit 保持环。两板都从原有输出二极管后的强实体引出相同材质的 32 盏灯。实验不增加采样选通。状态、输入、物料及脚本在签核快照内逐项绑定。

每笔事务有两个真实读数时点。第一相同时建立地址、数据、字节掩码并拉低时钟，检查异步旧值。第二相升高时钟，等待 4 RT 单脉冲和阵列稳定，检查同址写后即时读值。每相允许每位从旧值向唯一目标变化一次。稳定时点之外的多余跳变、未选通写或丢失边沿都会造成淘汰。每次 ABBA 计时先进行 32 笔预热并恢复全零，随后一相空闲，实测 1,610 笔，再用末尾低电平相作为不计分的计时哨兵。原计量器一组记录一个读数相。最终账目合并两相，重新核对整笔驱动至灯、写时钟至灯、GT、调用数和频率。

冷载使用原始 Java levelTrace 与全体方块变更记录。A 每 GT 记录 256 个锁和 256 个侧驱动，B 每 GT 记录 1,296 个比较器强度。其余二值信号由方块变更事件补足。B 的 784 个内部及出口端点与原静态审计逐一对应，强实体按真实强驱动求最大值。另查 64 个实际保持比较器和一个单脉冲。冷载不向 JVM 提供答案。计时两板都只在稳定时点各读 256 个独立物理探针，不启用额外 GT 追踪。

初装和三次重载分别使用新 JVM。冷链按原始向量顺序分成四段，每段开始先复读上个存盘，再经真实引脚恢复向量前缀状态，最后写入独立的保持图像。各段开头与末尾保留完全静止相。跨存档比对物料、所有比较器输出强度、原生状态、前一世界指纹和未完成计划事件。启动或主机失败的条目逐个保留。确定的电气淘汰不可重新挑选替代结果。

### 命令

准备已经签核的静态试验输入和新的二值开放态证明。以下 PowerShell 命令从工程根运行，目录名必须是新的尝试。常规重放不需要启动游戏。

~~~powershell
$d = 'build/weave4-hybrid/byte-lab-dev'
python -m tools.hybrid4.byte_lab prepare "$d/direct-new"
python -m tools.hybrid4.byte_lab replay "$d/direct-new"
~~~

单轮独立观察只需一个全新目录和已经准备好的直出工程。每块板各运行一次 99 相盲序列，保留旧二值直出首次毛刺所需的原始前八笔，并覆盖所有字节掩码和每条输入通道的 16 个幅值。该观察不会算作完整电气放行。

~~~powershell
python -m tools.hybrid4.byte_lab_observe run "$d/read-B" "$d/direct-new" B
python -m tools.hybrid4.byte_lab_observe replay "$d/read-B"
python -m tools.hybrid4.byte_lab_observe run "$d/read-A" "$d/direct-new" A
python -m tools.hybrid4.byte_lab_observe replay "$d/read-A"
~~~

正式试验每块板一次命令覆盖初装和三轮存盘重载。完整审核保留并识别每次失败。只有两板都满足 CLOSED 和零额外沿时，measure 才能运行八次独立计时。任一板的电气淘汰会阻止该配对进入计时。加上 --deep 可重演先前未等时和已等时两种入口的原始全阵列电气模拟。

~~~powershell
python -m tools.hybrid4.byte_lab cold "$d/direct-new" B
python -m tools.hybrid4.byte_lab cold "$d/direct-new" A
python -m tools.hybrid4.byte_lab replay "$d/direct-new"
python -m tools.hybrid4.byte_lab measure "$d/direct-new"
~~~

## 独立的同步读候选

该接口另加一个 CAP 引脚、32 个独立读锁和物理侧控网。以自由数据、自由旧读锁状态和 CAP 进行独立 RedProof。两个端口模型各保留所有原始数据沿，逐个送入实际读锁网络，在每笔事务后加 80 GT 开窗和 80 GT 关窗。直出接口的未滤波事件、灯的 4 GT 熄灭惯性以及同步候选的完整边沿分别归档。

此处的 160 GT 是当前静态试验预算，不能用作实测速度。同步候选仅能以独立接口继续验证，不能替代整片原生异步读，也不能覆盖原二值直出淘汰。两条命令均为离线操作。

~~~powershell
python -m tools.hybrid4.byte_lab_interfaces run "$d/interfaces-new" "$d/direct-new"
python -m tools.hybrid4.byte_lab_interfaces replay "$d/interfaces-new" "$d/direct-new"
~~~

原始审核中的「每相每位首沿之后的次数」与「实际边沿减去起止最小必要边沿」分开记录。对相首与相末相同、期间跳变两次的位，前者计一次，后者计两次或一对。所有比较都以完整相和真实符号值为依据。
