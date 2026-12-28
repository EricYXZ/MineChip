using System.Globalization;
using System.IO;
using System.Numerics;
using System.Text;
using System.Text.Json;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using MineChip.Desktop.Services;
using static MineChip.Desktop.Views.Ui;

namespace MineChip.Desktop.Views;

/// <summary>Data levers and physical lamp endpoints of one extracted block design.</summary>
internal sealed partial class CircuitSimulator : Grid
{
    private readonly MainWindow _host;
    private readonly DesignData _data;
    private readonly TextBlock _message=Text("",12,"Sub");
    private readonly TextBlock _cycle=Text("",15,"Main",true,true);
    private readonly TextBlock _lit=Text("",13,"Warm",true,true);
    private readonly TextBlock _sampleCount=Text("",12,"Sub",wrap:false);
    private readonly StackPanel _sampleRows=new();
    private readonly List<int> _stepCounts=[];
    private ScrollViewer _sampleScroll=null!;
    private readonly List<Action> _paint=[];
    private readonly Dictionary<string,int> _inputs=new(StringComparer.Ordinal);
    private Dictionary<string,int> _outputs=new(StringComparer.Ordinal);
    private readonly HashSet<string> _nc;
    private JsonElement _contacts;
    private string _design="",_state="",_clock="";
    private FrameworkElement? _lamps;
    private Task? _opening;
    private bool _running;
    public long Cycle {get;private set;}
    public IReadOnlyDictionary<string,int> Outputs=>_outputs;
    public IReadOnlyDictionary<string,int> Inputs=>_inputs;
    public string Clock=>_clock;
    internal byte[]? HighLevels {get;private set;}
    internal TraceData SessionTrace {get;}=new("试验台 · 本次采样",[]);
    internal string[] InputNames {get;private set;}=[];
    internal string[] OutputNames {get;private set;}=[];

    public CircuitSimulator(MainWindow host,DesignData data)
    {
        _host=host;
        _data=data;
        _nc=data.Pins.List("nc").Select(x=>x.ToString()).ToHashSet(StringComparer.Ordinal);
        Tag="circuit-simulator";
        Children.Add(Empty("红石试验台","正在读取版图提取的拉杆、板钟和红石灯…"));
        Loaded+=async (_,_)=>await OpenView();
    }

    private async Task OpenView()
    {
        try {await InitializeAsync();}
        catch(Exception ex)
        {
            var note=ex is OperationCanceledException ? "已取消读取物理网表。" : ex.Message;
            var retry=Button("重新读取",async ()=>{_opening=null;await OpenView();});
            Children.Clear();
            Children.Add(Empty("此工程暂时无法试电",note,retry));
        }
    }

    // Both the Loaded event and the desktop smoke test can await this task.
    public Task InitializeAsync()=>_opening??=RequestAsync(0,true);

    public void SetInput(string name,bool high)
    {
        if(_running)throw new InvalidOperationException("请等待本次求值完成。");
        if(!_inputs.ContainsKey(name))throw new ArgumentException("未找到输入拉杆 "+name);
        _inputs[name]=high?1:0;
        Pending();
    }

    public async Task EvaluateAsync(int steps=0)
    {
        await InitializeAsync();
        await RequestAsync(steps,false);
    }

    public async Task ResetAsync()
    {
        await InitializeAsync();
        await RequestAsync(0,true);
    }

    private void Pending()
    {
        foreach(var update in _paint)update();
        if(_lamps!=null)_lamps.Opacity=.55;
        Say("拉杆已改变，红石灯仍显示上一次结果。","Warm");
    }

    private void Say(string value,string ink)
    {
        _message.Text=value;
        _message.Foreground=Ui.Brush(ink);
    }

    private async Task RunControl(Func<Task> action)
    {
        if(_running)return;
        try {await action();}
        catch(OperationCanceledException){Say("已取消，保留上一拍的灯态和存储位。","Warm");}
        catch(Exception ex){Say(ex.Message,"Error");}
    }

