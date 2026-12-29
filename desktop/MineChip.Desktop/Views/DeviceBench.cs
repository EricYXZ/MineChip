using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using MineChip.Desktop.Services;
using static MineChip.Desktop.Views.Ui;

namespace MineChip.Desktop.Views;

/// <summary>One accepted operation per settled interval. Failed commands never replace the prior trace.</summary>
internal sealed class DeviceBench : Grid
{
    private readonly MainWindow _host;
    private readonly DesignData _board;
    private readonly Func<string,Task> _locate;
    private readonly Func<Task> _layout,_wave;
    private readonly string[] _ins,_outs,_clocks;
    private readonly Dictionary<string,Action<int>> _readers=[];
    private readonly List<Dictionary<string,int>> _history=[];
    private readonly TextBlock _summary=Text("",13,"Accent");
    private readonly TextBlock _last=Text("",13,"Sub");
    private readonly StackPanel _records=new();
    private readonly TextBlock _state=Text("",14,"Warm",mono:true);
    private string _digest="";
    private bool _busy;
    internal TraceData SessionTrace {get;}=new("试验台 · 稳定态",[]);
    internal byte[]? HighLevels {get;private set;}
    internal TraceData? TickTrace {get;private set;}
    internal string[] TickOutputs {get;private set;}=[];
    internal int TickStart {get;private set;}
    internal bool ShowTicks {get;private set;}
    internal string Warning {get;private set;}="";
    private async Task ShowWave(bool ticks)
    {
        ShowTicks=ticks;
        try{await _wave();}
        finally{ShowTicks=false;}
    }
    internal Dictionary<string,int> Inputs {get;private set;}=new();
    internal Dictionary<string,int> Outputs {get;private set;}=new();
    private bool Analog=>_board.IsHex;
    private int Limit(string pin)=>Analog&&_board.Report.Get("inputs").Int(pin)==4?15:1;

    internal DeviceBench(MainWindow host, DesignData board, Func<Task> layout, Func<Task> wave, Func<string,Task> locate)
    {
        _host=host;_board=board;_layout=layout;_wave=wave;_locate=locate;
        var ports=board.Manifest.Get("ports");
        _ins=ports.Get("inputs").EnumerateObject().Select(p=>p.Name).ToArray();
        _outs=ports.Get("outputs").EnumerateObject().Select(p=>p.Name).ToArray();
        _clocks=board.Report.List("clocks").Select(c=>c.GetString()!).ToArray();
        Inputs=_ins.ToDictionary(n=>n,n=>0);
        var title=Analog?"红石信号强度":_clocks.Length==0?"透明锁存器":"分域时钟试验台";
        var sub=Analog?"每格代表 1 级强度。输入变化后自动等待电路稳定。":
            _clocks.Length==0?"使能为高时跟随输入，关闭后保留最后的值。":"先设数据和使能，再触发时钟。单独切换拉杆也会检测上升沿。";
        var controls=Bar(title,sub,AsyncButton("重新上电",Reset).Gap(right:8),
                         AsyncButton("查看电平",_layout).Gap(right:8),AsyncButton("采样波形",()=>ShowWave(false)).Gap(right:8),
                         AsyncButton("GT 波形",()=>ShowWave(true),"PrimaryButton"));
        var left=Column(Heading(Analog?"comparator":"lever",Analog?"输入强度":"输入拉杆"));
        if(_clocks.Length!=0)
        {
            var pulses=new WrapPanel();
            foreach(string clock in _clocks)
                pulses.Children.Add(AsyncButton(clock+"  ↑",()=>Pulse(clock),"PrimaryButton","单独触发 "+clock+" 并回到低电平").Gap(0,6,0,6));
            if(_clocks.Length>1)pulses.Children.Add(AsyncButton("同步上升沿",()=>Pulse(null),"BaseButton","全部时钟同时触发一次").Gap(0,6));
            left.Children.Add(pulses.Gap(0,5));
        }
        foreach(string pin in _ins)left.Children.Add(InputRow(pin));
        var right=Column(Heading("lamp",Analog?"比较器读数":"输出灯"));
        var lamps=new WrapPanel();
        foreach(var pin in _outs)lamps.Children.Add(OutputPin(pin));
        right.Children.Add(lamps);
        right.Children.Add(_state.Gap(10,1));
        var notes=Box(Column(Heading("wave","本次采样"),_summary,_last.Gap(6,9),
                 Rule(6),Split(Text("输入",12,"Sub"),Text("输出",12,"Sub"),115,10),_records),16);
        var views=Split(Column(Box(right,16).Gap(bottom:11),notes),Box(left,16),360,13);
        var footer=Split(Text("离线 GT 预测    ·    每次操作间隔 "+board.Report.Int("period_gt")+" GT",12,"Sub"),
                         Text(board.Project.Top,12,"Sub",true),gap:12);
        Children.Add(Rows(Scroll(views.Gap(0,12,18,18)),controls,footer.Gap(8,12,22,22)));
    }

    private static FrameworkElement Heading(string kind,string label)=>
        Horizontal(BlockArt.Icon(kind,27).Gap(right:8),Text(label,16,strong:true)).Gap(bottom:12);

