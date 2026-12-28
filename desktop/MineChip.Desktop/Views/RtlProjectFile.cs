using System.IO;
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Unicode;
using System.Text.RegularExpressions;
using MineChip.Desktop.Services;
using Unit = MineChip.Desktop.Views.RtlWorkbench.Unit;

namespace MineChip.Desktop.Views;

/// <summary>
/// A draft is a bounded JSON document. Source text is authoritative, including unsaved edits.
/// Directory hints and stimulus paths are data for a later, explicit compilation only.
/// Opening a draft does not read dependencies, extract files or start the toolchain.
/// </summary>
internal static class RtlProjectFile
{
    private const string Format="minechip/rtl-project-1";
    private const int MaxBytes=32*1024*1024, MaxUnitBytes=8*1024*1024, MaxTotalBytes=16*1024*1024;
    private const int MaxFiles=512, MaxDirectories=128, MaxPathChars=32767, MaxSettingChars=65536;
    private static readonly JsonSerializerOptions Writer=new()
    {
        WriteIndented=true,Encoder=JavaScriptEncoder.Create(UnicodeRanges.All)
    };
    private static readonly Regex DeviceName=new(
        @"^(?:con|prn|aux|nul|conin\$|conout\$|com[1-9¹²³]|lpt[1-9¹²³])\s*(?:\.|$)",
        RegexOptions.IgnoreCase|RegexOptions.CultureInvariant);

    internal sealed record Draft(string Top,List<Unit> Files,int Active,JsonElement Settings,string Includes,string Trace,RtlBundle? Bundle,string? ProjectKey);

    internal static bool IsDevice(string name)=>DeviceName.IsMatch(name);

    internal static bool IsUnitName(string name) =>
        name.Length is >0 and <=255 && name.IndexOfAny(Path.GetInvalidFileNameChars())<0 &&
        name==Path.GetFileName(name) && !DeviceName.IsMatch(name) &&
        Path.GetExtension(name).ToLowerInvariant() is ".sv" or ".v";

