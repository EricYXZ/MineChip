using System.Diagnostics;
using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using Microsoft.Win32;
using MineChip.Desktop.Services;
using MineChip.Desktop.Views;
using static MineChip.Desktop.Views.Ui;

namespace MineChip.Desktop;

public partial class MainWindow
{
    private static string Fmt(long n,string suffix="")=>n>0?n.ToString("N0")+suffix:"—";
    internal static string ClockUnits(long ticks)=>ticks<=0?"—":$"{ticks/2d:#,0.#} 红石刻 ({ticks:N0} GT)";
    private static string Pretty(string word)=>word switch{
        "PASS"=>"通过","PROVED"=>"已证明","CLOSED"=>"实机通过","LAYOUT_PROVED"=>"离线证明通过",
        "VERIFIED"=>"实机复验通过","BURNED"=>"回读通过","EXPORTED"=>"投影已生成",
        "PENDING"=>"待复核","NOT_RUN"=>"未运行","NOT_REQUESTED"=>"未请求","RUNNING"=>"运行中","FAILED" or "FAIL"=>"失败",
        "STATIC_PASS"=>"静态检查通过","IMPORTED"=>"外部文件","LOCAL_TERMINALS"=>"局部端子",
        ""=>"无记录",_=>word
    };
    private static string Tone(string status)=>status switch{
        "PASS" or "PROVED" or "CLOSED" or "LAYOUT_PROVED" or "VERIFIED" or "STATIC_PASS" or "EXPORTED" or "BURNED"=>"Accent",
        "FAILED" or "FAIL"=>"Error",_=>"Sub"
    };
    private static (string Label,string Sprite) MaterialCountFor(string raw)
    {
        string kind=raw.Split('[')[0].Replace("minecraft:","");
        return kind switch {
            "redstone_wall_torch"=>("墙上红石火把","torch"),
            "redstone_wire"=>("红石粉","dust"),
            ""=>("接触点","stone"), _=>BlockInventory.Label(kind)
        };
    }
    private static string PinClass(string kind)=>kind switch{
        "clock"=>"手动时钟","run"=>"自动运行","input"=>"输入","output"=>"输出",_=>kind
    };
    private FrameworkElement DesignInspector(DesignData data)
    {
        var p=data.Project;
        var main=Column(Text("设计概览",15,strong:true),Text(p.Top,15,"Main",true,true).Gap(17,3),
                        Text(data.Kind,12,"Sub"),Rule(16),
                        Text("版图尺寸  ·  X × Y × Z",12,"Sub"),
                        Text(data.Size==""?"—":data.Size,16,"Main",true,true).Gap(7,9),
                        Pair("方块数",Fmt(data.Count)),Pair(data.IsHex?"保持位":"寄存器位",Fmt(data.Registers)),
                        Pair("输出端",Fmt(data.Pins.Int("outputs",data.Manifest.Get("ports").Get("outputs").ValueKind==JsonValueKind.Object?
                            data.Manifest.Get("ports").Get("outputs").EnumerateObject().Count():0))),
                        Pair(data.IsDevice?"采样等待":"板钟周期",ClockUnits(data.IsDevice?data.SampleWait:data.Period),"Main",false),Rule(15));
        if(p.State=="IMPORTED")
        {
            main.Children.Add(Text("导入文件",13,strong:true));main.Children.Add(Text(data.Summary.Text("source"),12,"Sub").Gap(6));
            main.Children.Add(Text("外部版图仅供浏览，不带 RTL 证明。",12,"Warm").Gap(10));
        }
        else
        {
            main.Children.Add(Text("验证状态",13,strong:true).Gap(0,7));
            if(p.IsBurn)
            {
                main.Children.Add(Pair("机器字",Fmt(data.Summary.List("changed_words").Count()," 个变化")));
                main.Children.Add(Pair("掩模位",Fmt(data.Summary.Int("changed_bits"))));
                main.Children.Add(Pair("烧录",Pretty(p.State),Tone(p.State),false));
            }
            else if(data.IsDevice)
            {
                foreach(var (title,state) in new[]{("LVS",data.Summary.Text("lvs")),("RedProof",data.Summary.Text("logic")),
                        ("GT 预检",data.Timing.Text("gt")),("世界实测",data.GameStatus)})
                    main.Children.Add(Pair(title,Pretty(state),Tone(state),false));
            }
            else
            {
                string formal=data.Summary.Get("formal").Text("status");
                foreach(var (title,state) in new[]{("DRC",data.Summary.Text("drc")),("LVS",data.Summary.Text("lvs")),
                                                ("逻辑等价",formal),("世界实测",data.Summary.Text("game"))})
                    main.Children.Add(Pair(title,Pretty(state),Tone(state),false));
            }
        }
        var block=data.Manifest.Int("block_entities");
        if(data.Files.Count>0)
        {
            main.Children.Add(Rule(15));main.Children.Add(Text("实现文件",13,strong:true).Gap(bottom:7));
            foreach(var f in data.Files)
            {
                var a=AsyncButton("",()=>SaveOutput(f),"FlatButton","用系统另存为对话框保存 "+f.Name);
                a.HorizontalContentAlignment=HorizontalAlignment.Stretch;
                a.Padding=new Thickness(1,5,3,5);
                var title=f.Kind switch {"parts"=>$"分片 · {f.Count}","litematic"=>"投影","nbt"=>"NBT","datapack"=>"拼装包","guide"=>"施工指引","world"=>"世界",_=>f.Title};
                a.Content=Split(Text(title,12.5,f.Kind=="litematic"?"Accent":"Main"),
                                Horizontal(Text(f.Size,11.5,"Sub",true,wrap:false),Icon("\uE74E","Sub",12).Gap(left:9)));
                main.Children.Add(a);
            }
            if(block>0)main.Children.Add(Text($"含 {block:N0} 个方块实体",11.5,"Sub").Gap(8));
        }
        if(p.IsOpenBoard || p.IsBurn)
        {
            main.Children.Add(Rule(12));
            main.Children.Add(AsyncButton("打开实体 ROM 烧录器",()=>Navigate("Flash")));
        }
        if(p.State!="IMPORTED" && File.Exists(Path.Combine(p.Folder,"physical.json")))
            main.Children.Add(AsyncButton(data.IsHex?"信号强度仿真":data.IsEvents?"时钟与输入仿真":"拨杆仿真",()=>Navigate("Sim"),"PrimaryButton").Gap(9));
        main.Children.Add(AsyncButton("材料与区块",()=>Navigate("Materials")).Gap(6));
        if(File.Exists(p.Layout))main.Children.Add(AsyncButton("分层施工图",()=>Navigate("Layers")).Gap(6));
        var panel=Box(Scroll(main.Gap(17,16,16,16)),0,false,"Panel",0);
        panel.BorderThickness=new Thickness(1,0,0,0);return panel;
    }

