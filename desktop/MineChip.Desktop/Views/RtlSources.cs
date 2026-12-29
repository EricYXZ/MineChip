using System.IO;
using System.Text.RegularExpressions;
using Unit = MineChip.Desktop.Views.RtlWorkbench.Unit;

namespace MineChip.Desktop.Views;

/// <summary>Editor hints only. Preprocessing, elaboration and diagnostics belong to MineChip HDL.</summary>
internal static class RtlSources
{
    internal sealed record Module(string Name,int Index,int Line);

    // Preserve offsets for navigation and ignore apparent declarations inside comments or strings.
    private const string Inert = @"//[^\r\n]*|/\*[\s\S]*?(?:\*/|\z)|""(?:\\.|[^""\\\r\n])*""";
    private static readonly Regex CommentsAndStrings=new(Inert,RegexOptions.CultureInvariant);
    private static readonly Regex Declaration=new(@"\bmodule\s+(?:(?:automatic|static)\s+)?(?<name>[a-zA-Z_][a-zA-Z_0-9]*)\b");
    private static readonly Regex Instance=new(@"\b(?<type>[a-zA-Z_][a-zA-Z_0-9]*)\b(?:\s*#\s*\(|\s+[a-zA-Z_][a-zA-Z_0-9$]*\s*\()");
    private static readonly Regex Dependency=new(Inert+
        @"|\x60include[ \t]+""(?<header>[^""\r\n]+)""|\$readmem[hb]\s*\(\s*""(?<image>[^""\r\n]+)""");

    private static readonly Regex EventProcess=new(
        @"\b(?:(?<latch>always_latch)\b|(?:always|always_ff)\s*@\s*\(\s*posedge\s+(?<clk>[a-zA-Z_]\w*)\s*(?<rst>(?:or\b|,)\s*(?:pos|neg)edge\s+[a-zA-Z_]\w*)?\s*\))",
        RegexOptions.CultureInvariant|RegexOptions.NonBacktracking,TimeSpan.FromMilliseconds(150));

    // Never infer an event domain from a comment, a string, two ordinary
    // processes sharing a clock, or clocks local to different modules.
    internal static bool SuggestEvents(IReadOnlyList<Unit> files)
    {
        if(files.Sum(f=>(long)f.Content.Length)>8*1024*1024)return false;
        try
        {
            foreach(var unit in files)
            {
                var code=CommentsAndStrings.Replace(unit.Content,m=>new string(' ',m.Length));
                var modules=Declaration.Matches(code);
                for(int i=0;i<modules.Count;i++)
                {
                    var name=modules[i].Groups["name"].Value;
                    if((name is "event_bank" or "event_counter" or "event_latch" or "event_gated"
                        or "event_preset" or "soc_banks" or "soc_mailbox" or "bulb_bank")
                        &&unit.Name.Equals(name+".sv",StringComparison.OrdinalIgnoreCase))return true;
                    int end=i+1<modules.Count?modules[i+1].Index:code.Length;
                    string? first=null;
                    foreach(Match result in EventProcess.Matches(code[modules[i].Index..end]))
                    {
                        if(result.Groups["latch"].Success||result.Groups["rst"].Success)return true;
                        string clock=result.Groups["clk"].Value;
                        first??=clock;
                        if(clock!=first)return true;
                    }
                }
            }
        }
        catch(RegexMatchTimeoutException){ /* Leave manual selection available. */ }
        return false;
    }

    internal static List<Module> Discover(IReadOnlyList<Unit> files,HashSet<string>? referenced=null)
    {
        var found=new List<Module>();
        for(int i=0;i<files.Count;++i)
        {
            string text=files[i].Content;
            var code=CommentsAndStrings.Replace(text,m=>new string(' ',m.Length));
            int line=1,last=0;
            foreach(Match match in Declaration.Matches(code))
            {
                line+=text.AsSpan(last,match.Index-last).Count('\n');
                found.Add(new Module(match.Groups["name"].Value,i,line));
                last=match.Index;
            }
            if(referenced!=null)
            {
                var body=Declaration.Replace(code," ");
                foreach(Match match in Instance.Matches(body))referenced.Add(match.Groups["type"].Value);
            }
        }
        return found;
    }

    internal static string SuggestTop(IReadOnlyList<Unit> files)
    {
        if(files.Count==0)return "";
        var referenced=new HashSet<string>(StringComparer.Ordinal);
        var modules=Discover(files,referenced);
        var roots=modules.Where(m=>!referenced.Contains(m.Name)).ToList();
        string stem=Path.GetFileNameWithoutExtension(files[0].Name);
        return roots.FirstOrDefault(m=>m.Name=="top")?.Name
            ??roots.FirstOrDefault(m=>m.Name==stem)?.Name
            ??roots.FirstOrDefault()?.Name
            ??modules.FirstOrDefault(m=>m.Name==stem)?.Name
            ??modules.FirstOrDefault()?.Name
            ??stem;
    }

