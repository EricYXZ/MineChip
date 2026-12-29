using System.Globalization;
using System.Numerics;
using System.Text.Json;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using MineChip.Desktop.Services;
using static MineChip.Desktop.Views.Ui;

namespace MineChip.Desktop.Views;

internal sealed record TraceSample(string Edge,string Inputs,string Outputs,string Expected,string Status,string Rom="",string Detail="");
internal sealed record TraceData(string Source,List<TraceSample> Samples)
{
    public static TraceData Read(string folder,bool snake=false)
    {
        foreach(var (file,kind) in new[]{("run-trace.csv","自动时钟 · 游戏实测"),("reloaded.csv","存档重载 · 游戏实测"),
                                       ("placed.csv","首次放置 · 游戏实测")})
        {
            var path=Path.Combine(folder,file);
            if(!File.Exists(path))continue;
            using var text=File.OpenText(path);
            var cols=(text.ReadLine()??"").Split(',');
            var data=new List<TraceSample>();
            while(data.Count<8192 && text.ReadLine() is string line)
            {
                var fields=line.Split(',');
                string Grab(string key)
                {
                    int i=Array.IndexOf(cols,key);
                    return i>=0&&i<fields.Length?fields[i]:"";
                }
                if(Grab("observed").Length>0)
                    data.Add(new TraceSample(Grab("sample_gt") is {Length:>0} t?t:Grab("tick"),Grab("inputs"),
                        Grab("observed"),Grab("expected"),Grab("status")));
            }
            if(data.Count>0)
            {
                if(snake&&file=="run-trace.csv")RecordedSnake.MatchRom(folder,data);
                return new TraceData(kind,data);
            }
        }
        var vectors=JsonFiles.Read(Path.Combine(folder,"vectors.json"),16*1024*1024);
        var rows=new List<TraceSample>();
        if(vectors.ValueKind==JsonValueKind.Array)foreach(var vector in vectors.EnumerateArray().Take(8192))
            if(vector.ValueKind==JsonValueKind.Array&&vector.GetArrayLength()>=2)
                rows.Add(new TraceSample((rows.Count+1).ToString(),vector[0].ToString(),vector[1].ToString(),"","模型"));
        return new TraceData("离线仿真 · 参考向量",rows);
    }
    // The board lab stores one digit per pin (including 0..f strengths),
    // plus the expected vector and a separate readback after each restart.
    public static List<TraceData> ReadBoard(DesignData design)
    {
        var traces=new List<TraceData>();
        string folder=design.Project.Folder;
        var seal=design.Summary.Get("files");
        bool Valid(string file)=>ProjectItem.MatchesFile(folder,file,seal.Text(file));
        if(!Valid("vectors.json"))return traces;
        var reference=JsonFiles.Read(Path.Combine(folder,"vectors.json"),32L*1024*1024);
        if(reference.ValueKind!=JsonValueKind.Array || reference.GetArrayLength() is 0 or >65536 ||
           reference.GetArrayLength()!=design.Report.Int("vectors"))return traces;
        var ins=design.PortNames("inputs");
        var outs=design.PortNames("outputs");
        int count=reference.GetArrayLength();
        var model=new List<TraceSample>(count);
        var ranges=ins.Select(name=>design.IsHex && design.Report.Get("inputs").Int(name)==4?15:1).ToArray();
        foreach(var row in reference.EnumerateArray())
        {
            string a=row.Text("drive"),y=row.Text("observed");
            if(a.Length!=ins.Length || y.Length!=outs.Length || y.Length==0 ||
               a.Where((c,i)=>!Uri.IsHexDigit(c)||Uri.FromHex(c)>ranges[i]).Any() ||
               y.Any(c=>design.IsHex?!Uri.IsHexDigit(c):c is not ('0' or '1')))return traces;
            model.Add(new TraceSample("",a,y,"","模型",Detail:Detail(row,design)));
        }
        TraceData? ReadRun(string name,string label,bool cold=false)
        {
            string csv=name+".csv",stateCsv=name+"_states.csv";
            if(!Valid(csv) || !Valid(stateCsv))return null;
            using var stream=File.OpenText(Path.Combine(folder,csv));
            using var states=File.OpenText(Path.Combine(folder,stateCsv));
            if(stream.ReadLine()!="tick,inputs,expected,observed,cell_power_hex,status" ||
               states.ReadLine()!="vector,tick,inputs,clock,expected_q,observed_q,status,q_checked")return null;
            var samples=new List<TraceSample>();
            long prior=-1;
            for(int j=0;j<(cold?1:count);j++)
            {
                var row=reference[cold?count-1:j];
                var fields=stream.ReadLine()?.Split(',');
                var bits=states.ReadLine()?.Split(',');
                if(fields is not {Length:6} || bits is not {Length:8} ||
                   !long.TryParse(fields[0],NumberStyles.None,CultureInfo.InvariantCulture,out var t) || t<=prior ||
                   fields[1]!=row.Text("drive") || fields[2]!=row.Text("observed") || fields[3]!=fields[2] ||
                   fields[4]!=row.Text("probes") || fields[5]!="PASS" ||
                   bits[0]!=j.ToString(CultureInfo.InvariantCulture) || bits[1]!=fields[0] ||
                   bits[2]!=fields[1] || bits[4]!=row.Text("state") || bits[4]!=bits[5] ||
                   bits[6]!="PASS")return null;
                prior=t;
                samples.Add(new TraceSample(fields[0],fields[1],fields[3],fields[2],fields[5],Detail:Detail(row,design)));
            }
            return stream.EndOfStream && states.EndOfStream ? new TraceData(label,samples) : null;
        }
        if(design.Project.State=="CLOSED")
        {
            var game=design.Report.Get("game");
            int runs=game.List("runs").Count();
            for(int i=runs-1;i>=0;i--)
                if(ReadRun("load"+i,$"实机重载 · 第 {i+1} 轮") is { } read)traces.Add(read);
            if(game.Get("cold_reload").ValueKind==JsonValueKind.True &&
               ReadRun("cold","冷启动 · 保持值实测",true) is { } saved)traces.Add(saved);
        }
        traces.Add(new TraceData("离线仿真 · 参考向量",model));
        return traces;
    }
    private static string Detail(JsonElement row,DesignData design)
    {
        string probes=row.Text("probes"),state=row.Text("state");
        if(design.IsLink && probes.Length==2)return $"发送 {char.ToUpperInvariant(probes[0])}  ·  接收 {char.ToUpperInvariant(probes[1])}";
        return state==""?"":"Q  "+state;
    }
    public static string Hex(string word)
    {
        if(word.Length==0)return "—";
        if(word.Length>8192||word.Any(c=>c!='1'&&c!='0'))return word[..Math.Min(256,word.Length)];
        BigInteger value=0;
        for(int i=0;i<word.Length;i++)if(word[i]=='1')value|=BigInteger.One<<i;
        var hex=value.ToString("X",CultureInfo.InvariantCulture).TrimStart('0');
        return "0x"+hex.PadLeft((word.Length+3)/4,'0');
    }
}