    private FrameworkElement ExportPage(DesignData data)
    {
        var p=data.Project;
        var panel=Column(Bar("导出版图",p.Title+"    /    "+data.Size+"    /    "+Fmt(data.Count," 个方块")));
        var list=new StackPanel().Gap(0,0,21,21);
        if(data.Files.Count==0)
        {
            if(p.State=="IMPORTED")list.Children.Add(Box(Text("当前打开的是只读外部文件，没有可信的导出清单。",14,"Warm")));
            else list.Children.Add(Box(Column(Text("该工程尚未生成投影",15,strong:true),
               Text("直接读取现有版图，保留原有综合与布线结果。",13,"Sub").Gap(8),
               AsyncButton("从已有工程生成投影与 NBT",()=>ExportAssets(data),"PrimaryButton").Gap(12))));
        }
        else
        {
            foreach(var file in data.Files)
            {
                string detail=file.Kind switch{
                    "litematic"=>"Litematica 整机投影，保留引脚与蓝图相对原点。",
                    "nbt"=>"完整的 Java 结构模板，包含朝向、方块属性和比较器输出。",
                    "parts"=>$"{file.Count} 个非空分片，每轴不超过 48 格。拼接偏移见 placements.csv。",
                    "datapack"=>"放入世界 datapacks 目录，加载区块后在最低角执行 "+data.Manifest.Get("files").Get("datapack").Text("command")+"。",
                    "guide"=>"包含区块加载命令、引脚世界坐标、建议站位与生存原料估算。",
                    _=>"Java 26.4 独立存档，建议解压到新的存档目录。"
                };
                var text=Column(Text(file.Title,15,strong:true),Text(detail,12.5,"Sub").Gap(5,6),
                    Text($"{file.Name}   ·   {file.Size}",12,"Sub",mono:true));
                var save=AsyncButton("另存为…",()=>SaveOutput(file),file.Kind=="litematic"?"PrimaryButton":"BaseButton",file.Sha256);
                save.MinWidth=104;save.VerticalAlignment=VerticalAlignment.Center;
                list.Children.Add(Box(Split(text,save,gap:18),16).Gap(bottom:9));
            }
            string mode=data.Manifest.Text("state") switch{
                "parked-layout"=>"由电路计算的停钟态","parked-world"=>"实机读回的停钟态","construction"=>"施工态，首次使用请按接线说明复位",_=>"无初态记录"
            };
            string version=data.Manifest.Get("target").Text("java","26.4");
            list.Children.Add(Text($"Java {version}    ·    初态    {mode}    ·    导入时保持原朝向，使用完整空白区。",12,"Sub").Gap(7,9));
            var actions=new WrapPanel();
            if(File.Exists(p.Layout))actions.Children.Add(AsyncButton("分层施工图",()=>Navigate("Layers")).Gap(4,4,0,8));
            if(!p.IsBurn || MasterFor(p)!=null)
                actions.Children.Add(AsyncButton("验证文件与方块",()=>VerifyOutputs(data)).Gap(4,4,0,8));
            actions.Children.Add(Button("打开输出目录",()=>RevealPath(Path.Combine(p.Folder,"exports"))).Gap(4,4,0,8));
            if(p.CanRelease||p.State=="EXPORTED")
                actions.Children.Add(AsyncButton(p.IsBurn?"补充世界副本":"实机验收并生成世界",()=>World(data)).Gap(4,4,0,8));
            if(p.IsOpenBoard || p.IsBurn)actions.Children.Add(AsyncButton("实体 ROM 烧录",()=>Navigate("Flash")).Gap(4,4,0,8));
            list.Children.Add(actions);
            if(!p.IsBurn&&p.State!="IMPORTED")list.Children.Add(ExportVariantOptions(data).Gap(16));
            var ports=data.Manifest.Get("ports");
            if(ports.Get("run").ValueKind==JsonValueKind.Array)
                list.Children.Add(Text("RUN 位于版图最小角 + ("+ports.Coordinates("run")+")。分片放置可能触发更新，施工时请关闭时钟。",12,"Warm").Gap(15));
        }
        panel.Children.Add(list);
        return Scroll(panel.Gap(0,24));
    }

