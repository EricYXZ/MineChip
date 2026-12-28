using System.Globalization;
using System.IO;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using Microsoft.Win32;
using MineChip.Desktop.Services;
using static MineChip.Desktop.Views.Ui;

namespace MineChip.Desktop.Views;

/// <summary>Only switches understood by the local MineChip HDL and RedProof flow.</summary>
internal sealed class RtlOptions : Grid
{
    private sealed record Field(int Page, string Label, Control Editor, string Initial,
        string[]? Keys = null, int? Min = null, int Max = int.MaxValue);

    private readonly Dictionary<string,Field> _fields = new(StringComparer.Ordinal);
    private readonly StackPanel[] _pages = [new(),new(),new(),new()];
    private readonly List<Button> _tabs = [];
    private readonly ScrollViewer _scroll;
    private readonly Button _trace;
    private string? _tracePath;
    internal byte[]? TraceContent {get;private set;}
    internal void LoadTrace(string name,byte[]? bytes)
    {
        Set("--trace",name);TraceContent=bytes;
        if(bytes!=null)_trace.ToolTip="内嵌 CSV · "+name;
    }

    internal RtlOptions()
    {
        var tabs = new UniformGrid { Rows=1, Columns=_pages.Length };
        foreach(var title in new[]{"综合","布线","约束","激励"})
        {
            int page = _tabs.Count;
            var tab = Button(title,()=>ShowPage(page));
            tab.Padding = new Thickness(3,4,3,4);
            tab.Margin = new Thickness(1,0,1,0);
            _tabs.Add(tab);
            tabs.Children.Add(tab);
        }
        var pages = new Grid();
        foreach(var panel in _pages)pages.Children.Add(panel);
        _scroll = Scroll(pages.Gap(2,12,2,7));
        Children.Add(Rows(_scroll,tabs.Gap(1,7,1,5)));

        Choice(0,"--objective","优化目标","根据实测占地、体积、方块数、活动器件和红石延迟给候选版图排序。",
            ("balanced","均衡"),("compact","紧凑"),("quiet","低更新量"),("speed","短延迟"),("throughput","高吞吐率"));
        Choice(0,"--effort","搜索力度","提高搜索力度会尝试更多映射和放置方案。",
            ("normal","标准"),("fast","快速"),("high","精细"));
        Choice(0,"--target-version","导出版本","仅影响投影和 NBT。1.20.4 不支持铜灯，实机验收使用 26.4。",
            ("26.4","Java 26.4"),("1.21.4","Java 1.21.4"),("1.21.1","Java 1.21.1"),("1.20.4","Java 1.20.4"));
        Choice(0,"--macro","电路类型","自动识别组合逻辑、寄存器、ROM、SRAM 和存储阵列。",
            ("auto","自动推断"),("logic","红石逻辑"),("rom","只读 ROM"),("sram","SRAM"),
            ("chip","混合存储宏"),("inferred","推断阵列"));
        Choice(0,"--pipeline-stages","流水线","仅适用于各路径拍数相同的前馈电路。重定时保持原拍数，自动模式比较实际布线，指定级数会改变输出拍数。",
            new (string Key,string Caption)[]{("","关闭"),("retime","等拍重定时"),("auto","按布线自动选择")}
                .Concat(Enumerable.Range(1,16).Select(n=>(n.ToString(CultureInfo.InvariantCulture),$"{n} 级"))).ToArray());
        Choice(0,"--mapper","红石映射","选择 MineChip 原生逻辑分解算法。后端会将网表映射为可放置的红石单元。",
            ("auto","自动"),("compound","原生复合单元"),("bulb","铜灯触发器"),("select","结构筛选"),("refine","局部优化"),("cut4d","Cut 4D"),("factor","因式分解"),
            ("cut4","Cut 4"),("cut3","Cut 3"),("cut2","Cut 2"),("binary","二输入"),("sop","与或式"),("parity","奇偶校验"),
            ("refine-1","局部优化 1"),("refine-2","局部优化 2"),("select-parity","筛选 · 奇偶"),
            ("select-guard","筛选 · 条件"),("select-outer","筛选 · 外层"),("select-unate","筛选 · 单调"),
            ("select-kernel","筛选 · 核"),("select-kernel-care","筛选 · 有效核"),("select-cut","筛选 · Cut"),
            ("select-binary","筛选 · 二输入"),("select-exclusive","筛选 · 互斥"),("select-sop","筛选 · 与或"),
            ("select-factor","筛选 · 分解"),("select-dual","筛选 · 对偶"));
        Choice(0,"--adder","加法器","设置 RTL 加法运算的进位结构。",
            ("auto","自动"),("ripple","串行进位"),("prefix","前缀进位"),("kogge-stone","Kogge-Stone"),("brent-kung","Brent-Kung"));
        Choice(0,"--case-style","case 分支","选择 case 分支的逻辑展开方式。并行展开后仍进行等价验证。",
            ("priority","按优先级"),("parallel","并行"));
        TextField(0,"-P","顶层参数","WIDTH=4 DEPTH=0x10，多个参数用空格分隔。");
        TextField(0,"-D","预处理宏","例如 DEBUG WIDTH=8，多个宏用空格分隔。");
        TextField(0,"-I","头文件目录","自动搜索源文件所在目录。额外目录使用完整路径，多个目录用分号分隔。",browse:ChooseInclude);
        Hint(0,"参数示例  WIDTH=4 DEPTH=16");

        TextField(1,"--pdk","工艺文件","可选的 Weave 工艺 JSON。留空使用内置工艺。",browse:()=>ChooseJson("--pdk","选择 Weave 工艺"));
        TextField(1,"--cell","固定单元","接入经过校验的物理单元 JSON。仅适用于匹配的独立组合模块。",browse:()=>ChooseJson("--cell","选择物理单元"));
        TextField(1,"--library","存储宏库","选择存储器规格清单、library.json 或单个主单元的 manifest.json。",browse:()=>ChooseJson("--library","选择存储宏清单"));
        TextField(1,"--reuse-macros","复用存储宏","选择已签核的工程目录，保留相同存储宏的引脚、坐标和证明。留空重新布局。",browse:ChooseParent);
        Check(1,"--clock-gating","单比特写入门控","用于单比特 DFFE 或 TFFE。每次只在写入有效时给铜灯送一个脉冲，使用外部时钟。");
        Choice(1,"--topology","布局拓扑","矩阵或折叠网格。指定网格尺寸时将采用网格布局。",
            ("auto","自动"),("matrix","矩阵"),("grid","折叠网格"));
        Choice(1,"--router","布线器","在红石网格上搜索无碰撞连线，可继续压缩已有合法网格。",
            ("adaptive","自适应"),("classic","经典"),("continuation","连续压缩"));
        Choice(1,"--return-path","垂直回送","侦测器列或墙柱回传。关键路径模式仅适用于折叠寄存器网格。",
            ("auto","自动"),("column","侦测器列"),("wall","墙柱"),("critical","关键路径墙柱"));
        Choice(1,"--io","输入输出","周边引脚可用于完整验收。本地端子适用于独立模块，动力铁轨通过侦测器和铜灯接入矩阵边缘。",
            ("pads","周边引脚"),("local","本地端子"),("rail","动力铁轨"));
        Choice(1,"--schedule","层级调度","设置红石逻辑单元在各层的排布顺序。",
            ("auto","自动"),("early","前置"),("late","后置"),("alap","尽量后置"),("balanced","均衡"));
        TextField(1,"--input-span","输入距离","外部拉杆到矩阵入口的距离，7 至 256 格。周边引脚使用中继器，动力铁轨使用侦测器链。留空使用默认走线。",min:7,max:256);
        TextField(1,"--grid","网格尺寸","例如 16x12 或 16x12x2，依次为 X、Z、寄存器列数。留空自动搜索。");
        TextField(1,"--wall-budget","墙柱上限","仅适用于关键路径墙柱。允许零条。",min:0);
        TextField(1,"--seed","布局种子","固定伪随机种子以复现实验。","17",0);
        TextField(1,"--iters","布线迭代","设置网格布线迭代次数。","350",1);
        Check(1,"--bare","省略展示台","导出电路本体，省略附加展示结构。");
        Hint(1,"网格格式  X × Z × 寄存器列数");

        Choice(2,"--clock-source","时钟源","时序电路可接入板载红石环振或外部时钟。纯组合电路无需时钟。",
            ("auto","自动"),("ring","板载红石环振"),("external","外部时钟"));
        Choice(2,"--cts","时钟分配","选择中继器时钟网络的拓扑。平衡树、埋入式和 H 树需要折叠网格。",
            ("auto","自动"),("htree","H 树"),("buried","埋入式"),("tree","平衡树"),("trunk","主干"));
        Choice(2,"--cycle","周期依据","默认等全片电平稳定。按下一拍捕获适用于控制输入保持不变的自运行网格。",
            ("settled","全片稳定"),("capture","下一拍捕获"));
        _pages[2].Children.Add(Rule(9));
        _pages[2].Children.Add(Text("物理上限",14,strong:true).Gap(0,3));
        TextField(2,"--max-blocks","方块数","包含引脚和灯阵的非空气方块数，排除展示台。",min:0);
        TextField(2,"--max-area","占地 · 格²","电路包围盒在 XZ 平面的面积。",min:0);
        TextField(2,"--max-volume","体积 · 格³","电路包围盒体积 X × Y × Z。",min:0);
        TextField(2,"--max-delay","延迟 · RT","全片静态传播延迟上限，单位为红石刻。",min:0);
        TextField(2,"--max-period-gt","周期 · GT","实际板载红石环振周期上限，单位为游戏刻。需要板载环振。",min:0);
        Hint(2,"留空表示不限。1 红石刻 (RT) = 2 游戏刻 (GT)。");

        _pages[3].Children.Add(Text("测试向量",14,strong:true).Gap(5,4));
        _trace = Button("自动生成",ChooseTrace,"BaseButton","导入 UTF-8 编码的 CSV 激励文件");
        _trace.HorizontalContentAlignment=HorizontalAlignment.Stretch;
        _trace.Padding=new Thickness(7,4,7,4);
        _pages[3].Children.Add(Split(_trace,Button("清除",()=>Set("--trace",""),"FlatButton","恢复自动生成测试向量"),gap:3).Gap(0,6));
        TextField(3,"--limit","采样上限","组合逻辑可穷举时遍历输入空间，超出上限时采样。小型时序电路可遍历可达状态。","512",2,65536);
        TextField(3,"--cycles","仿真周期","时序电路的采样周期或 CSV 读取行数。留空由引擎决定。",min:1,max:65536);
        Hint(3,"CSV 使用 inputs 列。时序激励可加 expected 列核对输出，或用 drive 列逐步驱动时钟。");
        _pages[3].Children.Add(Rule(10));
        _pages[3].Children.Add(Text("板载环振验收",14,strong:true).Gap(0,4));
        TextField(3,"--auto-edges","上升沿数","生成板载红石时钟验收序列，最少需要 4 个上升沿。","24",4,65536);
        TextField(3,"--auto-inputs","恒定输入","按输入端口位序填写 0 和 1，不含时钟。留空由引擎决定。");
        Check(3,"--power-on","从上电初值启动","从工程上电初值启动板载环振，省略预先复位的时钟沿。");
        Hint(3,"板载环振激励不含 CLK。外部时钟电路使用上方的测试向量。");
        ShowPage(0);
    }