    private static string ProjectDirectory(string file)
    {
        if(!Path.GetExtension(file).Equals(".minechip",StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("请选择 .minechip 工程文件。");
        return Path.GetDirectoryName(Path.GetFullPath(file))!;
    }

    // Relative references can point to a sibling source tree. They never become output names.
    private static string Resolve(string home,string path)
    {
        if(path.Length is 0 or >MaxPathChars||Path.IsPathRooted(path)||path.Contains(':')||
            path.Any(char.IsControl)||path.IndexOfAny(new char[]{'*','?','"','<','>','|'})>=0)
            throw new InvalidDataException("工程依赖必须使用相对于 .minechip 文件的本地路径。");
        var result=Path.GetFullPath(path,home);
        if(result.Length>MaxPathChars)throw new InvalidDataException("工程依赖路径过长。");
        return result;
    }

    private static string Relative(string home,string path,bool optional=false)
    {
        // A draft may be saved to a different drive than an imported source. Its source text
        // is embedded either way. In that case look beside the project for its dependencies.
        var relative=Path.GetRelativePath(home,Path.GetFullPath(path,home));
        if(Path.IsPathRooted(relative))
        {
            if(optional)return ".";
            throw new InvalidDataException("头文件目录和 CSV 激励须与工程保存在同一驱动器，才能使用相对路径。");
        }
        Resolve(home,relative);
        return relative.Replace('\\','/');
    }

    private static void CheckContent(string name,string text,ref long total)
    {
        int size=Encoding.UTF8.GetByteCount(text);
        total+=size;
        if(!IsUnitName(name))throw new InvalidDataException("工程包含无效的 RTL 文件名。");
        if(size>MaxUnitBytes||total>MaxTotalBytes)
            throw new InvalidDataException("工程中单个 RTL 文件限 8 MiB，全部源码合计限 16 MiB。");
    }

    internal static void Write(string file,string top,IReadOnlyList<Unit> units,int active,RtlOptions settings,RtlBundle? bundle,string projectKey)
    {
        string home=ProjectDirectory(file);
        if(units.Count is 0 or >MaxFiles||active<0||active>=units.Count)
            throw new InvalidDataException($"工程需要 1 至 {MaxFiles} 个 RTL 源文件。");
        if(top.Length>MaxSettingChars)throw new InvalidDataException("顶层模块名过长。");
        long total=0;
        var sources=new List<object>(units.Count);
        foreach(var unit in units)
        {
            CheckContent(unit.Name,unit.Content,ref total);
            string? folder=bundle==null?Path.GetDirectoryName(unit.SourcePath):null;
            sources.Add(new {name=unit.Name,text=unit.Content,directory=folder==null?".":Relative(home,folder,true)});
        }
        var options=settings.Snapshot();
        if(options.Values.Any(v=>v.Length>MaxSettingChars))throw new InvalidDataException("单项工程设置过长。");
        string[] includes=bundle==null?settings.IncludeDirs().Select(p=>Relative(home,p)).ToArray():[];
        if(includes.Length>MaxDirectories)throw new InvalidDataException($"最多支持 {MaxDirectories} 个头文件目录。");
        var trace=bundle==null?settings.Get("--trace"):"";
        if(trace.Length!=0)
        {
            if(!Path.GetExtension(trace).Equals(".csv",StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("激励文件须为 CSV。");
            trace=Relative(home,trace);
        }
        var json=JsonSerializer.Serialize(new {format=Format,top,active,sources,options,includes,trace,projectKey,bundle=bundle?.Encode()},Writer);
        if(Encoding.UTF8.GetByteCount(json)>MaxBytes)throw new InvalidDataException("工程文件不能超过 32 MiB。");
        JsonFiles.AtomicWrite(file,json);
    }

    private static string ReadText(JsonElement item,int max=MaxSettingChars)
    {
        if(item.ValueKind!=JsonValueKind.String||item.GetString() is not string value||value.Length>max)
            throw new InvalidDataException("工程字段缺失、类型不符或超出长度限制。");
        return value;
    }

    internal static Draft Read(string file,RtlOptions settings)
    {
        string home=ProjectDirectory(file);
        using var stream=new FileStream(file,FileMode.Open,FileAccess.Read,FileShare.Read);
        if(stream.Length is 0 or >MaxBytes)throw new InvalidDataException("工程文件为空或超过 32 MiB。");
        try
        {
            using var document=JsonDocument.Parse(stream,new JsonDocumentOptions{MaxDepth=8});
            var root=document.RootElement;
            if(root.Text("format")!=Format)
                throw new InvalidDataException("无法识别此 RTL 工程格式。已编译版图请通过工程目录打开。");
            var top=ReadText(root.Get("top"));
            var sources=root.Get("sources");
            if(sources.ValueKind!=JsonValueKind.Array||sources.GetArrayLength() is 0 or >MaxFiles)
                throw new InvalidDataException("工程源文件清单为空或超过数量限制。");
            long active=root.Int("active",-1);
            if(active<0||active>=sources.GetArrayLength())throw new InvalidDataException("工程中的当前文件序号无效。");
            var units=new List<Unit>();
            long total=0;
            foreach(var source in sources.EnumerateArray())
            {
                var name=ReadText(source.Get("name"),255);
                var content=ReadText(source.Get("text"),MaxUnitBytes);
                CheckContent(name,content,ref total);
                string directory=Resolve(home,ReadText(source.Get("directory"),MaxPathChars));
                // Original deliberately stays null. Ctrl+S must ask for a destination.
                units.Add(new Unit(name,content){SourcePath=Path.Combine(directory,name)});
            }
            var fields=root.Get("options");
            if(fields.ValueKind!=JsonValueKind.Object)throw new InvalidDataException("工程缺少编译设置。");
            var allowed=settings.Snapshot();
            var options=new Dictionary<string,string>(StringComparer.Ordinal);
            foreach(var entry in fields.EnumerateObject())
            {
                if(!allowed.ContainsKey(entry.Name)||!options.TryAdd(entry.Name,ReadText(entry.Value)))
                    throw new InvalidDataException("工程包含未知或重复的编译设置。");
            }
            var includes=root.Get("includes");
            if(includes.ValueKind!=JsonValueKind.Array||includes.GetArrayLength()>MaxDirectories)
                throw new InvalidDataException("工程中的头文件目录清单无效。");
            var paths=new List<string>();
            foreach(var entry in includes.EnumerateArray())
            {
                string directory=Resolve(home,ReadText(entry,MaxPathChars));
                if(directory.Contains(';'))throw new InvalidDataException("头文件目录不能包含分号。");
                paths.Add(directory);
            }
            string trace=ReadText(root.Get("trace"),MaxPathChars);
            if(trace.Length>0)
            {
                trace=Resolve(home,trace);
                if(!Path.GetExtension(trace).Equals(".csv",StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("工程激励文件须为 CSV。");
            }
            var bundle=RtlBundle.Decode(root.Get("bundle"),units.Select(u=>u.Name));
            if(bundle!=null)
            {
                if(paths.Count!=0||trace.Length!=0)throw new InvalidDataException("便携工程不能同时引用外部依赖。");
                foreach(var unit in units)unit.SourcePath=null;
            }
            string? key=root.Get("projectKey").ValueKind==JsonValueKind.Undefined?null:ReadText(root.Get("projectKey"),64);
            if(key!=null&&!RunHistory.ValidKey(key))throw new InvalidDataException("无效的工程标识。");
            return new Draft(top,units,(int)active,JsonSerializer.SerializeToElement(new {options}),string.Join(";",paths),trace,bundle,key);
        }
        catch(JsonException e){throw new InvalidDataException("工程 JSON 无效或已损坏。",e);}
    }
}