    private FrameworkElement ProofPage(DesignData d)
    {
        var p=d.Project;
        var header=Bar("签核与红石时序",p.Top+"    ·    "+p.GroupHint);
        var checks=Column();var routes=Column();
        StackPanel Section(string title,string icon="proof",bool right=false)
        {
            var titleBar=Horizontal(BlockArt.Icon(icon,26).Gap(right:9),Text(title,16,strong:true));
            var section=Column(titleBar.Gap(bottom:8));
            (right?routes:checks).Children.Add(Box(section).Gap(0,12));
            return section;
        }
        static string Value(JsonElement source,string field,string unit)=>
            source.Get(field).ValueKind==JsonValueKind.Number ? source.Int(field).ToString("N0")+" "+unit : "—";
        if(p.IsBurn)
        {
            var section=Section("ROM 副本","rom");
            section.Children.Add(Pair("来源",d.Summary.Text("file")));
            section.Children.Add(Pair("变化字数",d.Summary.List("changed_words").Count().ToString()));
            section.Children.Add(Pair("变化位置",d.Summary.Int("changed_bits").ToString()));
            section.Children.Add(Pair("程序火把",d.Summary.Int("mask_torches").ToString()));
            section.Children.Add(Pair("验证范围",Pretty(p.State),Tone(p.State),false));
            section.Children.Add(Text("固件摘要",12,"Sub").Gap(12));
            section.Children.Add(Text(d.Summary.Text("program_sha256"),12,"Main",true));
        }
        else if(p.State=="IMPORTED")
        {
            var section=Section("外部结构");
            section.Children.Add(Pair("文件",d.Summary.Text("source")));
            section.Children.Add(Pair("方块实体",d.Summary.Int("block_entities").ToString()));
            section.Children.Add(Text("外部文件未做逻辑等价证明。",13,"Warm"));
        }
        else if(d.IsDevice)
        {
            var forecast=d.Report.Get("predicted");
            var game=d.Report.Get("game");
            var measured=d.Report.Get("activity");
            var gate=Section("版图与逻辑");
            gate.Children.Add(Pair("设计",d.Kind,"Main",false));
            foreach(var (name,status) in new[]{("方块连通 LVS",d.Summary.Text("lvs")),
                        ("RedProof 等价",d.Summary.Text("logic")),("逐刻预检",d.Timing.Text("gt"))})
                gate.Children.Add(Pair(name,Pretty(status),Tone(status),false));
            gate.Children.Add(Pair("证明端点",Value(d.Summary,"checked_bits","位")));
            gate.Children.Add(Pair("占地 / 包围盒",Value(d.Report,"area","格²")+" / "+Value(d.Report,"volume","格³")));
            gate.Children.Add(Pair("内部探针",Value(d.Report,"probes","个")));
            gate.Children.Add(Text(d.IsHex
                ?"每个强度端口用 4 位表示 0–15。模拟锁存器另检查写入、关闭与保持。"
                :d.IsEvents?"将独立时钟的上升沿表示成事件输入，分别核对每个状态位的下一值。调整数据与推钟之间须等待稳定。"
                :"重放各硬宏的证明，并用原始子模块重建顶层等价检查。",12,"Sub").Gap(7));
            if(d.IsLink)
            {
                var reuse=d.Report.Get("incremental");
                var boundary=reuse.Get("boundary");
                var endpoints=Section("跨宏连线","rail");
                endpoints.Children.Add(Pair("复用方块",Value(reuse,"reused_blocks","个")));
                var linkPaths=forecast.List("links").ToArray();
                var selectedLink=Column();
                void ShowLink(JsonElement edge)
                {
                    selectedLink.Children.Clear();
                    if(edge.Get("delay_rt").ValueKind==JsonValueKind.Number)
                        selectedLink.Children.Add(Pair("所选线路延迟",Value(edge,"delay_rt","RT")));
                    foreach(var (key,title) in new[]{("driver","定位发送端"),("reader","定位接收端")})
                        if(edge.Coordinates(key) is {Length:>0} point)
                            selectedLink.Children.Add(AsyncButton(title,()=>Locate(point),"FlatButton").Gap(4));
                }
                if(linkPaths.Length>0)
                {
                    endpoints.Children.Add(Pair("复用硬宏",Value(reuse,"reused_masters","个")));
                    endpoints.Children.Add(Pair("模块间距",Value(boundary,"span","格")));
                    endpoints.Children.Add(Pair("最长传输延迟",Value(forecast,"link_delay_rt","RT")));
                    var selector=Pick(linkPaths.Select(edge=>edge.Coordinates("source",".")+" → "+edge.Coordinates("target",".")).ToArray());
                    selector.SelectionChanged+=(_,_)=>{if(selector.SelectedIndex>=0)ShowLink(linkPaths[selector.SelectedIndex]);};
                    endpoints.Children.Add(selector.Gap(7,5));ShowLink(linkPaths[0]);
                }
                else
                {
                    endpoints.Children.Add(Pair("连线",boundary.Text("send")+" → "+boundary.Text("receive")));
                    endpoints.Children.Add(Pair(boundary.Text("io")=="rail"?"动力铁轨链":"中继器链",Value(boundary,"span","格")));
                    endpoints.Children.Add(Pair("传输延迟",Value(forecast,"link_delay_rt","RT")));
                    endpoints.Children.Add(Pair("单拉杆定向转换",Value(forecast,"directed_transitions","次")));
                    endpoints.Children.Add(Pair("连线翻转",Value(forecast,"link_edges","次")));
                    ShowLink(boundary);
                }
                endpoints.Children.Add(selectedLink);
                endpoints.Children.Add(Text("每次只切换一个拉杆。信号稳定后再操作下一个。",12,"Warm").Gap(7));
            }
            if(d.IsEvents)
            {
                var domains=Section("独立时钟与写入窗口","clock");
                var clocks=d.Report.List("clocks").Select(v=>v.ToString()).ToArray();
                domains.Children.Add(Pair("时钟输入",clocks.Length==0?"电平锁存":string.Join(" / ",clocks)));
                domains.Children.Add(Pair("写窗校验",Pretty(forecast.Text("windows")),Tone(forecast.Text("windows")),false));
                domains.Children.Add(Pair("写入窗口",Value(forecast,"open_windows","次")));
                domains.Children.Add(Pair("禁止写入",Value(forecast,"inhibited_windows","次")));
                var resets=d.Report.Get("resets");
                if(resets.ValueKind==JsonValueKind.Object)
                    foreach(var reset in resets.EnumerateObject())
                        domains.Children.Add(Pair(reset.Name,reset.Value.ToString()=="0"?"异步复位 · 低有效":"异步复位 · 高有效"));
                var paths=d.Report.Get("domains");
                if(paths.ValueKind==JsonValueKind.Object)
                    foreach(var bit in paths.EnumerateObject())
                    {
                        var path=bit.Value;
                        var timing=path.Text("clock")==""?"电平锁存":
                            $"{path.Text("clock")}  ·  {path.Int("open_rt")}–{path.Int("close_rt")} RT";
                        domains.Children.Add(Pair(bit.Name,timing));
                    }
                foreach(var cross in d.Report.List("crossings").Where(q=>q.Get("cross_domain").ValueKind==JsonValueKind.True))
                    domains.Children.Add(Pair(cross.Text("source")+" → "+cross.Text("destination"),
                        "保持余量 "+Value(cross,"hold_slack_rt","RT")));
            }
            var timingCard=Section("传播与采样","repeater",true);
            timingCard.Children.Add(Pair("最坏传播延时",ClockUnits(2*d.Report.Int("delay_rt")),"Main",false));
            timingCard.Children.Add(Pair("采样等待",ClockUnits(d.SampleWait),"Main",false));
            timingCard.Children.Add(Pair("参考输入",Value(d.Report,"vectors","组")));
            timingCard.Children.Add(Pair("预测变化量",Value(forecast,"predicted_changes","次")));
            timingCard.Children.Add(Pair("预测单刻峰值",Value(forecast,"peak_changes_per_gt","次")));
            if(forecast.Get("warning_counts").Int("GLITCH")>0)
                timingCard.Children.Add(Pair("预测瞬态重复翻转",Value(forecast.Get("warning_counts"),"GLITCH","次"),"Warm"));
            timingCard.Children.Add(Text("1 RT 等于 2 GT。采样等待是手动切换输入的稳定时间。GT 模型统计的器件变化与游戏方块更新分开计数。",12,"Sub").Gap(8));
            var audit=Section("世界验收","chest",true);
            audit.Children.Add(Pair("目标版本","Java "+p.TargetJava));
            audit.Children.Add(Pair("实机重载",Pretty(d.GameStatus),Tone(d.GameStatus),false));
            if(p.State=="CLOSED")
            {
                int runs=game.List("runs").Count();
                audit.Children.Add(Pair("重载轮数 / 每轮采样",$"{runs} × {game.Int("vectors_per_run"):N0}"));
                audit.Children.Add(Pair("逐格回读",Value(game,"blocks_checked","个方块")));
                audit.Children.Add(Pair("强制加载",Value(game,"forced_chunks","个区块")));
                if(game.Get("cold_reload").ValueKind==JsonValueKind.True)
                    audit.Children.Add(Pair("断电保持复查","冷启动通过","Accent",false));
                audit.Children.Add(Pair("实测变化量",Value(measured,"changes","次")));
                audit.Children.Add(Pair("实测单刻峰值",Value(measured,"peak","次")));
                audit.Children.Add(Pair("邻居更新调用",Value(measured,"neighbor_calls","次")));
                audit.Children.Add(Text("活动统计取最后一轮独立重载。已验收的范围仅限这份世界和所列输入。",12,"Sub").Gap(8));
                audit.Children.Add(AsyncButton("重放证明并核对存档",()=>Run("重建证明并核对存档",["verify",p.Folder,"--rtl","--reprove"])).Gap(9));
            }
            else
            {
                var command=d.IsHex?"hex":d.IsEvents?"events":"link";
                audit.Children.Add(Text(p.State=="PENDING"?"验证记录不完整或与文件不一致，请重新复核。":
                    p.TargetJava=="26.4"?"目前只有离线证明。可在导出页生成隔离世界并实测。":
                    "此版本仅提供文件导出与离线验证。实机验收使用 Java 26.4。",12,"Warm").Gap(8));
                audit.Children.Add(AsyncButton("重新检查签核",()=>Run("复核版图签核",[command,"verify",p.Folder])).Gap(9));
            }
        }
        else
        {
            var gate=Section("版图与逻辑","proof");
            foreach(var (name,r) in new[]{("红石规则 DRC",d.Summary.Text("drc")),("方块连通 LVS",d.Summary.Text("lvs")),
                  ("逻辑等价 · "+d.Recipe.Text("proof_engine","RedProof"),d.Summary.Get("formal").Text("status")),
                  ("硬约束",d.Summary.Get("constraints").Text("status")),("世界实测",d.Summary.Text("game"))})
                gate.Children.Add(Pair(name,Pretty(r),Tone(r),false));
            gate.Children.Add(Pair("证明端点",Fmt(d.Summary.Get("formal").Int("checked_bits"))));
            gate.Children.Add(Pair("占地 / 包围盒",Fmt(d.Summary.Int("area")," 格²")+" / "+Fmt(d.Summary.Int("volume")," 格³")));
            gate.Children.Add(Pair("映射器 / 目标",d.Recipe.Get("physical").Text("mapper","—")+" / "+d.Recipe.Get("physical").Text("objective","—")));
            var latency=d.Summary.Get("pipeline");
            if(latency.Text("status")=="PROVED")
            {
                var pipeline=Section("流水线与拍数证明","clock");
                if(latency.Text("scope")=="inductive_register_correspondence")
                {
                    long extra=latency.Int("extra_cycles");
                    pipeline.Children.Add(Pair("新增输出延迟",extra+" 拍"));
                    if(extra>0)
                    {
                        pipeline.Children.Add(Pair("采样时刻","上升沿前的稳定值","Main",false));
                        pipeline.Children.Add(Pair("首个有效输出",$"第 {latency.Int("first_valid_edge",extra)} 个上升沿后"));
                        pipeline.Children.Add(Text("每拍先读取沿前输出，再更新状态。若读写同一地址，采样值来自写入前。",12,"Sub").Gap(8));
                    }
                    else pipeline.Children.Add(Pair("输出时序","保持原有拍数","Accent",false));
                    pipeline.Children.Add(Pair("输出与下一状态",Fmt(latency.Int("checked_bits")," 位")));
                }
                else
                {
                    pipeline.Children.Add(Pair("原设计 / 新版图",$"{latency.Int("source_cycles")} 拍 / {latency.Int("physical_cycles")} 拍"));
                    pipeline.Children.Add(Pair("首个有效输出",$"第 {latency.Int("physical_cycles")} 个上升沿后"));
                    pipeline.Children.Add(Pair("对齐输出",Fmt(latency.Int("checked_bits")," 位")));
                    pipeline.Children.Add(Text("已独立检查每拍输入可变时的固定延迟等价性。启动后请忽略未填满时的输出。",12,"Sub").Gap(8));
                }
            }
            var reuse=d.Summary.Get("incremental");
            if(reuse.Int("reused_instances")>0)
            {
                var macros=Section("增量编译","rom");
                macros.Children.Add(Pair("复用硬宏",Fmt(reuse.Int("reused_masters")," 种")));
                macros.Children.Add(Pair("固定实例",Fmt(reuse.Int("reused_instances")," 个")));
                macros.Children.Add(Pair("保留原位的方块",Fmt(reuse.Int("reused_blocks")," 个")));
                macros.Children.Add(Text("已核对原位引脚、禁布区和时序信息，重放宏证明并验证新顶层。",12,"Sub").Gap(8));
            }
            var signal=Section("方块与信号传递","repeater");
            signal.Children.Add(Pair("版图内方块",Fmt(d.Count," 个")));
            signal.Children.Add(Pair("提取的有源器件",Value(d.Report,"devices","个")));
            if(d.Report.Get("max_dust").ValueKind==JsonValueKind.Number)
                signal.Children.Add(Pair("最长连续红石粉",Value(d.Report,"max_dust","格")));
            signal.Children.Add(Pair("板钟接收端",Value(d.Timing,"clock_sinks","个")));
            signal.Children.Add(Pair("静态时钟偏差",Value(d.Timing,"static_sink_skew_gt","GT")));
            signal.Children.Add(Pair("采样保护时间",Value(d.Timing,"sample_guard_gt","GT")));
            signal.Children.Add(Text("稳定时间由实际器件延迟和连通关系计算。方块更新的先后顺序、毛刺和读档行为由世界实测检查。",12,"Sub").Gap(8));
            var time=Section("红石时序","clock",true);
            time.Children.Add(Pair("最坏传播延时",ClockUnits(2*d.Report.Int("delay_rt")),"Main",false));
            time.Children.Add(Pair("板钟周期",ClockUnits(d.Period),"Main",false));
            if(ClockMetric(d,"nominal_hz") is double nominal)
            {
                time.Children.Add(Pair(ClockBasis(d)+" · 标称",$"{nominal:0.######} Hz"));
                if(ClockMetric(d,"relative_cost") is double relative)
                    time.Children.Add(Pair("每拍相对更新代价",relative.ToString("N2")));
                if(ClockMetric(d,"estimated_hz") is double estimate)
                    time.Children.Add(Pair("参考模型估算",$"{estimate:0.######} Hz"));
                time.Children.Add(Pair("本机满载实测",ClockMetric(d,"measured_hz") is double hz?$"{hz:0.######} Hz":"—"));
            }
            time.Children.Add(Pair("采样等待",ClockUnits(d.Timing.Int("sample_gt")),"Main",false));
            time.Children.Add(Pair("反馈建立余量",Value(d.Timing,"feedback_setup_slack_rt","RT")));
            time.Children.Add(Pair("最小保持",Value(d.Timing,"min_feedback_hold_rt","RT")));
            if(d.Clock.Get("skew_gt").ValueKind==JsonValueKind.Number)
                time.Children.Add(Pair("实测时钟偏差",d.Clock.Int("skew_gt")+" GT"));
            time.Children.Add(Text("1 红石刻 (RT) = 2 游戏刻 (GT)。"+(d.Period>0?$"按每秒 20 GT，每个板钟周期约 {d.Period/20d:0.##} 秒。":""),12,"Sub").Gap(8));
            if(p.Top=="vex_snake")
            {
                var rom=Section("RV32I 取指与输入输出","rom");
                var socket=d.Summary.Get("program_rom").Get("socket");
                rom.Children.Add(Pair("开放指令口",Pretty(socket.Text("status")),Tone(socket.Text("status")),false));
                rom.Children.Add(Pair("有效 ROM 数据",Fmt(d.Summary.Get("program_rom").Int("read_bits")," bit")));
                rom.Children.Add(Pair("物理取指观测",Fmt(d.Clock.Get("program_rom").Int("samples")," 拍")));
                rom.Children.Add(Text("0x100  读蛇头坐标     0x104  读方向增量     0x108  写新位置     0x10C  初始化",13,"Accent",true).Gap(top:7));
            }
            var core=d.Report.Get("core");
            var activity=core.Get("activity");
            var measured=d.Report.Get("activity");
            if(core.Get("chunk_fit").Int("after")>0 || measured.Int("tests")>0)
            {
                var load=Section("区块与更新负载","chest");
                var chunks=core.Get("chunk_fit");
                if(chunks.Int("after")>0)
                    load.Children.Add(Pair("平移前后占用区块",$"{chunks.Int("before"):N0} → {chunks.Int("after"):N0}"));
                var distribution=core.Get("distribution");
                if(distribution.Int("initial_peak")>0)
                    load.Children.Add(Pair("单层最大负载",$"{distribution.Int("initial_peak")} → {distribution.Int("final_peak")}"));
                if(activity.Int("edges")>0)
                    load.Children.Add(Pair($"估算翻转距离 · {activity.Int("edges")} 拍",
                        $"{activity.Get("before").Int("switched_steps"):N0} → {activity.Get("after").Int("switched_steps"):N0}"));
                if(measured.Int("tests")>0)
                {
                    load.Children.Add(Pair("读档实测输入组数",Fmt(measured.Int("tests"))));
                    load.Children.Add(Pair("单刻方块变化峰值",measured.Int("peak").ToString("N0")));
                    load.Children.Add(Pair("总邻居更新调用",measured.Int("neighbor_calls").ToString("N0")));
                }
                load.Children.Add(Text("翻转距离用于布线估算。实测统计取自重新载入的独立世界，耗时随电脑负载变化。",12,"Sub").Gap(7));
            }
            var witness=JsonFiles.Read(Path.Combine(p.Folder,"formal","counterexample.json"));
            var cone=witness.List("trace").Select(v=>v.Get("position")).Where(v=>v.ValueKind==JsonValueKind.Array).ToArray();
            if(cone.Length>0)
            {
                var debug=Section("等价反例","proof",true);
                foreach(var mismatch in witness.List("mismatches").Take(10))
                    debug.Children.Add(Text($"{mismatch.Text("name")}  ·  RTL {mismatch.Int("rtl")}   方块 {mismatch.Int("physical")}",13,"Error"));
                debug.Children.Add(AsyncButton("高亮反例输入锥",()=>HighlightPath(cone,"反例")).Gap(8));
            }
            if(d.Report.List("critical_path").Any())
            {
                var points=d.Report.List("critical_path").Where(v=>v.ValueKind==JsonValueKind.Array&&v.GetArrayLength()>=3).ToArray();
                var critical=Section("最长传播路径","dust",true);
                critical.Children.Add(Text($"{points.Length:N0} 个接触点    ·    双击任一行，在三维版图定位",12,"Sub").Gap(bottom:10));
                var pathList=new ListBox{MaxHeight=319,BorderThickness=new Thickness(0),Background=Brush("Canvas"),
                    ItemContainerStyle=Ui.Style("RailItem")};
                ScrollViewer.SetHorizontalScrollBarVisibility(pathList,ScrollBarVisibility.Disabled);
                for(int i=0;i<points.Length;i++)
                {
                    string xyz=string.Join(", ",points[i].EnumerateArray().Take(3));
                    string raw=points[i].GetArrayLength()>3?points[i][3].ToString():"";
                    var mat=MaterialCountFor(raw);
                    var point=Split(Horizontal(Fixed(Text($"{i+1:00}",12,"Low",true),34),
                        BlockArt.Icon(mat.Sprite,23).Gap(right:9),Text(mat.Label,13,wrap:false)),
                        Text(xyz,13,"Warm",true));
                    point.Tag=xyz;point.ToolTip=raw+"  ·  "+xyz;pathList.Items.Add(point);
                }
                pathList.MouseDoubleClick+=async(_,_)=>{if(pathList.SelectedItem is Grid{Tag:string point})await Safe(()=>Locate(point));};
                critical.Children.Add(AsyncButton("在版图高亮整条路径",()=>HighlightPath(points,"路径")).Gap(bottom:8));
                critical.Children.Add(pathList);
            }
            var test=Section("验证范围","file");
            test.Children.Add(Text("布线从实际方块重新提取。单时钟逻辑证明比较输出和下一状态。游戏测试单独覆盖红石更新顺序、初态、存盘和重载。",13,"Sub"));
            test.Children.Add(Pair("实机采样总数",Fmt(d.Summary.Int("sampled_vectors"))));
            test.Children.Add(Pair("自动上升沿",Fmt(d.Clock.Int("edges"))));
            if(p.State=="CLOSED")test.Children.Add(AsyncButton("从 RTL 重新验证工程",()=>Run("重建证明并核对存档",["verify",p.Folder,"--rtl"])).Gap(9));
            else if(p.State=="LAYOUT_PROVED")test.Children.Add(AsyncButton("重新检查签核",()=>Run("复核版图签核",["signoff",p.Folder,"--reprove"])).Gap(9));
        }
        FrameworkElement content=routes.Children.Count==0 ? checks : Even(checks.Gap(right:7),routes.Gap(left:7));
        return Rows(Scroll(content.Gap(0,10,20,20)),header);
    }