    private async Task RequestAsync(int steps,bool reset)
    {
        if(_running)throw new InvalidOperationException("请等待本次求值完成。");
        if(!File.Exists(Path.Combine(_data.Project.Folder,"physical.json")))
            throw new InvalidDataException("未找到 physical.json。请先编译 RTL，再打开含物理网表的工程。单独导入的投影没有引脚信息。");
        if(steps!=0&&_clock=="")throw new InvalidOperationException("组合电路没有板钟。");
        List<string> args=[_data.Project.Folder,"--steps",steps.ToString(CultureInfo.InvariantCulture)];
        if(_design!="")args.AddRange(["--design",_design]);
        if(_data.Count is >0 and <=1000000&&_data.Project.State!="COUNTEREXAMPLE")args.Add("--levels");
        if(!reset)
        {
            if(_inputs.Count!=0)args.AddRange(["--bits",string.Concat(_inputs.Values)]);
            if(_state!="")args.AddRange(["--state",_state]);
        }
        if(args.Sum(arg=>arg.Length+3)>32000)
            throw new InvalidOperationException("本工程的拉杆与存储位超出桌面单次传输容量。");
        _running=true;
        IsEnabled=false;
        Say(steps>0?"板钟正在推进…":"正在计算红石灯的稳定电平…","Sub");
        try
        {
            var raw=await _host.Run(steps>0?$"板钟推进 {steps} 拍":"红石电路求值",args,"minechip.circuit_sim",false);
            using var doc=JsonDocument.Parse(raw);
            var result=doc.RootElement;
            var first=_design=="";
            var inputs=ReadPins(result,"inputs");
            var outputs=ReadPins(result,"outputs");
            var state=result.Text("state");
            var design=result.Text("design");
            if(design.Length!=64||result.Int("steps",-1)!=steps||outputs.Count==0||
               !first&&(design!=_design||!inputs.Keys.SequenceEqual(_inputs.Keys)||
                         !outputs.Keys.SequenceEqual(_outputs.Keys)||state.Length!=_state.Length))
                throw new InvalidDataException("引脚或网表发生变化，请重新打开试验台。");
            var levels=result.Get("levels");
            if(levels.Int("blocks")==_data.Count&&_data.Count>0)
                HighLevels=Convert.FromBase64String(levels.Text("high"));
            _design=design;
            _clock=result.Text("clock");
            _state=state;
            Cycle=reset?0:Cycle+steps;
            foreach(var pin in inputs)_inputs[pin.Key]=pin.Value;
            _outputs=outputs;
            if(first)
            {
                _contacts=result.Get("contacts").Clone();
                InputNames=inputs.Keys.ToArray();
                OutputNames=outputs.Keys.ToArray();
                BuildPanel(result.Int("nodes"),result.Get("bound").ValueKind==JsonValueKind.True);
            }
            foreach(var update in _paint)update();
            if(_lamps!=null)_lamps.Opacity=1;
            _cycle.Text=_clock==""?"组合电路":$"第 {Cycle:N0} 拍";
            _lit.Text=$"{_outputs.Values.Sum():N0} / {_outputs.Count:N0} 亮";
            RecordSample(first,reset,steps);
            Say(_clock==""?"拨动拉杆后自动求值，悬停可查看方块坐标。":
                "拨动拉杆只更新电平。板钟每拍采样一次，复位信号也由电路处理。","Sub");
        }
        finally {_running=false;IsEnabled=true;}
    }

    private static Dictionary<string,int> ReadPins(JsonElement result,string role)=>
        result.Get(role).EnumerateObject().ToDictionary(p=>p.Name,p=>p.Value.GetInt32(),StringComparer.Ordinal);