internal sealed class WaveChart : FrameworkElement
{
    public IReadOnlyList<TraceSample> Samples {get;}
    private const double LeftEdge=148;
    private int _index, _dragStart=-1;
    public string[] Inputs {get;init;}=[];
    public string[] Outputs {get;init;}=[];
    public int StartInput {get;set;}
    public bool HexChannels {get;init;}
    public int[] InputMax {get;init;}=[];
    public event Action<int>? Picked;
    public int StartPin {get;set;}
    public int Index {get=>_index;set{_index=value;InvalidateVisual();}}
    public WaveChart(TraceData data)
    {
        Samples=data.Samples; Cursor=Cursors.Cross; ClipToBounds=true; MinHeight=127;
        MouseLeftButtonDown+=(_,e)=>{if(CaptureMouse()){_dragStart=First;PointAt(e.GetPosition(this).X);}};
        MouseMove+=(_,e)=>{if(IsMouseCaptured&&e.LeftButton==MouseButtonState.Pressed)PointAt(e.GetPosition(this).X);};
        MouseLeftButtonUp+=(_,_)=>ReleaseMouseCapture();
        LostMouseCapture+=(_,_)=>{_dragStart=-1;InvalidateVisual();};
    }
    // Freeze the left edge throughout a drag on a long trace.
    private int First => _dragStart>=0 ? _dragStart :
        Math.Clamp(_index-Math.Min(144,Samples.Count)/2,0,Math.Max(0,Samples.Count-144));
    private void PointAt(double x)
    {
        int visible=Math.Min(144,Samples.Count);
        int start=First;
        int pick=Math.Clamp((int)Math.Floor((x-LeftEdge)*visible/Math.Max(1,ActualWidth-LeftEdge-16)),0,visible-1);
        Picked?.Invoke(Math.Clamp(start+pick,0,Samples.Count-1));
    }
    protected override void OnRender(DrawingContext c)
    {
        double w=ActualWidth,h=ActualHeight;
        if(w<172||h<90||Samples.Count==0)return;
        c.DrawRectangle(Brush("Canvas"),null,new Rect(0,0,w,h));
        var font=new Typeface(Token<FontFamily>("MonoUI"),FontStyles.Normal,FontWeights.Normal,FontStretches.Normal);
        double dpi=VisualTreeHelper.GetDpi(this).PixelsPerDip;
        void Label(string label,double x,double y,string ink="Sub")=>
            c.DrawText(new FormattedText(label,CultureInfo.CurrentCulture,FlowDirection.LeftToRight,
                font,12,Brush(ink),dpi),new Point(x,y));
        int visible=Math.Min(144,Samples.Count);
        int start=First;
        var step=(w-LeftEdge-16)/visible;
        var grid=new Pen(Brush("Rule"),1);var cursor=new Pen(Brush("Warm"),1.6);
        int slices=Math.Max(1,(int)Math.Ceiling(53/step));
        for(int i=0;i<=visible;i++)
        {
            if((i+start)%slices!=0)continue;
            var x=LeftEdge+i*step;c.DrawLine(grid,new Point(x,31),new Point(x,h));
            var label=(i+start+(Samples[0].Status=="GT"?0:1)).ToString();
            if(i!=visible && x+7+label.Length*8<w)Label(label,x+3,9);
        }
        Label(Samples[0].Status=="GT"?"PIN    /  GT":"PIN    /  #",14,9);
        double xhere=LeftEdge+step*(_index-start);
        c.DrawRectangle(new SolidColorBrush(Color.FromArgb(22,255,188,122)),null,new Rect(xhere,30,Math.Max(1,step),h-30));
        var sample=Samples[_index];
        int channels=Math.Max(1,sample.Inputs.Length+sample.Outputs.Length);
        double pitch=HexChannels?Math.Clamp(Math.Floor((h-34)/channels),42d,136d):33d;
        int limit=Math.Max(1,(int)((h-31)/pitch));
        int inputCount=Math.Max(0,Math.Min(sample.Inputs.Length-StartInput,Math.Min(9,limit/2)));
        int outputCount=Math.Max(0,Math.Min(sample.Outputs.Length-StartPin,limit-inputCount));
        for(int row=0;row<inputCount+outputCount;row++)
        {
            double y=33+row*pitch;
            bool input=row<inputCount;
            int bit=input?StartInput+row:StartPin+row-inputCount;
            string ink=input?"Sub":"Accent";
            var pen=new Pen(input?new SolidColorBrush(Color.FromRgb(126,173,241)):Brush(ink),1.4);
            string Word(TraceSample s)=>input?s.Inputs:s.Outputs;
            string[] labels=input?Inputs:Outputs;
            string name=bit<labels.Length?labels[bit]:(input?"IN":"OUT")+"["+bit+"]";
            if(name.Length>14)name=name[..7]+"…"+name[^6..];
            double center=y+pitch*.5;
            Label(name,12,center-7,ink);
            Label(char.ToUpperInvariant(Word(sample)[bit]).ToString(),123,center-7,"Warm");
            int max=HexChannels?(input && bit<InputMax.Length ? InputMax[bit] : 15):1;
            if(max==15 && pitch>=72)
            {
                var faint=new Pen(Brush("Rule"),.6);
                foreach(int mark in new[]{0,5,10,15})
                {
                    double level=y+pitch-9-(pitch-17)*mark/15;
                    c.DrawLine(faint,new Point(LeftEdge,level),new Point(w,level));
                    if(mark is 0 or 15)Label(mark.ToString("X"),132,level-7,"Sub");
                }
            }
            else if(max==15)c.DrawLine(grid,new Point(LeftEdge,center),new Point(w,center));
            c.DrawLine(grid,new Point(0,y),new Point(w,y));
            double last=double.NaN;
            for(int offset=0;offset<visible;offset++)
            {
                var bits=Word(Samples[start+offset]);
                if(bit>=bits.Length)continue;
                int signal=Uri.IsHexDigit(bits[bit])?Uri.FromHex(bits[bit]):0;
                double level=y+pitch-9-(pitch-17)*Math.Min(max,signal)/max;
                double x=LeftEdge+offset*step;
                if(!double.IsNaN(last)&&last!=level)c.DrawLine(pen,new Point(x,last),new Point(x,level));
                c.DrawLine(pen,new Point(x,level),new Point(x+step+.15,level));last=level;
            }
        }
        c.DrawLine(cursor,new Point(xhere+step*.5,29),new Point(xhere+step*.5,h));
    }
}