    private FrameworkElement PinsPage(DesignData info)
    {
        var pins=info.Pins.List("pins").ToList();
        if(pins.Count==0 && info.Manifest.Get("ports").ValueKind==JsonValueKind.Object)
        {
            var ports=info.Manifest.Get("ports");
            var low=info.Manifest.List("low").Select(v=>v.GetInt32()).ToArray();
            void Add(string name,string kind,JsonElement pos)
            {
                if(pos.ValueKind!=JsonValueKind.Array || pos.GetArrayLength()!=3 || low.Length!=3)return;
                var contact=pos.EnumerateArray().Select((v,i)=>v.GetInt32()+low[i]).ToArray();
                pins.Add(JsonSerializer.SerializeToElement(new{name,kind,contact}));
            }
            foreach (var portGroup in new[]{"inputs","outputs"})
                if(ports.Get(portGroup).ValueKind==JsonValueKind.Object)
                    foreach (var kv in ports.Get(portGroup).EnumerateObject())
                        Add(kv.Name,kv.Name=="clk"?"clock":portGroup=="inputs"?"input":"output",kv.Value);
            Add("RUN","run",ports.Get("run"));
        }
        if(pins.Count==0)return Empty("没有物理端口记录","外部投影缺少与 RTL 对应的引脚名称，可在版图中直接点选方块。");
        var query=Input();query.MinWidth=190;query.VerticalAlignment=VerticalAlignment.Center;query.ToolTip="按名称、坐标或方向过滤";
        var side=Pick(["全部类型","输入","输出","时钟和 RUN"]);side.Width=121;side.VerticalAlignment=VerticalAlignment.Center;
        var rows=new ListBox{Background=Brush("Canvas"),BorderThickness=new Thickness(0),ItemContainerStyle=Ui.Style("RailItem")};
        var data=pins.Select(p=>(Name:p.Text("name"),Kind:p.Text("kind"),Position:p.Coordinates("contact"),Side:p.Text("facing","—"),
                                     Material:p.Text("material","—"))).ToList();
        void FilterRows()
        {
            rows.Items.Clear();
            foreach(var pin in data)
            {
                if(side.SelectedIndex==1&&pin.Kind!="input"||side.SelectedIndex==2&&pin.Kind!="output"
                    ||side.SelectedIndex==3&&pin.Kind is not("clock" or "run"))continue;
                var label=PinClass(pin.Kind);
                if(info.IsHex)label=pin.Kind=="output"?"强度输出":info.Report.Get("inputs").Int(pin.Name)==4?"强度输入":"逻辑输入";
                var reset=info.Report.Get("resets").Get(pin.Name);
                if(reset.ValueKind==JsonValueKind.Number)label=reset.ToString()=="0"?"低有效复位":"高有效复位";
                var heading=pin.Side switch {"west"=>"西 −X","east"=>"东 +X","north"=>"北 −Z","south"=>"南 +Z",
                    "up"=>"上 +Y","down"=>"下 −Y",""=>"—",_=>pin.Side};
                var material=MaterialCountFor(pin.Material).Label;
                if(!(pin.Name+" "+pin.Position+" "+label+" "+pin.Material+" "+material+" "+heading+" "+pin.Side).Contains(query.Text.Trim(),StringComparison.OrdinalIgnoreCase))continue;
                string search=info.Project.IsBurn ? Relative(pin.Position,info) : pin.Position;
                var row=Split(Horizontal(Fixed(Text(pin.Name,13,"Main",true,wrap:false),176),
                                        Fixed(Text(label,12,pin.Kind=="output"?"Warm":"Accent"),100),
                                        Fixed(Text(pin.Position,13,"Main",true),165),Text(heading+"   "+material,12,"Sub")),
                              AsyncButton("定位",()=>Locate(search),"FlatButton"));
                row.Tag=search;
                rows.Items.Add(row);
            }
        }
        rows.MouseDoubleClick+=async(_,_)=>{if(rows.SelectedItem is Grid{Tag:string pt})await Safe(()=>Locate(pt));};
        query.TextChanged+=(_,_)=>FilterRows();side.SelectionChanged+=(_,_)=>FilterRows();
        FilterRows();
        var head=Column(Bar("实体引脚",$"{data.Count} 个触点    ·    双击定位到方块",query.Gap(right:8),side),
            Box(Horizontal(Fixed(Text("端口",12,"Sub"),176),Fixed(Text("类型",12,"Sub"),100),
                           Fixed(Text("世界坐标  X, Y, Z",12,"Sub"),165),Text("朝向与材料",12,"Sub")),10).Gap(0,5,18,18));
        return Rows(rows.Gap(0,10,18,18),head);
    }
    private static T Fixed<T>(T element,double width) where T:FrameworkElement {element.Width=width;return element;}
    private static string Relative(string point,DesignData info)
    {
        var parts=point.Split(',').Select(int.Parse);
        return string.Join(",",parts.Zip(info.Manifest.List("low"),(v,q)=>v-q.GetInt32()));
    }

