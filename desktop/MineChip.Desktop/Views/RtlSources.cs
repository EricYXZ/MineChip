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
    internal static void CopyDependencies(IReadOnlyList<Unit> files,string[] includes,string output)
    {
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
            if(depth>32)return;
            foreach(Match match in Dependency.Matches(text))
            {
                bool image=match.Groups["image"].Success;
                if(!image&&!match.Groups["header"].Success)continue;
                var name=match.Groups[image?"image":"header"].Value;
                string[] parts=name.Split(new char[]{'/', '\\'},StringSplitOptions.RemoveEmptyEntries).Where(p=>p!=".").ToArray();
                if(Path.IsPathRooted(name)||parts.Length==0||parts.Any(p=>p==".."||p.IndexOfAny(Path.GetInvalidFileNameChars())>=0))continue;
                string ext=Path.GetExtension(name).ToLowerInvariant();
                if(image?ext is not (".hex" or ".mem" or ".memh" or ".memb"):
                    ext is not (".vh" or ".svh" or ".v" or ".sv" or ".inc"))continue;
                string? file=original==null?null:FindFile(original,parts);
                if(file==null&&!image)
                    file=includes.Select(dir=>FindFile(dir,parts)).FirstOrDefault(path=>path!=null);
                if(file==null)continue; // An inactive preprocessor branch may contain a missing include.
                string destination=Path.Combine(dest,Path.Combine(parts));
                if(staged.TryGetValue(destination,out string? previous))
                {
                    if(!previous.Equals(file,StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException($"不同源目录依赖了同名文件 {name}，请使用不同的相对路径。");
                    continue;
                }
                if(File.Exists(destination))continue; // Explicitly edited translation units take precedence.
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
                var folder=Path.GetDirectoryName(destination)!;
                Directory.CreateDirectory(folder);
                File.Copy(file,destination,overwrite:false);
                if(!image)Visit(File.ReadAllText(destination),Path.GetDirectoryName(file),folder,depth+1);
            }
        }
        foreach(var unit in files)Visit(unit.Content,Path.GetDirectoryName(unit.SourcePath),output,0);
    }
}