    private void ShowPage(int index)
    {
        for(int i=0;i<_pages.Length;++i)
        {
            _pages[i].Visibility=Visible(i==index);
            _tabs[i].Style=Style(i==index?"PrimaryButton":"BaseButton");
        }
        _scroll.ScrollToTop();
    }

    private void Hint(int page,string text) =>
        _pages[page].Children.Add(Text(text,12,"Sub").Gap(8,2));

    private void Add(string key,Field field,string help,Action? browse=null)
    {
        _fields.Add(key,field);
        var editor=field.Editor;
        editor.ToolTip=help+Environment.NewLine+key;
        AutomationProperties.SetName(editor,field.Label);
        AutomationProperties.SetAutomationId(editor,"rtl-"+key.TrimStart('-'));
        if(editor is CheckBox){_pages[field.Page].Children.Add(editor);return;}
        var label=Text(field.Label,12.5,"Sub",wrap:false);
        label.ToolTip=editor.ToolTip;
        label.Width=79;
        UIElement input=editor;
        if(browse!=null)input=Split(editor,Button("…",browse,"FlatButton",help),gap:1);
        var row=new DockPanel();
        DockPanel.SetDock(label,Dock.Left);
        row.Children.Add(label);
        row.Children.Add(input);
        _pages[field.Page].Children.Add(row.Gap(3,3));
    }