    private FrameworkElement LibraryPage()
    {
        var root=Column(Bar("设计模板","RTL 模板会打开副本，强度电路和硬宏连接可直接生成版图。"));
        AddDeviceTemplates(root);
        var files=new List<(string group,string path)>();
        foreach(var (group,folder) in new[]{("入门电路",""),("时序控制","clocked"),("硬宏模块","links"),("常用外设","peripherals"),("处理器","processor"),
                 ("存储宏","macros/rtl"),("只读存储","memory/rom"),("随机存储","memory/sram"),("参考设计","reference")})
        {
            string dir=Path.Combine(_env.Samples,folder);
            if(!Directory.Exists(dir))continue;
            foreach(string f in Directory.EnumerateFiles(dir,"*.sv").OrderBy(x=>x))
                if(!Path.GetFileName(f).StartsWith("tb",StringComparison.OrdinalIgnoreCase) &&
                   !Path.GetFileName(f).StartsWith("bench",StringComparison.OrdinalIgnoreCase))files.Add((group,f));
        }
        foreach(var group in files.GroupBy(x=>x.group))
        {
            root.Children.Add(Text(group.Key,14,strong:true).Gap(15,7,21));
            var wrap=new WrapPanel().Gap(0,3,20,15);
            foreach(var item in group)
            {
                string top=Path.GetFileNameWithoutExtension(item.path);
                var btn=AsyncButton(top,async()=>{
                    if(!DiscardRtl())return;
                    await LoadRtl([item.path],false);
                },"BaseButton",item.path);
                btn.FontFamily=Token<System.Windows.Media.FontFamily>("MonoUI");
                btn.HorizontalContentAlignment=HorizontalAlignment.Left;
                btn.MinWidth=167;btn.Margin=new Thickness(0,0,7,7);
                wrap.Children.Add(btn);
            }
            root.Children.Add(wrap);
        }
        string demo=_env.FrozenBoard;
        if(!File.Exists(Path.Combine(demo,"layout.json")))demo=Path.Combine(_env.Home,"build","snake","release");
        if(File.Exists(Path.Combine(demo,"layout.json")))
        {
            root.Children.Add(Text("系统级参考工程",15,strong:true).Gap(21,8,21));
            root.Children.Add(Box(Split(Column(Text("VexRiscv  ·  CPU 贪吃蛇演示板",15,strong:true),
                Text("查看三份 RTL、取指总线、实体 ROM 和 256 盏红石灯的布线。大型工程需较长加载时间。",12,"Sub").Gap(6)),
                AsyncButton("查看 CPU 版图",()=>OpenPathAsync(demo)),gap:18)).Gap(0,16,20,20));
        }
        return Scroll(root.Gap(0,14));
    }

