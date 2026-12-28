using System.IO;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace MineChip.Desktop.Services;

internal record OutputFile(string Kind, string Title, string FilePath, string Sha256, long Bytes, long Count=1)
{
    public string Name => Path.GetFileName(FilePath);
    public string Size => Bytes>=1_048_576 ? $"{Bytes/1048576d:0.00} MiB" : $"{Bytes/1024d:0.#} KiB";

    public async Task VerifyAsync(CancellationToken token)
    {
        await using var src = new FileStream(FilePath,FileMode.Open,FileAccess.Read,FileShare.Read,131072,true);
        if(src.Length!=Bytes || !Convert.ToHexString(await SHA256.HashDataAsync(src,token))
                   .Equals(Sha256,StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("文件已变化，无法通过输出清单校验。请重新生成。");
    }

    public async Task CopyCheckedAsync(string dest,CancellationToken token)
    {
        if(string.Equals(Path.GetFullPath(FilePath),Path.GetFullPath(dest),StringComparison.OrdinalIgnoreCase))
        {
            await VerifyAsync(token);
            return;
        }
        var tmp=Path.Combine(Path.GetDirectoryName(Path.GetFullPath(dest))!, ".minechip-"+Guid.NewGuid().ToString("N")+".tmp");
        try
        {
            await using(var src = new FileStream(FilePath,FileMode.Open,FileAccess.Read,FileShare.Read,131072,true))
            await using(var output = new FileStream(tmp,FileMode.CreateNew,FileAccess.Write,FileShare.None,131072,true))
            {
                await src.CopyToAsync(output,token);
            }
            await (this with {FilePath=tmp}).VerifyAsync(token);
            token.ThrowIfCancellationRequested();
            File.Move(tmp,dest,true);
        }
        finally {if(File.Exists(tmp)) File.Delete(tmp);}
    }
}

internal sealed record ProjectItem(string Folder, string Top, string Title, string State, string Subtitle)
{
    public string GroupHint => State switch {
        "CLOSED" => "实机通过", "VERIFIED" => "烧录验证", "BURNED" => "已烧录",
        "EXPORTED" => "烧录投影", "LAYOUT_PROVED" => "版图证明", "STATIC_PASS" => "多电平", "IMPORTED" => "外部版图",
        "COUNTEREXAMPLE" => "等价反例", "LOCAL_TERMINALS" => "局部端子", _ => "待验证"
    };
    public string Mark => State switch {
        "CLOSED" or "VERIFIED" => "#70DDB0", "LAYOUT_PROVED" => "#81AEEA",
        "EXPORTED" or "BURNED" => "#FFBB73", "STATIC_PASS" => "#BDA3F7", _ => "#7C8792"
    };
    public string BoardLabel => $"{Top}   ·   {GroupHint}   /   {Path.GetFileName(Folder)}";
    public override string ToString() => BoardLabel;
    public string Layout => Path.Combine(Folder,State=="COUNTEREXAMPLE"?"debug-layout.json":"layout.json");
    public bool IsBurn => State is "EXPORTED" or "BURNED" or "VERIFIED";
    public bool IsOpenBoard => (Top is "vex_snake" or "vex_flash8") && !IsBurn && State is ("CLOSED" or "LAYOUT_PROVED");
    public bool HasWorld => State is "CLOSED" or "BURNED" or "VERIFIED";
    public bool CanRelease => !IsBurn && State=="LAYOUT_PROVED";
    internal static readonly Regex NamePattern=new("^[A-Za-z_][A-Za-z0-9_]{0,127}$",RegexOptions.CultureInvariant);
    public static bool SafeTop(string name) => NamePattern.IsMatch(name) &&
        !Regex.IsMatch(name,@"^(?:com[1-9]|lpt[1-9]|con|prn|aux|nul)$",RegexOptions.IgnoreCase|RegexOptions.CultureInvariant);
    public static ProjectItem? TryOpen(string directory)
    {
        if(!Directory.Exists(directory)) return null;
        var folder=Path.TrimEndingDirectorySeparator(Path.GetFullPath(directory));
        var record=JsonFiles.Read(Path.Combine(folder,"closure.json"));
        var state=record.Text("status");
        var top=record.Text("top");
        if(state=="CLOSED" && (record.Text("game")!="PASS"||record.Text("archive_sha256").Length!=64)) state="PENDING";
        bool burn=false;
        if(top=="")
        {
            var flash=JsonFiles.Read(Path.Combine(folder,"flash.json"));
            if(flash.Text("format")=="minechip/flash-1")
            {
                top=flash.Text("top"); state=flash.Text("status"); record=flash; burn=true;
            }
            else if (File.Exists(Path.Combine(folder,"assembly.json")))
            {
                record=JsonFiles.Read(Path.Combine(folder,"assembly.json"));
                top=record.Text("top");state=record.Text("status");
            }
            else if(File.Exists(Path.Combine(folder,"import.json")))
            {
                record=JsonFiles.Read(Path.Combine(folder,"import.json"));
                top=record.Text("top");state="IMPORTED";
            }
            else
            {
                record=JsonFiles.Read(Path.Combine(folder,"report.json"));
                top=record.Text("top");state=record.Get("formal").Text("status")=="COUNTEREXAMPLE"?"COUNTEREXAMPLE":"PENDING";
            }
        }
        if(!SafeTop(top) || (!burn&&!File.Exists(Path.Combine(folder,state=="COUNTEREXAMPLE"?"debug-layout.json":"layout.json")))) return null;
        var title=burn ? Path.GetFileNameWithoutExtension(record.Text("file","固件"))+" · ROM" : top;
        var subtitle=burn ? $"{record.Int("changed_bits"):N0} 个变化位" :
            top switch {
                "vex_snake" => "VexRiscv  ·  16 × 16 灯阵",
                "vex_flash8" =>"VexRiscv  ·  64 × 32 ROM",
                "vex_flash8_composter" or "vex_snake_composter"=>"堆肥桶 ROM  ·  实验板",
                "serv_well8"=>"SERV  ·  8 × 16 灯阵",
                _ => $"{record.Int("blocks"):N0} 个方块"
            };
        return new ProjectItem(folder,top,title,state,subtitle);
    }

    public static List<ProjectItem> Find(DesktopContext ctx, string? pinned=null)
    {
        var result=new List<ProjectItem>();
        var seen=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        void Add(string? folder)
        {
            if(string.IsNullOrWhiteSpace(folder) || !Path.IsPathFullyQualified(folder)) return;
            try
            {
                var path=Path.TrimEndingDirectorySeparator(Path.GetFullPath(folder));
                if(!seen.Add(path))return;
                var value=TryOpen(path);
                if(value!=null)result.Add(value);
            }
            catch(Exception ex) when(ex is IOException or ArgumentException or UnauthorizedAccessException or NotSupportedException) {}
        }
        Add(pinned);
        Add(ctx.LastProject);
        foreach(var recent in ctx.Recent) Add(recent);
        void Scan(string dir,int limit=55)
        {
            if (!Directory.Exists(dir))return;
            try {
                foreach(var child in new DirectoryInfo(dir).EnumerateDirectories()
                          .Where(d=>(d.Attributes&FileAttributes.ReparsePoint)==0 && !d.Name.StartsWith("."))
                          .OrderByDescending(d=>d.LastWriteTimeUtc).Take(limit))
                    Add(child.FullName);
            }
            catch(Exception e) when(e is IOException or UnauthorizedAccessException) {}
        }
        Scan(ctx.Output);
        foreach(var item in RunHistory.List(ctx))
            if(item.Status is "LAYOUT_PROVED" or "LOCAL_TERMINALS" or "CLOSED")Add(item.Folder);
        return result;
    }
}

internal sealed class DesignData
{
    public ProjectItem Project {get;}
    public JsonElement Summary {get;}
    public JsonElement Report {get;}
    public JsonElement Manifest {get;}
    public JsonElement Pins {get;}
    public JsonElement Recipe {get;}
    public JsonElement Clock {get;}
    public JsonElement Timing {get;}
    public JsonElement Signoff {get;}
    public IReadOnlyList<OutputFile> Files {get;}
    public string Size {get;}
    public long Count {get;}
    public long Registers {get;}
    public long Period {get;}
    public string Kind => Project.IsBurn ? "固件镜像" : Project.Top switch {
        "vex_snake" => "16 × 16 灯阵与可烧录 RISC-V", "vex_flash8" => "可烧录 RISC-V", "vex_flash8_composter" or "vex_snake_composter" => "模拟存储实验", "serv_well8" => "SERV 位串行 CPU", _=>Registers>0?"时序电路":"红石电路"
    };

    public DesignData(ProjectItem project)
    {
        Project=project;
        JsonElement Read(string name)=>JsonFiles.Read(Path.Combine(project.Folder,name));
        Summary=Read(project.IsBurn?"flash.json":project.State=="STATIC_PASS"?"assembly.json":
            project.State=="COUNTEREXAMPLE"?"report.json":
            project.State=="IMPORTED"?"import.json":"closure.json");
        Report=Read("report.json");Recipe=Read("recipe.json");Signoff=Read("signoff.json");
        Clock=Summary.Get("clock");
        Timing=Summary.Get("timing");
        Manifest=Read("exports/implementation.json");
        Pins=Read("pin-map.json");
        Count=Summary.Int("blocks",Report.Int("blocks",Manifest.Int("blocks")));
        Size=Summary.Coordinates("size"," × ");
        if(Size=="")Size=Manifest.Coordinates("size"," × ");
        if(Size=="")Size=Report.Coordinates("size"," × ");
        Period=Clock.Int("period_gt",Timing.Int("oscillator_gt",Timing.Int("period_gt",Summary.Get("game").Int("clock_gt"))));
        Registers=Report.Int("registers",Clock.Int("register_bits",Summary.Get("game").Int("register_bits")));
        Files=FindFiles();
    }
    private List<OutputFile> FindFiles()
    {
        var all=new List<OutputFile>();
        var top=Project.Top;
        string lower=top.ToLowerInvariant();
        var layout=Manifest.Text("source_layout_sha256");
        var expected=Project.IsBurn ? Summary.Text("layout_sha256",layout) : Signoff.Get("bindings").Text("layout.json",layout);
        void Add(string key, string title, string path,string signature,long size,long count=1)
        {
            var info=new FileInfo(Path.Combine(Project.Folder,path));
            if(info.Exists && info.Length==size && !info.Attributes.HasFlag(FileAttributes.ReparsePoint) &&
               Regex.IsMatch(signature,"^[a-fA-F0-9]{64}$"))
                all.Add(new OutputFile(key,title,info.FullName,signature,size,count));
        }
        if(Manifest.Text("format")=="minechip/implementation-1" && Manifest.Text("status")=="PASS"
            && Manifest.Text("top")==top && expected.Length==64 && expected==layout)
        {
            foreach(var (key,f,title) in new[]{
                ("litematic",top+".litematic","Litematica 投影"),("nbt",lower+".nbt","原版结构 NBT"),
                ("parts",lower+"-structures.zip","结构分片"),("datapack",lower+"-datapack.zip","拼装数据包")})
            {
                var m=Manifest.Get("files").Get(key);
                if(m.Text("name")==f)Add(key,title,"exports/"+f,m.Text("sha256"),m.Int("bytes"),m.Int("count",1));
            }
            var guide=Manifest.Get("guide");
            if(guide.Text("name")=="construction.txt")Add("guide","施工与备料指引","exports/construction.txt",guide.Text("sha256"),guide.Int("bytes"));
        }
        var world=new FileInfo(Path.Combine(Project.Folder,top+".zip"));
        if(Project.HasWorld && world.Exists)
            Add("world","世界存档",world.Name,Summary.Text("archive_sha256"),world.Length);
        return all;
    }
}