    private void Choice(int page,string key,string label,string help,params (string Key,string Caption)[] items)
    {
        var picker=Pick(items.Select(i=>i.Caption).ToArray());
        Add(key,new(page,label,picker,items[0].Key,items.Select(i=>i.Key).ToArray()),help);
    }

    private void TextField(int page,string key,string label,string help,string initial="",int? min=null,
        int max=int.MaxValue,Action? browse=null)
    {
        var input=Input(initial);
        Add(key,new(page,label,input,initial,Min:min,Max:max),help,browse);
    }

    private void Check(int page,string key,string label,string help) =>
        Add(key,new(page,label,new CheckBox{Content=label,Foreground=Brush("Main"),Margin=new Thickness(0,10,0,3)},"false"),help);

    private void ChooseTrace()
    {
        var dialog=new OpenFileDialog{Title="选择测试向量",Filter="CSV 激励|*.csv"};
        if(dialog.ShowDialog(Window.GetWindow(this))==true)Set("--trace",dialog.FileName);
    }

    private void ChooseJson(string key,string title)
    {
        var dialog=new OpenFileDialog{Title=title,Filter="JSON 文件|*.json"};
        if(dialog.ShowDialog(Window.GetWindow(this))==true)Set(key,dialog.FileName);
    }

    private static bool LocalOnly(string key) => key is "-I" or "--reuse-macros" or "--pdk" or "--cell" or "--library";

