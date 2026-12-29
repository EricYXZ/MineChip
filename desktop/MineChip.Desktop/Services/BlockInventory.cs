using System.IO;
using System.Text;
using System.Text.Json;

namespace MineChip.Desktop.Services;

internal sealed record MaterialCount(string Id,string Name,string Icon,int Count,int X,int Y,int Z)
{
    public string Point=>$"{X}, {Y}, {Z}";
    public string Stacks=>Count<64 ? $"{Count}" : Count%64==0 ? $"{Count/64:N0} 组" : $"{Count/64:N0} 组 + {Count%64}";
}

/// <summary>Count positions in the exported physical design, excluding air and the world dressing.</summary>
internal sealed record BlockInventory(List<MaterialCount> Items, long Blocks,int Chunks,
    int Left,int North,int Right,int South,int MinY,int MaxY,int BusiestX,int BusiestZ,int Peak)
{
    static readonly Dictionary<string,string> Dyes=new(){
        ["white"]="白色",["orange"]="橙色",["magenta"]="品红色",["light_blue"]="淡蓝色",["yellow"]="黄色",["lime"]="黄绿色",
        ["pink"]="粉红色",["gray"]="灰色",["light_gray"]="淡灰色",["cyan"]="青色",["purple"]="紫色",["blue"]="蓝色",
        ["brown"]="棕色",["green"]="绿色",["red"]="红色",["black"]="黑色"};
    public static (string Label,string Sprite) Label(string name)
    {
        foreach(var (suffix,text) in new[]{("_stained_glass","染色玻璃"),("_concrete","混凝土"),("_terracotta","陶瓦"),("_wool","羊毛")})
            if(name.EndsWith(suffix,StringComparison.Ordinal) && Dyes.TryGetValue(name[..^suffix.Length],out string? tone))
                return(tone+text,name);
        return name switch {
            "repeater"=>("红石中继器","repeater"),"comparator"=>("红石比较器","comparator"),
            "redstone_torch"=>("红石火把","torch"),"redstone_wall_torch"=>("墙上红石火把","torch"),"redstone"=>("红石粉","dust"),
            "redstone_lamp"=>("红石灯","lamp"),"lever"=>("拉杆","lever"),"observer"=>("侦测器","observer"),
            "waxed_copper_bulb"=>("涂蜡铜灯","bulb"),"copper_bulb"=>("铜灯","bulb"),
            "iron_trapdoor"=>("铁活板门","iron"),"glass"=>("玻璃","glass"),
            "barrel"=>("木桶","chest"),"composter"=>("堆肥桶","composter"),"powered_rail"=>("动力铁轨","rail"),
            "deepslate_brick_wall"=>("深板岩砖墙","wall"),"polished_deepslate"=>("磨制深板岩","stone"),
            "smooth_quartz"=>("平滑石英块","stone"),
            "activator_rail"=>("激活铁轨","rail"),"redstone_block"=>("红石块","redstone_block"),
            "stone"=>("石头","stone"),"cobblestone"=>("圆石","stone"),"smooth_stone"=>("平滑石头","stone"),
            "cobblestone_wall"=>("圆石墙","wall"),"deepslate_tile_wall"=>("深板岩瓦墙","wall"),
            "piston"=>("活塞","block"),"sticky_piston"=>("黏性活塞","block"),
            "target"=>("标靶","block"),"hopper"=>("漏斗","iron"),"note_block"=>("音符盒","work"),
            _=>(name,"stone")
        };
    }
    private static string ItemId(string raw)
    {
        int bracket=raw.IndexOf('[');
        string kind=bracket<0?raw:raw[..bracket];
        if(kind.StartsWith("minecraft:",StringComparison.Ordinal))kind=kind[10..];
        return kind switch{"redstone_wall_torch"=>"redstone_torch","redstone_wire"=>"redstone", _=>kind};
    }

    public static BlockInventory Read(string file,CancellationToken token)
    {
        var info=new FileInfo(file);
        if(!info.Exists || info.Length>384L*1024*1024)throw new InvalidDataException("找不到可读取的方块清单。请先打开三维版图。");
        byte[] bytes=File.ReadAllBytes(file);
        var scan=new Utf8JsonReader(bytes);
        var byId=new Dictionary<string,(int Count,int X,int Y,int Z)>(StringComparer.Ordinal);
        var chunks=new Dictionary<(int X,int Z),int>();
        int minY=int.MaxValue,maxY=int.MinValue;
        long count=0;
        bool found=false;
        while(scan.Read())
        {
            if(scan.TokenType!=JsonTokenType.PropertyName || scan.CurrentDepth!=1 || !scan.ValueTextEquals("blocks"u8))continue;
            if(found || !scan.Read() || scan.TokenType!=JsonTokenType.StartArray)throw new InvalidDataException("方块列表格式不正确。");
            found=true;
            while(scan.Read() && scan.TokenType!=JsonTokenType.EndArray)
            {
                if((count&4095)==0)token.ThrowIfCancellationRequested();
                if(scan.TokenType!=JsonTokenType.StartArray)throw new InvalidDataException("方块缺少坐标。");
                scan.Read();int x=scan.GetInt32();
                scan.Read();int y=scan.GetInt32();
                scan.Read();int z=scan.GetInt32();
                scan.Read();var kind=ItemId(scan.GetString()??"");
                while(scan.Read() && scan.TokenType!=JsonTokenType.EndArray)scan.Skip();
                if(kind is "air" or "void_air" or "cave_air")continue;
                if(kind.Length is 0 or >256 || kind.Any(c=>!char.IsAsciiLetterOrDigit(c)&&c is not ('_' or '.' or '/' or '-' or ':')))
                    throw new InvalidDataException("材料名称不合法。");
                count++;
                if(byId.TryGetValue(kind,out var prev))byId[kind]=(prev.Count+1,prev.X,prev.Y,prev.Z);
                else byId[kind]=(1,x,y,z);
                if(byId.Count>4096)throw new InvalidDataException("材料种类超过清单上限。");
                var chunk=(x>>4,z>>4);chunks[chunk]=chunks.GetValueOrDefault(chunk)+1;
                minY=Math.Min(minY,y);maxY=Math.Max(maxY,y);
            }
        }
        if(!found || count==0)throw new InvalidDataException("版图没有实体方块。");
        var items=byId.Select(e=>{
            var item=Label(e.Key);
            return new MaterialCount(e.Key,item.Label,item.Sprite,e.Value.Count,e.Value.X,e.Value.Y,e.Value.Z);
        }).OrderByDescending(a=>a.Count).ThenBy(a=>a.Id).ToList();
        var peak=chunks.MaxBy(c=>c.Value);
        return new BlockInventory(items,count,chunks.Count,chunks.Keys.Min(c=>c.X),chunks.Keys.Min(c=>c.Z),
            chunks.Keys.Max(c=>c.X),chunks.Keys.Max(c=>c.Z),minY,maxY,peak.Key.X,peak.Key.Z,peak.Value);
    }

    public string Csv()
    {
        static string Quoted(string s)=>"\""+s.Replace("\"","\"\"")+"\"";
        var result=new StringBuilder("材料,方块标识,数量,完整组数,余数,样本X,样本Y,样本Z\r\n");
        foreach(var row in Items)
            result.AppendLine($"{Quoted(row.Name)},{Quoted(row.Id)},{row.Count},{row.Count/64},{row.Count%64},{row.X},{row.Y},{row.Z}");
        return result.ToString();
    }
}