    private void BuildPanel(long nodes,bool bound)
    {
        var reset=Button("重新上电",async ()=>await RunControl(ResetAsync),tip:"拉杆和拍数归零，存储位恢复为工程上电初值。若要测试 RTL 的复位逻辑，请拨动对应拉杆。");
        reset.Tag="sim-reset";
        var eval=Button("求值",async ()=>await RunControl(()=>EvaluateAsync()),_clock==""?"PrimaryButton":"BaseButton",
            "保持板钟不动，计算当前拉杆与存储位对应的灯态。");
        eval.Tag="sim-evaluate";
        var actions=Horizontal(reset,eval.Gap(left:7));
        if(_clock!="")
        {
            int[] counts=[1,4,16,64];
            var count=Pick(counts.Select(n=>$"{n} 拍").ToArray());
            count.Width=82;
            count.Tag="sim-count";
            var pulse=Button("板钟脉冲",async ()=>await RunControl(()=>EvaluateAsync(counts[count.SelectedIndex])),
                "PrimaryButton","保持拉杆不变，每拍同时更新所有存储位，再读取红石灯。");
            pulse.Tag="sim-step";
            actions.Children.Add(count.Gap(left:14));
            actions.Children.Add(pulse.Gap(left:7));
        }
        var header=Bar("红石试验台",$"{_data.Project.Top}  ·  {nodes:N0} 个物理节点  ·  {_state.Length:N0} 个存储位",actions);
        var strip=Horizontal(BlockArt.Icon(_clock==""?"repeater":"clock",34).Gap(right:11),_cycle);
        if(_clock!="")
        {
            var clk=Text(_clock,13,"Accent",true,true,wrap:false).Gap(left:13);
            clk.MaxWidth=155;
            var pin=_data.Pins.List("pins").FirstOrDefault(p=>p.Text("kind")=="clock"&&p.Text("name")==_clock);
            var xyz=pin.Coordinates("contact");
            clk.ToolTip=xyz==""?_clock:$"{_clock}   ·   {xyz}";
            strip.Children.Add(clk);
        }
        var timing=new List<string>();
        var settle=_data.Timing.Int("settle_gt");
        if(settle>0)timing.Add($"稳定时间 {MainWindow.ClockUnits(settle)}");
        if(_clock!=""&&_data.Period>0)
            timing.Add($"板钟周期 {MainWindow.ClockUnits(_data.Period)}");
        var info=Text(string.Join("    ·    ",timing),12,"Sub");
        info.TextAlignment=TextAlignment.Right;
        info.HorizontalAlignment=HorizontalAlignment.Right;
        var clockRow=Box(Split(strip,info,gap:12),10,surface:"Lift",radius:0);
        var bank=new Grid();
        bank.ColumnDefinitions.Add(new ColumnDefinition());
        bank.ColumnDefinitions.Add(new ColumnDefinition{Width=new GridLength(12)});
        bank.ColumnDefinitions.Add(new ColumnDefinition());
        var levers=PinBank(true);
        _lamps=PinBank(false);
        Grid.SetColumn(_lamps,2);
        bank.Children.Add(levers);
        bank.Children.Add(_lamps);
        var scope=bound?"已核对网表和版图摘要":"网表缺少版图校验记录";
        var hint=Text($"离线稳定态  ·  {scope}  ·  GT 预检不改变当前拍数，不能代替实机验收。",12,bound?"Sub":"Warm");
        var gt=AsyncButton("GT 预检",()=>RunControl(()=>PreviewTicks()),tip:"按当前输入和存储位离线预演一拍，在波形页检查毛刺。");
        var load=AsyncButton("加载 GT 激励",()=>RunControl(LoadTickProgram),tip:"打开指定拉杆变化时刻的 JSON 数组");
        var signals=AsyncButton("版图电平",()=>_host.ShowSimulationLayout(this));
        signals.Visibility=Visible(HighLevels!=null);
        var buttons=Horizontal(signals,gt.Gap(left:6),load.Gap(left:6));
        var footer=Split(Column(_message,hint.Gap(top:5)),buttons,gap:12).Gap(10,14,18,18);
        var area=new Grid();
        area.RowDefinitions.Add(new RowDefinition{Height=new GridLength(3,GridUnitType.Star)});
        area.RowDefinitions.Add(new RowDefinition{Height=new GridLength(12)});
        area.RowDefinitions.Add(new RowDefinition{Height=new GridLength(2,GridUnitType.Star),MaxHeight=290});
        var records=SamplePanel();
        Grid.SetRow(records,2);
        area.Children.Add(bank);
        area.Children.Add(records);
        // At low height (including an open build log) allow the whole workbench
        // to scroll. Both pin banks and the sample list scroll independently.
        var content=Column(header,clockRow.Gap(left:18,right:18),area.Gap(12,0,18,18),footer);
        var view=Scroll(content);
        void Fit() => area.Height=Math.Max(308,view.ViewportHeight-header.ActualHeight-
            header.Margin.Top-header.Margin.Bottom-clockRow.ActualHeight-footer.ActualHeight-
            footer.Margin.Top-footer.Margin.Bottom-13);
        view.SizeChanged+=(_,_)=>Fit();
        header.SizeChanged+=(_,_)=>Fit();
        footer.SizeChanged+=(_,_)=>Fit();
        clockRow.SizeChanged+=(_,_)=>Fit();
        view.ScrollChanged+=(_,e)=>{if(e.OriginalSource==view&&e.ViewportHeightChange!=0)Fit();};
        view.PreviewMouseWheel+=(_,e)=>
        {
            if(view.ScrollableHeight<=0)return;
            // Inner scroll viewers consume the wheel even at their limits.
            // Let the enclosing page continue when the pointer is over a bank.
            var item=e.OriginalSource as Visual;
            while(item!=null&&item!=view)
            {
                if(item is ScrollViewer inner)
                {
                    if(e.Delta>0?inner.VerticalOffset<=0:inner.VerticalOffset>=inner.ScrollableHeight)
                    {
                        view.ScrollToVerticalOffset(view.VerticalOffset-e.Delta/2d);
                        e.Handled=true;
                    }
                    return;
                }
                item=VisualTreeHelper.GetParent(item) as Visual;
            }
        };
        area.Height=308;
        Children.Clear();
        Children.Add(view);
    }

