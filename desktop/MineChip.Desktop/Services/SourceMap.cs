using System.IO;
using System.Text.Json;

namespace MineChip.Desktop.Services;

internal sealed record SourceMap(string Signal,string File,int Line)
{
    internal static SourceMap? Resolve(string folder,int x,int y,int z)
    {
        var map=JsonFiles.Read(Path.Combine(folder,"source-map.json"),32*1024*1024);
        var sources=map.Get("sources");
        if(map.Text("format")!="minechip/rtl-locations-1"||sources.ValueKind!=JsonValueKind.Array)return null;
        foreach(var row in map.List("points"))
        {
            if(row.ValueKind!=JsonValueKind.Array||row.GetArrayLength()!=4||
               row[0].GetInt32()!=x||row[1].GetInt32()!=y||row[2].GetInt32()!=z)continue;
            int index=row[3].GetInt32();
            if(index<0||index>=sources.GetArrayLength())return null;
            var s=sources[index];
            string file=s.Text("file");
            long line=s.Int("line");
            if(line<1||line>int.MaxValue||file!=Path.GetFileName(file))return null;
            return new SourceMap(s.Text("signal"),file,(int)line);
        }
        return null;
    }
}