    private FrameworkElement InputRow(string pin)
    {
        var label=Text(pin,14,mono:true,wrap:false);label.ToolTip=pin;
        var value=Text("0",15,"Warm",true,true);value.Width=26;value.TextAlignment=TextAlignment.Center;
        var max=Limit(pin);
        if(max==1)
        {
            var toggle=AsyncButton("关闭",()=>Set(pin,1-Inputs[pin]));
            toggle.Width=84;toggle.Tag="device-in-"+pin;
            _readers[pin]=v=>{toggle.Content=v==1?"开启  1":"关闭  0";toggle.Background=v==1?PixelSurfaces.Active:PixelSurfaces.Button;};
            return Split(label,Horizontal(BlockArt.Icon(_clocks.Contains(pin)?"clock":"lever",23).Gap(right:8),toggle),gap:8).Gap(3,4);
        }
        var minus=AsyncButton("−",()=>Set(pin,Math.Max(0,Inputs[pin]-1)));
        var plus=AsyncButton("+",()=>Set(pin,Math.Min(15,Inputs[pin]+1)));
        var bar=new UniformGrid{Rows=1,Columns=16};
        var steps=new List<Button>();
        for(int i=0;i<=15;i++)
        {
            int level=i;
            var step=AsyncButton(i.ToString("X"),()=>Set(pin,level),"BaseButton",$"{pin} = {i}");
            step.MinWidth=0;step.MinHeight=0;step.Height=31;step.Padding=new Thickness(0);step.FontSize=12;
            step.Tag=$"device-in-{pin}-{i}";
            steps.Add(step);bar.Children.Add(step);
        }
        _readers[pin]=v=>{
            value.Text=v.ToString();
            for(int i=0;i<steps.Count;i++)steps[i].Background=i==v?PixelSurfaces.Action:i<v?PixelSurfaces.Active:PixelSurfaces.Button;
        };
        return Column(Split(label,Horizontal(minus,value,plus),gap:8),bar.Gap(5)).Gap(3,11);
    }

    private FrameworkElement OutputPin(string pin)
    {
        var lamp=BlockArt.Icon("lamp-off",33);
        var name=Text(pin,13,mono:true,wrap:false);
        var value=Text("",15,"Warm",mono:true,strong:true,wrap:false);
        var btn=AsyncButton("",()=>_locate(Position(pin)),"BaseButton",pin+"  ·  在版图中定位");
        btn.Content=Horizontal(lamp.Gap(right:8),Column(name,value));
        btn.HorizontalContentAlignment=HorizontalAlignment.Left;
        btn.MinWidth=100;btn.MaxWidth=225;btn.Height=61;btn.Tag="device-out-"+pin;
        _readers[pin]=v=>{lamp.Kind=v==0?"lamp-off":"lamp";value.Text=Analog?$"{v} / 15":v.ToString();};
        return btn.Gap(0,7,0,7);
    }

    internal string Position(string name)
    {
        if(!name.Contains('.'))return PortPosition(name);
        var layout=JsonFiles.Read(_board.Project.Layout,64*1024*1024);
        var parts=name.Split('.',2);
        if(Analog&&parts[0]=="Q")return layout.Get("latches").Get(parts[1]).Coordinates("held");
        return parts[0]=="edge"?layout.Get("detectors").Coordinates(parts[1]):
               layout.Get("registers").Get(parts[1]).Coordinates(parts[0]);
    }

    private string PortPosition(string name)
    {
        var contact=_board.Manifest.Get("ports").Get("outputs").List(name).Select(k=>k.GetInt32());
        var low=_board.Manifest.List("low").Select(k=>k.GetInt32());
        return string.Join(",",contact.Zip(low,(a,b)=>a+b));
    }

    internal Task Initialize()=>_history.Count==0?Reset():Task.CompletedTask;
    internal Task Reset()=>Apply([new()],true);
    internal Task Set(string pin,int value)=>Apply([new(){{pin,value}}]);
    internal Task Pulse(string? clock)
    {
        var names=clock==null?_clocks:[clock];
        var change=new List<Dictionary<string,int>>();
        if(names.Any(n=>Inputs[n]!=0))change.Add(names.ToDictionary(n=>n,n=>0));
        change.Add(names.ToDictionary(n=>n,n=>1));
        change.Add(names.ToDictionary(n=>n,n=>0));
        return Apply(change);
    }

