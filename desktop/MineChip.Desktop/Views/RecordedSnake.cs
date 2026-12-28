using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using MineChip.Desktop.Services;

namespace MineChip.Desktop.Views;

/// <summary>Read-only waveform data. Never an input to SnakeMachine or to a game client.</summary>
internal static class RecordedSnake
{
    private static readonly string[] Members =
        ["well.json","initial-rom.csv","segments.csv","raw-trace.csv","rom-reads.csv","play-status.json","snake.csv","snake-audit.json"];

    // The board ROM bus is sampled after the rising edge, not on retirement.
    public static string Rom(string address, string word)
    {
        if(!int.TryParse(address,NumberStyles.None,CultureInfo.InvariantCulture,out var n)
           || n is <0 or >=64 || word.Length!=8 || !word.All(Uri.IsHexDigit))
            throw new InvalidDataException("实测 ROM 地址或机器字无效。");
        return $"{n:00}   0x{word.ToUpperInvariant()}";
    }

    public static void MatchRom(string folder,List<TraceSample> samples)
    {
        string path=Path.Combine(folder,"rom-reads.csv");
        if(!File.Exists(path) || new FileInfo(path).Length>1_000_000)return;
        using var stream=File.OpenText(path);
        if(stream.ReadLine()!="edge,sample_gt,address,word")return;
        string[] taps=new string[samples.Count];
        for(int i=0;i<samples.Count;i++)
        {
            var row=stream.ReadLine()?.Split(',');
            if(row?.Length!=4 || row[0]!=i.ToString(CultureInfo.InvariantCulture)
                 || row[1]!=samples[i].Edge)return;
            taps[i]=Rom(row[2],row[3]);
        }
        if(stream.ReadLine()!=null)return;
        for(int i=0;i<samples.Count;i++)samples[i]=samples[i] with { Rom=taps[i] };
    }

    public static IEnumerable<TraceData> ForBoard(DesktopContext ctx,DesignData data)
    {
        var world=data.Summary.Text("archive_sha256");
        var program=data.Project.IsBurn ? data.Summary.Text("program_sha256") :
            data.Summary.Get("program_rom").Text("program_sha256");
        if(data.Project.Top!="vex_snake" || world.Length!=64 || program.Length!=64)yield break;
        var entries=new[]{("joystick","摇杆与复位"),("victory","完整一局"),("cached","快速版通关")};
        foreach(var (id,label) in entries)
        {
            var path=Path.Combine(ctx.Samples,"snake","evidence",id+".evidence.zip");
            if(!File.Exists(path))continue;
            var dataSet=Read(path,world,program,label);
            if(dataSet!=null)yield return dataSet;
        }
    }

    internal static TraceData? Read(string path,string world,string program,string label)
    {
        static void Need(bool ok)
        {
            if(!ok)throw new InvalidDataException("实测波形的来源、长度或摘要不符。请重新核对记录。");
        }
        Need(new FileInfo(path).Length is >0 and <=8_000_000);
        using var zip=ZipFile.OpenRead(path);
        Need(zip.Entries.Count==Members.Length && zip.Entries.Select(e=>e.FullName).SequenceEqual(Members)
             && zip.Entries.Sum(e=>e.Length)<=20_480_000);
        byte[] Bytes(string file)
        {
            var e=zip.GetEntry(file)!;
            byte[] bytes=new byte[checked((int)e.Length)];
            using var input=e.Open();
            input.ReadExactly(bytes);Need(input.ReadByte()==-1);
            return bytes;
        }
        using var report=JsonDocument.Parse(Bytes("snake-audit.json"));
        var r=report.RootElement;
        if(r.Text("archive_sha256")!=world || r.Text("program_sha256")!=program)return null;
        int n=checked((int)r.Int("edges"));
        Need(r.Text("format")=="minechip/snake-audit-1" && r.Text("status")=="PASS" &&
             r.Text("top")=="vex_snake" && n is >=1 and <=4096 && r.Int("hardware_q")==616 &&
             r.List("lamp_panel").Select(x=>x.GetInt32()).SequenceEqual([16,16]));
        StringReader Lines(string name)
        {
            byte[] bytes=Bytes(name);
            Need(Convert.ToHexString(SHA256.HashData(bytes)).Equals(r.Get("files").Text(name),StringComparison.OrdinalIgnoreCase));
            return new StringReader(Encoding.ASCII.GetString(bytes));
        }
        using var observed=Lines("raw-trace.csv");
        using var reads=Lines("rom-reads.csv");
        using var decoded=Lines("snake.csv");
        Need(observed.ReadLine()=="edge,rise_gt,fall_gt,sample_gt,inputs,observed_q,observed" &&
             reads.ReadLine()=="edge,sample_gt,address,word" &&
             decoded.ReadLine()=="edge,sample_gt,controls,rom_address,rom_word,lamps_hex,head,tail,food,length,heading,alive,dead,won");
        var samples=new List<TraceSample>(n);
        for(int i=0;i<n;i++)
        {
            var row=(observed.ReadLine()??"").Split(',');
            var bus=(reads.ReadLine()??"").Split(',');
            var game=(decoded.ReadLine()??"").Split(',');
            Need(row.Length==7 && bus.Length==4 && game.Length==14 &&
                row[0]==i.ToString(CultureInfo.InvariantCulture) && bus[0]==row[0] && bus[1]==row[3] &&
                row[4].Length==9 && row[5].Length==616 && row[6].Length==256 &&
                row[4].All(c=>c is '0' or '1') && row[6].All(c=>c is '0' or '1') &&
                game[0]==(i+1).ToString(CultureInfo.InvariantCulture) && game[1]==row[3] &&
                bus[2]==game[3] && bus[3]==game[4] &&
                TraceData.Hex(row[6])[2..].Equals(game[5],StringComparison.OrdinalIgnoreCase));
            string state=game[13]=="1" ? "获胜" : game[12]=="1" ? "碰撞" :
                row[4][0]=='1' ? "复位" : game[11]=="0" ? "启动" : row[4][1]=='1' ? "暂停" : "行进";
            samples.Add(new TraceSample(row[3],row[4],row[6],"","PASS",Rom(bus[2],bus[3]),
                 $"{state}    长度 {game[9]}"));
        }
        Need(observed.ReadLine()==null && reads.ReadLine()==null && decoded.ReadLine()==null);
        return new TraceData("游戏实测 · "+label,samples);
    }
}