    private void ChooseParent()
    {
        var dialog=new OpenFolderDialog{Title="选择包含 signoff.json 和 library.json 的已有构建"};
        if(dialog.ShowDialog(Window.GetWindow(this))==true)Set("--reuse-macros",dialog.FolderName);
    }

    private void ChooseInclude()
    {
        var dialog=new OpenFolderDialog{Title="添加 RTL 头文件目录",Multiselect=true};
        if(dialog.ShowDialog(Window.GetWindow(this))!=true)return;
        Set("-I",string.Join(";",IncludeDirs().Concat(dialog.FolderNames).Distinct(StringComparer.OrdinalIgnoreCase)));
    }

    internal IEnumerable<string> IncludeDirs() =>
        Get("-I").Split(';',StringSplitOptions.RemoveEmptyEntries|StringSplitOptions.TrimEntries);

    internal string Get(string key)
    {
        if(key=="--trace")return _tracePath??"";
        var field=_fields[key];
        return field.Editor switch
        {
            ComboBox picker when picker.SelectedIndex>=0 => field.Keys![picker.SelectedIndex],
            TextBox input => input.Text.Trim(),
            CheckBox check => check.IsChecked==true?"true":"false",
            _ => field.Initial
        };
    }

    internal void Set(string key,string value)
    {
        if(key=="--trace")
        {
            TraceContent=null;
            _tracePath=string.IsNullOrWhiteSpace(value)?null:value;
            _trace.ToolTip=_tracePath??"导入 UTF-8 编码的 CSV 激励文件";
            _trace.Content=new TextBlock{Text=_tracePath==null?"自动生成 · 导入 CSV":Path.GetFileName(_tracePath),
                TextTrimming=TextTrimming.CharacterEllipsis,VerticalAlignment=VerticalAlignment.Center};
            return;
        }
        var field=_fields[key];
        switch(field.Editor)
        {
            case TextBox input:input.Text=value;break;
            case ComboBox picker:
                var index=Array.IndexOf(field.Keys!,value);
                if(index<0)throw new ArgumentException($"未知选项 {key} {value}");
                picker.SelectedIndex=index;
                break;
            case CheckBox check:check.IsChecked=bool.Parse(value);break;
        }
    }

    // Absolute paths are machine-local. Only portable option values are kept in the project.
    internal Dictionary<string,string> Snapshot() =>
        _fields.Keys.Where(key=>!LocalOnly(key)).ToDictionary(key=>key,key=>Get(key));

