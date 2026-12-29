using System.IO;
using System.Text.Json;
using Microsoft.Win32;
using MineChip.Desktop.Services;

namespace MineChip.Desktop.Views;

internal sealed partial class CircuitSimulator
{
    internal TraceData? TickTrace {get;private set;}
    internal string[] TickInputs {get;private set;}=[];
    internal string[] TickOutputs {get;private set;}=[];
    private Dictionary<string,string> _tickPositions=new(StringComparer.Ordinal);
    internal int TickLampCount {get;private set;}
    internal string TickPosition(string name)=>_tickPositions.GetValueOrDefault(name,name);
    internal string TickSummary {get;private set;}="";
    internal string TickWarning {get;private set;}="";
    internal int TickStart {get;private set;}

    private async Task LoadTickProgram()
    {
        var dialog=new OpenFileDialog{Title="选择 GT 拉杆激励",Filter="GT 事件 JSON|*.json"};
        if(dialog.ShowDialog(_host)==true)await PreviewTicks(dialog.FileName);
    }

    internal async Task PreviewTicks(string? path=null)
    {
        await InitializeAsync();
        if(_running)return;
        _running=true;IsEnabled=false;
        var output=Path.Combine(Path.GetTempPath(),"minechip-gt-"+Guid.NewGuid().ToString("N")+".json");
        try
        {
            List<string> args=[_data.Project.Folder,"--gt","--design",_design,"--out",output];
            if(_state!="")args.AddRange(["--state",_state]);
            if(path==null)
            {
                if(_inputs.Count>0)args.AddRange(["--bits",string.Concat(_inputs.Values)]);
                if(_clock!="")args.AddRange(["--steps","1"]);
            }
            else args.AddRange(["--stimulus",path]);
            if(args.Sum(arg=>arg.Length+3)>32000)throw new InvalidDataException("输入和状态过长，请用命令行预检。");
            await _host.Run("离线逐刻预检",args,"minechip.circuit_sim",false);
            var doc=JsonFiles.Read(output,64*1024*1024);
            if(doc.Text("format")!="minechip/gt-preview-1"||doc.Text("design")!=_design||doc.Text("scope")!="offline-prediction")
                throw new InvalidDataException("GT 预检返回的网表或数据格式不匹配。");
            long last=doc.Int("until_gt");
            if(last>65535||doc.Get("warning_counts").Int("TRACE_TRUNCATED")>0)
                throw new InvalidDataException("桌面预检最多显示 65,536 GT 和 4,096 组变化，请缩短激励或使用命令行。");
            var ins=doc.List("inputs").Select(v=>v.GetString()!).ToArray();
            var lamps=doc.List("outputs").Select(v=>v.GetString()!).ToArray();
            var channels=doc.List("channels").Select(v=>v.GetString()!).ToArray();
            var outs=lamps.Concat(channels).ToArray();
            var samples=doc.List("samples").ToArray();
            if(samples.Length==0||samples[0].Int("gt")!=0||outs.Length==0)throw new InvalidDataException("GT 预检没有完整的引脚记录。");
            static string Bits(JsonElement v,string[] names)=>string.Concat(names.Select(n=>v.Int(n)>0?'1':'0'));
            var trace=new TraceData("GT 预检 · 离线预测",[]);
            string inputs="",outputs="";
            int sample=0;
            for(int gt=0;gt<=last;gt++)
            {
                if(sample<samples.Length&&samples[sample].Int("gt")==gt)
                {
                    var levels=samples[sample++].Get("signals");
                    inputs=Bits(levels,ins);outputs=Bits(levels,outs);
                }
                trace.Samples.Add(new TraceSample(gt.ToString(),inputs,outputs,"","GT"));
            }
            TickLampCount=lamps.Length;
            _tickPositions=outs.ToDictionary(n=>n,n=>doc.Get("coordinates").Coordinates(n),StringComparer.Ordinal);
            TickInputs=ins;TickOutputs=outs;TickTrace=trace;
            TickSummary=$"预测变化 {doc.Int("predicted_changes"):N0} 次  ·  单刻峰值 {doc.Int("peak_changes_per_gt"):N0} 次";
            if(channels.Length>0)
            {
                var memory=doc.Get("memory");
                TickSummary+=$"  ·  写窗 {memory.Int("closed")}/{memory.Int("opened")} 已闭合  ·  Q 改变 {memory.Int("q_changes")} 次  ·  lock 为 0 时可写";
            }
            TickWarning=string.Join("    ",doc.Get("warning_counts").EnumerateObject().Select(p=>
                (p.Name switch{"TORCH_BURNOUT"=>"火把烧毁","OBSERVER_BUSY"=>"侦测器忙","GLITCH"=>"毛刺风险","PENDING"=>"未稳定",
                 "RAM_SETUP"=>"写入建立冲突","RAM_DATA_HOLD"=>"写窗内数据改变","RAM_WINDOW_WIDTH"=>"写窗宽度异常",
                 "RAM_PULSE_WIDTH"=>"写脉冲异常","RAM_WRITE"=>"写入值异常","RAM_LOCKED_WRITE"=>"锁定期改变",
                 "RAM_TRACE_TRUNCATED"=>"写窗记录截断",_=>p.Name})+" × "+p.Value));
            var first=doc.List("warnings").FirstOrDefault();
            TickStart=first.ValueKind!=JsonValueKind.Undefined?(int)Math.Min(last,first.Int("gt")):
                Math.Max(0,trace.Samples.FindIndex(s=>s.Outputs!=trace.Samples[0].Outputs));
            if(first.ValueKind!=JsonValueKind.Undefined)
                TickWarning+=$"    首项 {TickStart} GT   {first.Coordinates("position")}";
            await _host.ShowTickTrace(this);
        }
        finally
        {
            _running=false;IsEnabled=true;
            if(File.Exists(output))File.Delete(output);
        }
    }
}