    private FrameworkElement SettingsPage()
    {
        var page=Column(Bar("工作区与设置","MineChip   ·   Windows x64   ·   本机离线编译"));
        var change=AsyncButton("更换工作区…",async()=>{
            if(_active!=null)throw new InvalidOperationException("请等待当前工作完成。");
            var d=new OpenFolderDialog{Title="选择工作区"};
            if(d.ShowDialog(this)!=true)return;
            if(!DiscardRtl())return;
            _env=_env.ChangeWorkspace(d.FolderName);_rtl.Reset("",[]);DetachProject();
            WorkspaceName.Text=new DirectoryInfo(_env.Home).Name;WorkspaceName.ToolTip=_env.Home;
            _env.SaveSettings(null,ActualWidth,ActualHeight,WindowState==WindowState.Maximized);
            await ReloadList();await Navigate("Settings");
        });
        var home=Column(Text("本地工作区",16,strong:true),Text(_env.Home,13,"Accent",true).Gap(7,8),
                 Text("新工程写入 build / desktop-projects，每次编译与烧录会分配独立目录。",12,"Sub"),
                 Horizontal(change,Button("显示文件夹",()=>{Directory.CreateDirectory(_env.Home);RevealPath(_env.Home);},"FlatButton").Gap(left:8)).Gap(13));
        page.Children.Add(Box(home).Gap(0,13,20,20));
        var env=Column(Text("本机引擎",16,strong:true),Pair("编译后端",_env.CanCompile?"已连接":"未找到",_env.CanCompile?"Accent":"Error",false),
            Pair("运行方式",_env.Packaged?"随附 Python 与原生布线器":"源码工作区", "Main",false),
            Text(_env.Python,12,"Sub",true).Gap(4,10),
            Text("默认离线完成综合、布线、证明和投影导出。游戏验收另需 Minecraft Java 26.4、JDK 和本机实验实例。",13,"Sub"),
            Horizontal(AsyncButton("检查环境",()=>Run("环境检查",["doctor","--native"])),
                 AsyncButton("配置游戏实例",()=>Run("识别本地游戏环境",["prepare"])).Gap(left:7)).Gap(12));
        page.Children.Add(Box(env).Gap(0,13,20,20));
        var help=Column(Text("快捷键",16,strong:true).Gap(bottom:9));
        foreach(var (k,t) in new[]{("Ctrl + N / O","新建 / 打开 RTL、工程或版图"),("Ctrl + S","保存当前源文件"),
            ("Ctrl + Alt + S","保存工程快照"),("Ctrl + Enter","编译 RTL 或检查汇编"),("Ctrl + F","查找代码或定位版图"),("Ctrl + B / J","折叠侧栏 / 查看任务输出"),("F5","刷新工程")})
            help.Children.Add(Pair(t,k));
        page.Children.Add(Box(help).Gap(0,17,20,20));
        return Scroll(page);
    }
}