    internal void Restore(JsonElement recipe,JsonElement desktop,string? folder)
    {
        var physical=recipe.Get("physical");
        var saved=desktop.Get("options");
        foreach(var (key,field) in _fields)
        {
            string value=field.Initial;
            var prop=key.TrimStart('-').Replace('-','_');
            var item=physical.Get(prop);
            if(item.ValueKind==JsonValueKind.Undefined)item=recipe.Get(prop);
            if(item.ValueKind is JsonValueKind.String or JsonValueKind.Number)value=item.ToString();
            if(key=="--grid" && item.ValueKind==JsonValueKind.Array)value=string.Join("x",item.EnumerateArray());
            if(key=="--pipeline-stages" && recipe.Get("pipeline").ValueKind is JsonValueKind.String or JsonValueKind.Number)
                value=recipe.Get("pipeline").ToString();
            if(key=="--bare")value=recipe.Get("display").ValueKind==JsonValueKind.False?"true":"false";
            if(key=="--power-on")value=recipe.Get("power_on").ValueKind==JsonValueKind.True?"true":"false";
            if(key=="-P" && recipe.Get("parameters") is {ValueKind:JsonValueKind.Object} parameters)
                value=string.Join(" ",parameters.EnumerateObject().Select(p=>p.Name+"="+p.Value));
            if(key=="-D")value=string.Join(" ",recipe.List("defines"));
            if(LocalOnly(key))value="";
            else value=saved.Text(key,value);
            if(field.Keys!=null&&!field.Keys.Contains(value))value=field.Initial;
            if(field.Editor is CheckBox&&!bool.TryParse(value,out _))value=field.Initial;
            Set(key,value);
        }
        string? trace=folder==null?null:Path.Combine(folder,"trace.csv");
        Set("--trace",File.Exists(trace)?trace!:"");
        ShowPage(0);
    }

    private ArgumentException Error(string key,string message)
    {
        if(_fields.TryGetValue(key,out var field))
        {
            ShowPage(field.Page);
            field.Editor.BringIntoView();
            field.Editor.Focus();
            if(field.Editor is TextBox input)input.SelectAll();
        }
        else if(key=="--trace")ShowPage(3);
        return new ArgumentException(message);
    }