    private Border SamplePanel()
    {
        var label=Horizontal(BlockArt.Icon("wave",24).Gap(right:8),Text("本次采样",15,strong:true),
            _sampleCount.Gap(left:12));
        var note=Text(_clock==""?"每次求值保留一行":"连续多拍只记录最后一拍",12,"Sub",wrap:false);
        var copy=Button("复制记录",CopySamples,tip:"复制本次会话全部采样，按实际引脚名分列，可粘贴到电子表格。");
        copy.Tag="sim-copy-records";
        copy.MinHeight=30;
        copy.Padding=new Thickness(10,4,10,4);
        var bar=Box(Split(label,Horizontal(note.Gap(right:14),copy),gap:8).Gap(6,6,12,9),0,false,"Lift",0);
        var headings=SampleRow("序号","拍号","操作","输入拉杆","红石灯输出","亮灯",true);
        _sampleScroll=Scroll(_sampleRows);
        _sampleScroll.Tag="sim-samples";
        _sampleScroll.ScrollChanged+=(_,e)=>{if(e.ExtentHeightChange>0)_sampleScroll.ScrollToBottom();};
        return Box(Rows(_sampleScroll,Column(bar,headings)),0,true,"Canvas",0);
    }

    private Border SampleRow(string number,string edge,string operation,string inputs,string outputs,string lit,bool heading=false)
    {
        var line=new Grid{Height=heading?27:32};
        void Cell(string value,double width,string ink="Main",bool mono=true)
        {
            var text=Text(value,heading?12:13,heading?"Sub":ink,mono&&!heading,wrap:false);
            text.ToolTip=value;
            Grid.SetColumn(text,line.ColumnDefinitions.Count);
            line.ColumnDefinitions.Add(new ColumnDefinition{Width=width>0?new GridLength(width):new GridLength(1,GridUnitType.Star)});
            line.Children.Add(text.Gap(left:12,right:4));
        }
        Cell(number,65,"Sub");
        if(_clock!="")Cell(edge,78,"Accent");
        Cell(operation,_clock==""?92:155,"Main",false);
        Cell(inputs,0);
        Cell(outputs,0,"Warm");
        Cell(lit,76,"Warm");
        return Box(line,0,false,heading?"Panel":"Canvas",0);
    }

    private static string Snapshot(IReadOnlyDictionary<string,int> levels)
    {
        if(levels.Count==0)return "—";
        var words=levels.GroupBy(p=>BusName(p.Key),StringComparer.Ordinal).Select(group=>
        {
            var bits=string.Concat(group.Select(p=>p.Value));
            if(bits.Length==1)return $"{group.First().Key} = {bits}";
            var hex=TraceData.Hex(bits);
            // Human-readable bus notation is MSB first. The wave viewer and
            // clipboard keep the extractor's actual pin order.
            var binary=bits.Length<=16?string.Concat(bits.Reverse())+"  ":"";
            return $"{group.Key} = {binary}{hex}";
        });
        return string.Join("    ",words);
    }

