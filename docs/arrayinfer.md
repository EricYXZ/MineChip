# 从行为级 SystemVerilog 推断 SRAM 宏

可以在一个普通模块里同时描述存储数组、控制器和显示寄存器。编译器从展开后的变量和读写操作中识别存储边界，逐个选择共享地址的 1RW、独立读写的 1R1W 或双读单写的 2R1W SRAM 宏，再将控制器和外围逻辑布局到同一芯片。设计者不需要声明 `rededa_sram` 或提供替代行为模型。

[完整示例 array_controller.sv](../examples/macros/rtl/array_controller.sv) 包含 13 行、每行 4 位的 `history`，另有 4 位游标、1 位读写相位和 4 位灯寄存器。复位重置控制器，保留存储内容。示例的关键写法如下。

```systemverilog
logic [3:0] history [0:DEPTH-1];
wire valid = cursor < DEPTH;
wire [3:0] selected = valid ? history[cursor] : 4'b0;

always_ff @(posedge clk) begin
    if (!reset && valid && !reading)
        history[cursor] <= pattern;
end
```

上面只摘出存储接口，完整模块还在同一个上升沿过程更新外围寄存器。非二次幂深度需要处理无效地址。可以选择其他明确定义的读出值，例如 `4'hf`。数据通路会保留这个默认值。

## 同拍读写不同地址

[queue_controller.sv](../examples/macros/rtl/queue_controller.sv) 用普通数组描述八行、每行四位的循环缓冲。写指针每拍前进一步，读指针落后两格。上升沿时写入新字并把另一行的旧字采入 `led`。它只需要一份存储内容。

```systemverilog
logic [3:0] slots [0:7];
logic [3:0] beat;
wire [2:0] put = beat[2:0];
wire [2:0] take = put - 3'd2;

always_ff @(posedge clk) begin
    if (reset) begin
        beat <= 4'd0;
        led  <= 4'd0;
    end else begin
        slots[put] <= beat ^ 4'h6;
        led        <= slots[take];
        beat       <= beat + 1'b1;
    end
end
```

复位保留数组，因此恢复运行后的前两拍由先前内容决定。若从零内容和零计数器启动，前两拍灯均为 0，之后依次得到先前写入的 6、7、4、5、2、3、0、1。示例的灯由寄存器驱动，读写地址始终相差两行。对于其他允许读写同址的设计，同沿采样得到旧字，稳定后的异步读口才呈现新值。详见 [1R1W 主单元与时序](dualport.md)。

[regfile.sv](../examples/macros/rtl/regfile.sv) 则需要两个读地址和一个写地址。两个操作数都从同一份数组取出。编译器使用 [2R1W 寄存器堆](multiport.md)，每一位保留一个物理 Q。

## 编译与查看

在工程根目录执行以下命令，输出到一个新的构建目录。使用 `--offline` 可只运行综合、物理提取和形式验证，不启动游戏。

```powershell
python -m minechip examples/macros/rtl/array_controller.sv --macro inferred --clock-source ring --auto-edges 52 --cycles 64 --effort normal --offline --out build/array_demo
python -m minechip examples/macros/rtl/array_controller.sv -P DEPTH=5 --effort fast --clock-source external --cycles 8 --offline --out build/array_small
python -m minechip examples/macros/rtl/queue_controller.sv --macro inferred --clock-source ring --auto-edges 64 --offline --out build/queue_demo
```

第一条明确要求推断，若存储接口不能证明就会报错。第二条使用默认自动选择并把深度改成 5，生成 20 个存储位和 8 个外围位。第三条推断 8×4 双端口宏，保留 8 个外围寄存器位。完整的独立 SRAM 在自动选择下还可使用专门的逐字测试流程。`--macro logic` 可明确要求普通逻辑实现。

- `layout.json` 中每个推断实例有 `inferred: true` 和 `state_map`。本例的 `mem[3][0]` 对应原始 `history[3][0]`，嵌套模块保留 `unit.history[3][0]` 这样的层级路径。单比特字省略最后的位下标。
- `masters/` 保存按深度和位宽复用的物理视图。`macro-lvs.json` 记录宏方块、接口和状态对应检查。
- `formal/rtl/manifest.json` 列出独立金参考使用的原始源文件。推断出的实例不向顶层金参考加入存储行为模型。单宏自身的模型和证明留在相应的主单元目录中。
- 打开 [macro.html 宏版图](macro-view.md) 检查接线点、禁布区和三视图。打开 [index.html 三维检查器](inspector.md) 隔离宏、外围与引脚。实测脉冲图还需要经过核对的游戏采样记录。

## 推断过程

1. Slang 处理参数、宏定义、包含文件、实例和生成块。识别器按变量符号收集固定长度的非打包数组，不依赖数组、端口或控制信号的名称。每个实例都有独立的层级标识。
2. 先截获整字非阻塞写入和异步读取。外围图中将宏的读出字作为自由输入，把地址、写使能和写入数据作为输出。普通寄存器沿用原有的 Q、D 切分方式。所有操作保留执行路径条件，同一过程内对同一行的多次有效写入遵守后写优先。
3. 存在无条件访问时以它的地址为准，否则针对条件访问构造地址选择逻辑。对每个访问，检查「执行条件成立且访问地址不同于共享地址」是否可能成立。对没有直接化简成常量的条件，使用 Z3 检查可满足性。检查覆盖任意输入、旧状态和读出数据，不假定游标一定处于复位后可达的范围。若共址条件可证明就保留 1RW。如果求解器给出可满足反例且允许双端口，识别器只给发生冲突的数组分配各自独立的 `raddr` 和 `waddr`，然后从同一份展开结果重新构造电路并分别验证两个端口。如果读口还有地址冲突且允许第二个读口，就为相应的数组重新分配两条读总线。每个端口仍须证明所有同时生效的访问都落在同一行。未定义读取、端口内冲突或证明不确定都会放弃推断。
4. 普通行译码循环中，多个分支可能都选择同一宏读出值。识别器从形如 `if (a == i) q = mem[i]` 的比较恢复原读地址总线，每个操作仍要通过上述地址检查。仅当选择条件集合与该地址的全部有效行完全一致时，折叠为一个范围检查和数据选择，保留原默认分支。非完整集合不参与此优化。
5. 根据异步读地址依赖安排组合级。默认还检查所有写地址、写数据和使能路径能否前向布线。宏按规格实例化后，对实际红石方块提取的逻辑图与原始 HDL 独立展开结果比较全部输出及下一状态。前面的接口检查不能替代这个最终证明。