    private static string Bits(Dictionary<string,int> data,string[] keys)=>
        string.Concat(keys.Select(k=>data[k].ToString("x")));
    // Display the last user gesture on its real GT axis. A pulse may span
    // several settled steps. Preserve the starting sample and the return to idle.
    private void CaptureTicks(JsonElement data,int steps)
    {
        var ticks=data.Get("transient");
        var samples=ticks.List("samples").ToArray();
        if(samples.Length==0)return;
        int end=checked((int)ticks.Int("until_gt"));
        int start=Math.Max(0,end-checked((int)data.Int("period_gt")*steps));
        start=Math.Max(start,end-16383);
        var retained=samples[0].Get("signals").EnumerateObject().Select(p=>p.Name)
            .Where(n=>n.StartsWith("__mc_stored_",StringComparison.Ordinal)).ToArray();
        string[] outputs=Analog?[.._outs,..retained]:[.._clocks.Select(k=>"edge."+k),
            ..samples[0].Get("signals").EnumerateObject().Select(p=>p.Name).Where(n=>n.StartsWith("lock.")),.._outs];
        int cursor=0;
        var trace=new TraceData("本次操作 · GT 预检",[]);
        string inputs="",observed="";
        TickStart=0;
        for(int t=start;t<=end;t++)
        {
            int prior=cursor;
            while(cursor+1<samples.Length&&samples[cursor+1].Int("gt")<=t)cursor++;
            if(prior!=cursor||t==start)
            {
                var signals=samples[cursor].Get("signals");
                int Read(string pin)=>checked((int)signals.Int(pin));
                string row=string.Concat(outputs.Select(pin=>Read(pin).ToString("x")));
                if(TickStart==0&&t>start&&row!=observed)TickStart=t-start;
                inputs=string.Concat(_ins.Select(pin=>(Limit(pin)==1?Math.Min(Read(pin),1):Read(pin)).ToString("x")));
                observed=row;
            }
            trace.Samples.Add(new TraceSample((t-start).ToString(),inputs,observed,"","GT"));
        }
        TickOutputs=Analog?[.._outs,..retained.Select(n=>"Q."+n["__mc_stored_".Length..])]:outputs;
        TickTrace=trace;
        Warning=ticks.Get("warning_counts").Int("GLITCH")>0?"检测到输出在稳定之前多次改变，请核对采样时刻。":"";
    }

    private async Task Apply(List<Dictionary<string,int>> changes,bool reset=false)
    {
        if(_busy)return;
        var commands=reset?changes:[.._history,..changes];
        if(commands.Count>1024)throw new InvalidOperationException("本次已有 1024 步采样，请重新上电后继续。");
        _busy=true;IsEnabled=false;
        string file=Path.Combine(_host.Context.Home,"build","desktop-scratch",Guid.NewGuid().ToString("N")+".json");
        string result=file+".out";
        try
        {
            JsonFiles.AtomicWrite(file,JsonSerializer.Serialize(commands));
            List<string> args=["simulate",_board.Project.Folder,"--stimulus",file,"--gt","--levels","--out",result];
            if(_digest!="")args.AddRange(["--design",_digest]);
            await _host.Run(Analog?"强度传输与保持检查":"时钟写窗与状态检查",args,show:false);
            var data=JsonFiles.Read(result,64*1024*1024);
            var samples=data.List("samples").ToArray();
            if(samples.Length!=commands.Count||data.Text("design").Length!=64)
                throw new InvalidDataException("电路响应不完整。");
            var last=samples[^1];
            var overlay=data.Get("levels");
            if(overlay.Int("blocks")!=_board.Count)throw new InvalidDataException("版图已更新，请重新打开工程。");
            var captured=new List<TraceSample>();
            Dictionary<string,int> Read(JsonElement row,string group)=>row.Get(group).EnumerateObject().ToDictionary(p=>p.Name,p=>p.Value.GetInt32());
            foreach(var s in samples)
                captured.Add(new TraceSample("",Bits(Read(s,"inputs"),_ins),Bits(Read(s,"outputs"),_outs),"","仿真"));
            CaptureTicks(data,changes.Count);
            HighLevels=Convert.FromBase64String(overlay.Text("high"));
            _digest=data.Text("design");
            _history.Clear();_history.AddRange(commands);
            Inputs=Read(last,"inputs");Outputs=Read(last,"outputs");
            foreach(var (name,v) in Inputs.Concat(Outputs))_readers[name](v);
            SessionTrace.Samples.Clear();SessionTrace.Samples.AddRange(captured);
            _summary.Text=$"已采样 {captured.Count} 次    ·    {data.Get("transient").Int("predicted_changes"):N0} 次器件变化";
            _last.Text=Analog?"输入和输出按十六进制显示，一位对应一个端口。":"每次操作读取实际接点。高电平保持期间不会重复采样。";
            if(!Analog)
                _state.Text="Q   "+string.Join("  ",Read(last,"state").Select(p=>$"{p.Key}={p.Value}"));
            else if(_board.Report.Int("registers")==0)_state.Text="";
            else _state.Text=last.Get("stored").ValueKind==JsonValueKind.Object
                ?"保持强度    "+string.Join("    ",Read(last,"stored").Select(p=>$"{p.Key}={p.Value} / 15"))
                :$"保持强度    {last.Int("stored")} / 15";
            _records.Children.Clear();
            string Format(string word)=>Analog?string.Join(" ",word.ToUpperInvariant().ToCharArray()):word;
            foreach(var s in captured.AsEnumerable().Reverse().Take(10))
                _records.Children.Add(Split(Text(Format(s.Inputs),13,"Main",true),Text(Format(s.Outputs),13,"Accent",true),115,10).Gap(4,3));
        }
        finally
        {
            _busy=false;IsEnabled=true;
            File.Delete(file);File.Delete(result);
        }
    }
}