    private void RecordSample(bool first,bool reset,int steps)
    {
        string operation=first?"初始":reset?"上电":steps==0?"求值":
            steps==1?"板钟 +1 拍":$"板钟 +{steps} 拍 · 末拍";
        string edge=_clock==""?"":Cycle.ToString(CultureInfo.InvariantCulture);
        var sample=new TraceSample(edge,string.Concat(InputNames.Select(n=>_inputs[n])),
            string.Concat(OutputNames.Select(n=>_outputs[n])),"","仿真",Detail:operation);
        SessionTrace.Samples.Add(sample);
        _stepCounts.Add(steps);
        int n=SessionTrace.Samples.Count;
        // Limit WPF elements only. The wave page and clipboard retain the
        // complete session even on large buses or after many manual pulses.
        const int visibleRows=96;
        _sampleCount.Text=n<=visibleRows?$"{n:N0} 条":$"{n:N0} 条 · 显示最近 {visibleRows} 条";
        if(_sampleRows.Children.Count>=visibleRows)_sampleRows.Children.RemoveAt(0);
        if(_sampleRows.Children.Count!=0)
            ((Border)_sampleRows.Children[_sampleRows.Children.Count-1]).Background=Ui.Brush("Canvas");
        var row=SampleRow(n.ToString(CultureInfo.InvariantCulture),edge,operation,Snapshot(_inputs),
            Snapshot(_outputs),_outputs.Values.Sum().ToString(CultureInfo.InvariantCulture));
        row.Background=new SolidColorBrush(Color.FromRgb(45,58,39));
        _sampleRows.Children.Add(row);
        _sampleScroll.ScrollToBottom();
    }

    internal string SamplesTsv()
    {
        var table=new StringBuilder("序号\t拍号\t步长\t操作");
        foreach(var name in InputNames)table.Append("\tIN.").Append(name);
        foreach(var name in OutputNames)table.Append("\tOUT.").Append(name);
        table.AppendLine();
        for(int i=0;i<SessionTrace.Samples.Count;i++)
        {
            var row=SessionTrace.Samples[i];
            table.Append(i+1).Append('\t').Append(row.Edge).Append('\t').Append(_stepCounts[i])
                .Append('\t').Append(row.Detail);
            foreach(char value in row.Inputs)table.Append('\t').Append(value);
            foreach(char value in row.Outputs)table.Append('\t').Append(value);
            table.AppendLine();
        }
        return table.ToString();
    }

    private void CopySamples()
    {
        try
        {
            Clipboard.SetText(SamplesTsv());
            Say($"已复制全部 {SessionTrace.Samples.Count:N0} 条采样，每个引脚单独一列。","Accent");
        }
        catch(Exception ex){Say("无法复制采样记录。"+ex.Message,"Error");}
    }

    private Border PinBank(bool input)
    {
        var pins=input?_inputs:_outputs;
        var title=Text(input?"输入拉杆":"输出红石灯",16,strong:true);
        var detail=input?Text($"{pins.Count:N0} 个",13,"Sub",true):_lit;
        var head=Box(Split(title,detail,gap:4),12,false,"Lift",0);
        var body=new StackPanel();
        if(pins.Count==0)body.Children.Add(Text("此电路没有数据拉杆。",13,"Sub"));
        var groups=pins.Keys.GroupBy(BusName,StringComparer.Ordinal);
        foreach(var group in groups)
        {
            var names=group.ToArray();
            if(body.Children.Count!=0)body.Children.Add(Rule(10));
            if(names.Length==1)body.Children.Add(PinRow(names[0],input));
            else body.Children.Add(Bus(group.Key,names,input));
        }
        return Box(Rows(Scroll(body,12),head),0,true,"Panel",0);
    }

    private static string BusName(string name)
    {
        int cut=name.LastIndexOf('[');
        return cut>0&&name.EndsWith(']')&&int.TryParse(name.AsSpan(cut+1,name.Length-cut-2),out _)
            ?name[..cut]:name;
    }