Python 调用返回 `macro_rtl.SplitDesign` 或 `None`。后者表示本次没有找到可安全套用的宏边界，由调用方决定是否继续普通综合。

```python
from rededa import arrayinfer

d = arrayinfer.split(
    ["examples/macros/rtl/array_controller.sv"],
    "array_controller",
    parameters={"DEPTH": 13},
    include_dirs=(),
    defines=(),
)
assert d is not None
assert len(d.state_bits) == 61
assert d.instances[0].state["mem[3][0]"] == "history[3][0]"

q = arrayinfer.split(
    "examples/macros/rtl/queue_controller.sv",
    "queue_controller",
    allow_dual=True,
)
assert q is not None and q.instances[0].kind == "sram_1r1w"
assert q.instances[0].state["mem[3][0]"] == "slots[3][0]"
assert len(q.state_bits) == 40
```

## 使用范围

- 支持零起始固定数组，例如 `[0:N-1]` 或 `[N-1:0]`。每个字为单比特或规范的 `[WIDTH-1:0]` 整数向量。尺寸遵循宏生成器限制。
- 每个数组要求一个写入过程、完整字写入和可观察的读数据。多个数组及普通寄存器共用同一个顶层上升沿时钟。可通过层级端口或线网别名传递该时钟。
- 支持参数化子模块、生成多个存储体、地址别名、互斥读写、同址优先写入和带保护的非二次幂地址。宽地址的高位会禁止越界写入，避免截断后误写低地址。
- Python 接口默认 `allow_dual=False`，只尝试共享地址的 1RW。命令行自动及显式推断均允许 1R1W。读写互斥、地址别名和由逻辑保证同址的情况仍优先采用 1RW。同时开启 `allow_dual=True` 与 `allow_two_reads=True` 后，还可映射 2R1W。命令行推断会尝试这三种宏，支持同一设计按存储体混用。
- 不推断需要同拍读取三个不同行或同拍写入两个不同行的阵列、分位写入、多个写进程、异步或负边沿写入、显式初始化、时钟作为数据、不可观察的数据位或组合地址环路。
- `allow_feedback=False` 为默认值。只在后端支持实体回送时设为 `True`，允许由旧读出值生成写使能、写入数据，或独立写口的写地址。两种模式都会拒绝组合读地址环路。

## 验证记录

`python -m pytest -q tests/test_arrayinfer.py` 覆盖参数化层级、单比特字、生成块、非二次幂、互斥访问、混合宏、独立读写、同址写入优先级、采样回写与拒绝条件。安装 Yosys 和 Z3 后，测试会实际生成红石方块并用提取结果做独立等价性验证。另有两项规模测试只覆盖推断阶段。2,048×16 共享地址数组的外围图有 45 个节点，4,096×16 双端口数组的外围图有 58 个节点。后者的 65,536 个存储位只在状态映射中展开。这些节点数不包括实体存储阵列。

5×4 逐行译码的双端口用例中，恢复原读地址总线后，外围图从 79 个节点缩至 24 个节点。在相同的初版宏上，整片由 8,092 个方块缩至 3,506 个，24 个端点均与原始 RTL 等价。该组对比仅测量读地址优化，未计入随后缩短宏内地址线的收益。使用缩短地址线的 8×4 宏时，一次队列离线构建生成 41×54×92、8,399 个方块，红石粉为零。队列示例的独立形式比较覆盖 32 个存储位、8 个外围位和 4 个输出，顶层金参考只包含原始 `queue_controller.sv`。

队列的另一版整片使用缩短地址线之前的 2,834 方块主单元，共 8,483 个方块。该版在 Java 26.4 中先运行 32 拍，暂停后再运行 32 拍，实测周期 828 GT。按坐标还原各位后，用两拍延迟关系独立复核了 2,560 个 Q 读数和 256 个灯读数，两处脉冲源的 128 个脉冲记录均符合预期。

13×4 示例在 Java 26.4 的一次正式构建中为 45×66×120、13,096 个方块，实体图与原始 RTL 比较了 61 个状态位和 4 个输出。首次放置和重载各通过 194 个采样点。独立自运行试验先执行 26 拍，暂停后再执行 26 拍，记录 104 个脉冲。两路脉冲源的实测上升和下降偏斜均为 0 GT。锁线开启到达差为静态提取的 36 RT。

从零状态开始，保持复位拉杆关闭。按 `led[3:0]` 的数值读取，每个十六进制数字对应一拍。前 13 拍写入并显示 `BA98FEDC32107`，后 13 拍读出并取反，显示 `45670123CDEF8`。CSV 位串按最低位在前记录，换算十六进制前应先按引脚名还原位序。复核这 52 拍时可直接由游标和相位推算 3,172 个 Q 读数和 208 个输出读数。