    /// <summary>Keep quoted local headers and readmem images alongside the freshly staged sources.</summary>
    internal static Dictionary<string,byte[]> Dependencies(IReadOnlyList<Unit> files,string[] includes,
        bool portable=false,IReadOnlyDictionary<string,byte[]>? embedded=null)
    {
        var assets=new Dictionary<string,byte[]>(StringComparer.OrdinalIgnoreCase);
        var roots=files.Select(f=>f.Name).ToHashSet(StringComparer.OrdinalIgnoreCase);
        var staged=new Dictionary<string,string>(StringComparer.OrdinalIgnoreCase);
        long headerBytes=0,imageBytes=0;
        string? FindFile(string folder,string[] parts)
        {
            var path=folder;
            foreach(string part in parts)
            {
                path=Path.Combine(path,part);
                if(!Path.Exists(path)||File.GetAttributes(path).HasFlag(FileAttributes.ReparsePoint))return null;
            }
            return File.Exists(path)?path:null;
        }

        void Visit(string text,string? original,string dest,int depth)
        {
            if(depth>32)throw new InvalidDataException("头文件嵌套超过 32 层。");
            foreach(Match match in Dependency.Matches(text))
            {
                bool image=match.Groups["image"].Success;
                if(!image&&!match.Groups["header"].Success)continue;
                var name=match.Groups[image?"image":"header"].Value;
                string[] parts=name.Split(new char[]{'/', '\\'},StringSplitOptions.RemoveEmptyEntries).Where(p=>p!=".").ToArray();
                if(Path.IsPathRooted(name)||parts.Length==0||parts.Any(p=>p==".."||p.IndexOfAny(Path.GetInvalidFileNameChars())>=0))
                {
                    if(portable)throw new InvalidDataException("便携依赖必须是工程内的相对路径。");
                    continue;
                }
                string ext=Path.GetExtension(name).ToLowerInvariant();
                if(image?ext is not (".hex" or ".mem" or ".memh" or ".memb"):
                    ext is not (".vh" or ".svh" or ".v" or ".sv" or ".inc"))
                {
                    if(portable)throw new InvalidDataException($"便携工程不支持 {name}。");
                    continue;
                }
                string destination=dest+string.Join("/",parts);
                RtlBundle.CheckName(destination);
                if(roots.Contains(destination))continue;
                if(embedded!=null&&embedded.TryGetValue(destination,out var bytes))
                {
                    if(assets.TryAdd(destination,bytes)&&!image)
                        Visit(System.Text.Encoding.UTF8.GetString(bytes),null,destination[..(destination.LastIndexOf('/')+1)],depth+1);
                    continue;
                }
                string? file=original==null?null:FindFile(original,parts);
                if(file==null&&!image)
                    file=includes.Select(dir=>FindFile(dir,parts)).FirstOrDefault(path=>path!=null);
                if(file==null)
                {
                    if(portable)throw new InvalidDataException($"找不到引用的 {name}，请检查头文件目录或改用普通快照。");
                    continue;
                }
                if(staged.TryGetValue(destination,out string? previous))
                {
                    if(!previous.Equals(file,StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException($"不同源目录依赖了同名文件 {name}，请使用不同的相对路径。");
                    continue;
                }
                var length=new FileInfo(file).Length;
                if(image)
                {
                    imageBytes+=length;
                    if(length>4*1024*1024||imageBytes>16*1024*1024)
                        throw new InvalidDataException("存储初值文件单个不能超过 4 MiB，总计不能超过 16 MiB。");
                }
                else if((headerBytes+=length)>8*1024*1024)
                    throw new InvalidDataException("头文件总量超过本地 HDL 前端的 8 MiB 限制。");
                staged.Add(destination,file);
                if(portable&&assets.Count>=512)throw new InvalidDataException("依赖文件超过 512 个。");
                var raw=portable?RtlBundle.ReadLocal(file):File.ReadAllBytes(file);
                assets.Add(destination,raw);
                if(!image)Visit(System.Text.Encoding.UTF8.GetString(raw),Path.GetDirectoryName(file),
                    destination[..(destination.LastIndexOf('/')+1)],depth+1);
            }
        }
        foreach(var unit in files)Visit(unit.Content,Path.GetDirectoryName(unit.SourcePath),"",0);
        return assets;
    }
}