    private FrameworkElement Bus(string name,string[] pins,bool input)
    {
        var title=Text(name,14,"Main",true,true,wrap:false);
        title.ToolTip=name;
        var number=Text("",13,"Accent",true,true,wrap:false);
        number.MaxWidth=128;
        var group=Column(Split(title,number,gap:6).Gap(bottom:8));
        // The extractor preserves the compiler's LSB-first pin order, including
        // ascending RTL ranges. Never infer significance by sorting pin names.
        TextBox? entry=null;
        if(input)
        {
            var word=Input("0",$"一次设置 {name} 的全部拉杆，支持十进制和 0x 十六进制。");
            word.MaxLength=pins.Length+2;
            word.Tag="sim-bus-"+name;
            entry=word;
            async Task Apply()
            {
                var text=word.Text.Trim();
                bool hex=text.StartsWith("0x",StringComparison.OrdinalIgnoreCase);
                if(hex&&text.Length==2||!BigInteger.TryParse(hex?"0"+text[2..]:text,
                    hex?NumberStyles.AllowHexSpecifier:NumberStyles.None,CultureInfo.InvariantCulture,out var value)||
                    value.Sign<0||value>=(BigInteger.One<<pins.Length))
                    throw new ArgumentException($"{name} 需要 {pins.Length} 位无符号值。请输入十进制或以 0x 开头的十六进制数。");
                for(int i=0;i<pins.Length;i++)_inputs[pins[i]]=(int)((value>>i)&1);
                Pending();
                await EvaluateAsync();
            }
            word.KeyDown+=async (_,e)=>{if(e.Key==Key.Enter){e.Handled=true;await RunControl(Apply);}};
            var set=Button("整组拨杆",async ()=>await RunControl(Apply),tip:"输入数值后回车，也可以逐个拨动下方拉杆。");
            group.Children.Add(Split(word,set,gap:6).Gap(bottom:8));
        }
        _paint.Add(()=>
        {
            var source=input?_inputs:_outputs;
            BigInteger value=0;
            for(int i=pins.Length-1;i>=0;i--)value=(value<<1)+source[pins[i]];
            var hex=value.ToString("X",CultureInfo.InvariantCulture).TrimStart('0').PadLeft((pins.Length+3)/4,'0');
            number.Text=pins.Length<=16?$"0x{hex}   {value}":"0x"+hex;
            number.ToolTip=$"{pins.Length} 位  ·  {number.Text}  ·  低位 {pins[0]}";
            if(entry!=null)entry.Text="0x"+hex;
        });
        var slots=new WrapPanel();
        foreach(var pin in pins.Reverse())
            slots.Children.Add(Endpoint(pin,input,pin[name.Length..],!input&&pins.Length>16).Gap(0,6,0,6));
        group.Children.Add(slots);
        return group;
    }

    private FrameworkElement PinRow(string name,bool input)
    {
        var label=Text(name,15,"Main",true,true,wrap:false);
        label.ToolTip=name;
        string xyz=_contacts.Coordinates(name);
        if(_nc.Contains(name))xyz="未连接  "+xyz;
        var title=Column(label);
        if(xyz!="")title.Children.Add(Text(xyz,12,"Sub",true).Gap(top:4));
        title.VerticalAlignment=VerticalAlignment.Center;
        return Split(title,Endpoint(name,input,""),gap:6);
    }

    private FrameworkElement Endpoint(string name,bool input,string index,bool compact=false)
    {
        var icon=BlockArt.Icon(input?"lever":"lamp-off",compact?24:40);
        icon.RenderTransformOrigin=new Point(.5,.5);
        var value=Text("",15,"Main",true,true);
        var core=compact?Horizontal(icon):Horizontal(icon,value.Gap(left:4));
        core.HorizontalAlignment=HorizontalAlignment.Center;
        var content=Column(core);
        if(index!="")
        {
            var label=Text(index,11,"Main",true,wrap:false).Gap(top:2);
            label.HorizontalAlignment=HorizontalAlignment.Center;
            content.Children.Add(label);
        }
        FrameworkElement cell;
        if(input)
        {
            var lever=Button("",async ()=>await RunControl(async ()=>
            {
                SetInput(name,_inputs[name]==0);
                await EvaluateAsync();
            }));
            lever.Content=content;
            lever.Padding=new Thickness(5,6,5,6);
            cell=lever;
        }
        else cell=Box(content,compact?2:7,true,"Canvas",0);
        cell.Width=compact?46:index==""?94:76;
        cell.Tag=(input?"sim-lever-":"sim-lamp-")+name;
        var pos=_contacts.Coordinates(name);
        _paint.Add(()=>
        {
            int bit=(input?_inputs:_outputs)[name];
            if(input)icon.RenderTransform=bit==0 ? new ScaleTransform(-1,1) : Transform.Identity;
            else icon.Kind=bit==0?"lamp-off":"lamp";
            value.Text=bit.ToString(CultureInfo.InvariantCulture);
            value.Foreground=Ui.Brush(bit==0||input?"Main":"Warm");
            string note=_nc.Contains(name)?"  ·  未连接":"";
            cell.ToolTip=$"{name} = {bit}"+(pos==""?"":"  ·  "+pos)+note;
            AutomationProperties.SetName(cell,$"{(input?"拉杆":"红石灯")} {name} {bit}{note}");
        });
        return cell;
    }
}