    internal void AppendArguments(List<string> args)
    {
        var invariant=CultureInfo.InvariantCulture;
        foreach(var (key,field) in _fields)
        {
            string value=Get(key);
            if(value==""||key=="-I")continue;
            if(field.Editor is CheckBox){if(value=="true")args.Add(key);continue;}
            if(field.Min is int min)
            {
                if(!long.TryParse(value,NumberStyles.None,invariant,out var number)||number<min||number>field.Max)
                    throw Error(key,$"{field.Label}需要填入 {min} 至 {field.Max} 的整数。");
                value=number.ToString(invariant);
            }
            if(key is "-P" or "-D")
            {
                var names=new HashSet<string>(StringComparer.Ordinal);
                foreach(string spec in value.Split((char[]?)null,StringSplitOptions.RemoveEmptyEntries))
                {
                    if(key=="-P"&&!Regex.IsMatch(spec,@"^[A-Za-z_][A-Za-z0-9_]*=[+-]?(?:0+|[1-9][0-9]*|0[xX][0-9A-Fa-f]+|0[bB][01]+|0[oO][0-7]+)$"))
                        throw Error(key,"顶层参数需写成 WIDTH=4 或 MASK=0xFF，多个参数用空格分隔。");
                    if(key=="-D"&&!Regex.IsMatch(spec,@"^[A-Za-z_][A-Za-z0-9_]*(?:=[A-Za-z0-9_'.+-]+)?$"))
                        throw Error(key,"预处理宏需写成 DEBUG 或 WIDTH=8，多个宏用空格分隔。");
                    if(!names.Add(spec.Split('=')[0]))throw Error(key,$"{field.Label}中存在重复的名称。");
                    args.AddRange([key,spec]);
                }
                continue;
            }
            if(key=="--auto-inputs"&&value.Any(c=>c is not ('0' or '1')))
                throw Error(key,"恒定输入只能包含 0 和 1，位序与数据输入端口一致，不含 CLK。");
            if(key=="--grid")
            {
                var axes=value.Split(new char[]{'x','X','×',','},StringSplitOptions.TrimEntries);
                if(axes.Length is not (2 or 3)||axes.Where((a,i)=>!int.TryParse(a,NumberStyles.None,invariant,out int n)||n<(i<2?2:0)).Any())
                    throw Error(key,"网格尺寸可写为 16x12 或 16x12x2，X 和 Z 不小于 2。");
                value=string.Join("x",axes);
            }
            args.AddRange([key,value]);
        }
        foreach(var dir in IncludeDirs())
            if(!Path.IsPathFullyQualified(dir)||!Directory.Exists(dir))
                throw Error("-I","头文件目录需要使用存在的完整路径。");
        foreach(var key in new[]{"--pdk","--cell","--library"})
        {
            string path=Get(key);
            if(path!=""&&(!Path.IsPathFullyQualified(path)||!File.Exists(path)||!Path.GetExtension(path).Equals(".json",StringComparison.OrdinalIgnoreCase)))
                throw Error(key,"请选择本机存在的 JSON 文件。");
        }
        if(Get("--mapper")=="bulb"||Get("--clock-gating")=="true")
        {
            if(Get("--mapper") is not ("auto" or "bulb")||Get("--clock-source")=="ring"||Get("--topology")!="auto"||
                Get("--io")!="pads"||Get("--grid")!=""||Get("--pipeline-stages")!="")
                throw Error("--clock-gating","单比特铜灯使用自动拓扑、周边引脚和外部时钟。请关闭流水线。");
        }
        if(Get("--pipeline-stages")!=""&&(Get("--cell")!=""||Get("--library")!=""||Get("--reuse-macros")!=""||
            Get("--macro") is not ("auto" or "logic")||Get("--mapper")=="compound"))
            throw Error("--pipeline-stages","流水线选项适用于前馈逻辑。请清空固定单元和存储宏，并选择自动或逻辑模式。");
        if(Get("--cell")!=""&&(Get("--mapper") is not ("auto" or "compound")||Get("--macro") is not ("auto" or "logic")||
            Get("--library")!=""||Get("--reuse-macros")!=""))
            throw Error("--cell","固定单元需要独立组合逻辑和自动或复合单元映射，请清空存储宏选项。");
        if(Get("--reuse-macros") is {Length:>0} parent)
        {
            if(!Path.IsPathFullyQualified(parent)||new[]{"closure.json","signoff.json","library.json","floorplan.json"}
                    .Any(file=>!File.Exists(Path.Combine(parent,file))))
                throw Error("--reuse-macros","选择包含签核记录、宏库和布局文件的构建目录。");
            if(Get("--macro") is not ("auto" or "chip" or "inferred"))
                throw Error("--macro","复用存储宏请选择混合存储宏、推断阵列或自动模式。");
        }
        if(Get("--wall-budget")!=""&&Get("--return-path")!="critical")
            throw Error("--return-path","设置墙柱上限时，请选择“关键路径墙柱”回送。");
        if(Get("--max-period-gt")!=""&&Get("--clock-source")=="external")
            throw Error("--clock-source","外部时钟没有可测的板载环振周期。请选择板载红石环振，或清空周期上限。");
        if(Get("--topology")=="matrix"&&Get("--grid")!="")
            throw Error("--grid","矩阵布局不能指定折叠网格尺寸。请清空尺寸或切换到网格布局。");
        if(Get("--input-span")!=""&&(Get("--io")=="local"||Get("--topology")=="grid"||Get("--grid")!=""||
            Get("--clock-source")=="ring"||Get("--mapper") is "bulb" or "compound"||Get("--clock-gating")=="true"||
            Get("--macro") is not ("auto" or "logic")||Get("--cell")!=""||Get("--library")!=""||Get("--reuse-macros")!=""))
            throw Error("--input-span","指定距离时请选择矩阵布局、周边引脚或动力铁轨和外部时钟，并清空固定单元和存储宏。");
        if(Get("--io")=="rail"&&(Get("--topology")=="grid"||Get("--grid")!=""))
            throw Error("--io","动力铁轨输入需要矩阵布局。折叠网格可使用周边引脚或本地端子。");
        if(Get("--macro") is "rom" or "sram" && (Get("--clock-source")=="ring"||Get("--grid")!=""||_tracePath!=null))
            throw Error("--macro","专用 ROM 和 SRAM 采用独立阵列和内建测试，不能指定环振、网格尺寸或 CSV 激励。");
        if(_tracePath!=null&&TraceContent==null&&(!File.Exists(_tracePath)||!Path.GetExtension(_tracePath).Equals(".csv",StringComparison.OrdinalIgnoreCase)))
            throw Error("--trace","找不到所选 CSV 激励文件。请重新选择或清除激励。");
    }

    internal void WriteTrace(List<string> args,string output)
    {
        if(_tracePath==null)return;
        var dest=Path.Combine(output,"stimulus",Path.GetFileName(_tracePath));
        Directory.CreateDirectory(Path.GetDirectoryName(dest)!);
        if(TraceContent==null)File.Copy(_tracePath,dest,overwrite:false);
        else {using var stream=new FileStream(dest,FileMode.CreateNew);stream.Write(TraceContent);}
        args.AddRange(["--trace",dest]);
    }
}
