using System.Windows;
using System.Text.Json;
using System.Windows.Controls;
using MineChip.Desktop.Services;
using MineChip.Desktop.Views;
using static MineChip.Desktop.Views.Ui;

namespace MineChip.Desktop;
public partial class MainWindow
{
    private static string OutputPosition(DesignData data,string name)
    {
        if(data.IsDevice)
        {
            var point=data.Pins.List("pins").FirstOrDefault(p=>p.Text("name")==name).Coordinates("contact");
            if(point.Length>0)return point;
        }
        var relative=data.Manifest.Get("ports").Get("outputs").List(name).Select(v=>v.GetInt32()).ToArray();
        var low=data.Manifest.List("low").Select(v=>v.GetInt32()).ToArray();
        if(relative.Length!=3 || low.Length!=3)return name;
        return data.Project.IsBurn ? string.Join(",",relative) : string.Join(",",relative.Zip(low,(v,n)=>v+n));
    }

    private bool _preferTickTrace;
    internal async Task ShowTickTrace(CircuitSimulator view)
    {
        if(view!=_sim)return;
        _preferTickTrace=true;
        try{await Navigate("Wave");}finally{_preferTickTrace=false;}
    }
    internal async Task ShowSimulationLayout(CircuitSimulator view)
    {
        if(view==_sim)await Navigate("Layout");
    }
    private FrameworkElement WavePage(DesignData data)
    {
        var traces=new List<TraceData>();
        if(data.IsDevice)traces.AddRange(TraceData.ReadBoard(data));
        else
        {
            var local=TraceData.Read(data.Project.Folder,data.Project.Top=="vex_snake");
            if(local.Samples.Count!=0)traces.Add(local);
        }
        if(_bench?.SessionTrace is {Samples.Count:>0} boardSession)traces.Add(boardSession);
        if(_bench?.TickTrace is {Samples.Count:>0} deviceTicks)traces.Add(deviceTicks);
        if(_sim?.SessionTrace is {Samples.Count:>0} session)traces.Add(session);
        if(_sim?.TickTrace is {Samples.Count:>0} ticks)traces.Add(ticks);
        if(!data.IsDevice)traces.AddRange(RecordedSnake.ForBoard(_env,data));
        if(traces.Count==0)return Empty("此工程还没有波形","外部文件和未经运行的固件镜像不会自动补造实测信号。");
        var pick=Pick(traces.Select(t=>t.Source).ToArray());
        if(_bench?.SessionTrace is {Samples.Count:>0} current)pick.SelectedIndex=traces.IndexOf(current);
        if(_bench?.ShowTicks==true)pick.SelectedIndex=Math.Max(0,traces.FindIndex(t=>ReferenceEquals(t,_bench.TickTrace)));
        if(_preferTickTrace)pick.SelectedIndex=Math.Max(0,traces.FindIndex(t=>ReferenceEquals(t,_sim?.TickTrace)));
        pick.Width=205;pick.Tag="trace-picker";
        var first=Pick([]);first.Width=124;first.Tag="output-picker";
        var input=Pick([]);input.Width=120;input.Tag="input-picker";
        var hasInputs=Horizontal(Text("输入",12,"Sub").Gap(right:5),input.Gap(right:12));
        string[] Ordered(string group,int width)
        {
            var names=data.PortNames(group);
            return names.Length==width?names:[];
        }
        var display=new ContentControl { HorizontalContentAlignment=HorizontalAlignment.Stretch,
            VerticalContentAlignment=VerticalAlignment.Stretch };
        var count=Text("",12,"Sub");
        var header=Split(Column(Text("信号波形",20,strong:true),count.Gap(5)),
            Horizontal(pick.Gap(right:12),hasInputs,Text("输出",12,"Sub").Gap(right:5),first),gap:10).Gap(19,17,21,21);

        Action applyPin=()=>{};
        void ChangeTrace()
        {
            if(pick.SelectedIndex<0)return;
            var trace=traces[pick.SelectedIndex];
            int n=trace.Samples.Count;
            bool snake=!data.IsDevice && data.Project.Top=="vex_snake" && trace.Samples.All(t=>t.Outputs.Length==256);
            bool manual=ReferenceEquals(trace,_sim?.SessionTrace);
            bool gt=ReferenceEquals(trace,_sim?.TickTrace);
            bool deviceGt=ReferenceEquals(trace,_bench?.TickTrace);
            int inBits=trace.Samples[0].Inputs.Length,outBits=trace.Samples[0].Outputs.Length;
            string[] ins=gt?_sim!.TickInputs:manual?_sim!.InputNames:Ordered("inputs",inBits);
            string[] outs=gt?_sim!.TickOutputs:manual?_sim!.OutputNames:deviceGt?_bench!.TickOutputs:Ordered("outputs",outBits);
            bool hex=data.IsHex && !gt;
            var chart=new WaveChart(trace){Inputs=ins,Outputs=outs,HexChannels=hex,
                InputMax=ins.Select(k=>data.Report.Get("inputs").Int(k)==4?15:1).ToArray()};
            applyPin=()=>{};
            first.ItemsSource=outs.Length>0?outs:Enumerable.Range(0,outBits).Select(i=>$"OUT[{i}]").ToArray();
            first.SelectedIndex=0;
            input.ItemsSource=ins.Length>0?ins:Enumerable.Range(0,inBits).Select(i=>$"IN[{i}]").ToArray();
            input.SelectedIndex=0;
            hasInputs.Visibility=Visible(inBits>0);
            var location=AsyncButton(hex?"定位比较器":deviceGt||gt?"定位器件":"定位输出灯",()=>{
                string name=first.SelectedItem?.ToString()??"";
                return Locate(deviceGt?_bench!.Position(name):gt?_sim!.TickPosition(name):OutputPosition(data,name));
            },"BaseButton");
            location.Visibility=Visible(outs.Length>0&&!snake);
            var probe=new LampProbe();
            var position=Text("",13,"Warm",true);
            var state=Text("",12,"Accent");
            var bus=Text("",13,"Main",true);
            var inputs=Text("",13,"Main",true);
            var comparison=Text("",12,"Sub",true);
            var pin=Text("",13,"Accent",true);
            var lit=Text("",12.5,"Warm",true);
            var rom=Text("",13,"Main",true);
            var detail=Text("",12,"Sub");
            count.Text=$"{n:N0} 个采样点"+(hex?"    /    强度 0–F":snake?"    /    点选灯阵查看对应输出":"");
            int start=gt?_sim!.TickStart:deviceGt?_bench!.TickStart:manual||ReferenceEquals(trace,_bench?.SessionTrace)?n-1:0;
            if(snake)
            {
                // Start on the first nonempty observation. No game state is reconstructed here.
                start=Math.Max(0,trace.Samples.FindIndex(row=>row.Outputs.Contains('1')));
                int bit=trace.Samples[start].Outputs.IndexOf('1');
                if(bit>=0)first.SelectedIndex=bit;
            }
            var go=new Slider{Minimum=1,Maximum=n,TickFrequency=1,IsSnapToTickEnabled=true,Value=start+1,MinWidth=147,
                VerticalAlignment=VerticalAlignment.Center,ToolTip="切换采样点",Tag="trace-position"};
            var back=Button("上次变化",()=>Jump(-1),"FlatButton","跳到前一组不同的输出");
            var next=Button("下次变化",()=>Jump(1),"FlatButton","跳到下一组不同的输出");
            int firstChange=trace.Samples.FindIndex(row=>row.Outputs!=trace.Samples[0].Outputs);
            int lastChange=trace.Samples.FindLastIndex(row=>row.Outputs!=trace.Samples[^1].Outputs);
            void Jump(int step)
            {
                int now=(int)go.Value-1;
                for(int i=now+step;i>=0 && i<n;i+=step)
                    if(trace.Samples[i].Outputs!=trace.Samples[now].Outputs){go.Value=i+1;break;}
            }
            void Show()
            {
                int i=(int)go.Value-1;var sample=trace.Samples[i];
                chart.Index=i;
                int bit=chart.StartPin=Math.Max(0,first.SelectedIndex);
                chart.StartInput=Math.Max(0,input.SelectedIndex);
                string at=sample.Status switch{
                    "模型"=>"    编译参考向量",
                    "仿真"=>(sample.Edge==""?"":$"    第 {sample.Edge} 拍")+"    "+sample.Detail,
                    _=>sample.Edge==""?"":$"    {sample.Edge} GT"};
                position.Text=$"第 {i+1:N0} / {n:N0} 个样本"+at;
                back.IsEnabled=firstChange>=0&&i>=firstChange;
                next.IsEnabled=i<=lastChange;
                inputs.Text=hex?string.Join(" ",sample.Inputs.ToUpperInvariant().ToCharArray()):TraceData.Hex(sample.Inputs);
                bus.Text=hex?$"{first.SelectedItem}  {char.ToUpperInvariant(sample.Outputs[bit])}  ·  强度 {Uri.FromHex(sample.Outputs[bit])} / 15":TraceData.Hex(sample.Outputs);
                if(gt&&_sim!.TickLampCount<outBits)
                    bus.Text=$"输出 {TraceData.Hex(sample.Outputs[.._sim.TickLampCount])}    ·    {first.SelectedItem}  {sample.Outputs[bit]}";
                comparison.Text=sample.Expected==""?"":"期望  "+(hex?string.Join(" ",sample.Expected.ToUpperInvariant().ToCharArray()):TraceData.Hex(sample.Expected));
                comparison.Visibility=Visible(sample.Expected!="");
                state.Text=sample.Status switch{"模型"=>"离线参考值","仿真"=>"提取电路 · 稳定态","GT"=>"离线预测 · GT",_=>Pretty(sample.Status)};
                state.Foreground=Brush(Tone(sample.Status));
                if(data.IsDevice)
                {
                    detail.Text=hex ? "各端口按引脚顺序排列，每端口一位十六进制数。输出  "+string.Join(" ",sample.Outputs.ToUpperInvariant().ToCharArray()) : sample.Detail;
                    detail.Visibility=Visible(detail.Text.Length>0);
                }
                if(snake)
                {
                    probe.Select(sample.Outputs,bit);
                    pin.Text=$"led[{bit}]   ·   {(sample.Outputs[bit]=='1'?"亮":"灭")}";
                    lit.Text=sample.Outputs.Count(c=>c=='1')+" 亮";
                    detail.Text=sample.Detail;
                    detail.Visibility=Visible(sample.Detail.Length>0);
                    rom.Text=sample.Rom!="" ? sample.Rom : "无同步读数";
                }
            }
            applyPin=Show;
            probe.Picked+=bit=>first.SelectedIndex=bit;
            go.ValueChanged+=(_,_)=>Show();chart.Picked+=i=>go.Value=i+1;
            Show();
            var steps=Horizontal(Button("上一个",()=>go.Value--,"FlatButton"),Button("下一个",()=>go.Value++,"FlatButton"));
            steps.Children.Add(back);steps.Children.Add(next);steps.Children.Add(location.Gap(left:6));
            var line=Split(go,steps,gap:10);
            var readout=Column(Split(position,state),line.Gap(4,8),
                 Split(bus,Horizontal(Text("输入",12,"Sub").Gap(right:10),inputs),gap:15),comparison.Gap(top:5));
            if(data.IsDevice)readout.Children.Add(detail.Gap(top:4));
            if(deviceGt)
            {
                string guidance=hex?"时间从本次操作开始计算，强度范围 0 到 15。":
                    "edge 是时钟上升沿脉冲，lock 为 0 时允许写入。时间从本次操作开始计算。";
                readout.Children.Add(Text(guidance,12,"Sub").Gap(top:4));
                if(_bench!.Warning!="")readout.Children.Add(Text(_bench.Warning,12,"Warm").Gap(top:3));
            }
            if(gt)
            {
                readout.Children.Add(Text(_sim!.TickSummary,12,"Sub").Gap(top:4));
                if(_sim.TickWarning!="")readout.Children.Add(Text(_sim.TickWarning,12,"Warm").Gap(top:3));
            }
            var footer=Box(readout,15).Gap(12,15,18,18);
            FrameworkElement body=Box(chart,0);
            if(snake)
            {
                string Location()
                {
                    string name=$"led[{first.SelectedIndex}]";
                    return data.Project.IsBurn ? data.Manifest.Get("ports").Get("outputs").Coordinates(name) : name;
                }
                var title=Column(Split(Text("灯阵   16 × 16",14,strong:true),lit),detail.Gap(6));
                var info=Column(Split(pin,AsyncButton("定位",()=>Locate(Location()),"FlatButton","前往三维版图查看此灯")),
                    Rule(6), Text("ROM 字址   /   采样数据",11.5,"Sub").Gap(3,4),rom);
                probe.MaxHeight=258;probe.MinHeight=110;
                var inspector=Box(Rows(probe.Gap(8,5),title,info),13);
                body=Split(body,inspector,278,12);
            }
            display.Content=Rows(body.Gap(0,0,18,18),null,footer);
        }
        first.SelectionChanged+=(_,_)=>applyPin();
        input.SelectionChanged+=(_,_)=>applyPin();
        pick.SelectionChanged+=(_,_)=>ChangeTrace();
        ChangeTrace();
        return Rows(display,header);
    }
}
