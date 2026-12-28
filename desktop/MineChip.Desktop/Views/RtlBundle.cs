using System.IO;
using System.Text;
using System.Text.Json;

namespace MineChip.Desktop.Views;

/// <summary>Portable dependencies stay in memory until an explicit build into a fresh run.</summary>
internal sealed record RtlBundle(Dictionary<string,byte[]> Files,string TraceName,byte[]? Trace)
{
    private const int MaxAsset=4*1024*1024,MaxTotal=12*1024*1024,MaxCount=512;
    private static readonly UTF8Encoding Utf8=new(false,true);
    private static bool SafePart(string part)=>part.Length is >0 and <=150&&part is not ("." or "..")
        &&part==part.Trim()&&!part.EndsWith('.')&&!RtlProjectFile.IsDevice(part)
        &&part.IndexOfAny(Path.GetInvalidFileNameChars())<0;

    internal static void CheckName(string key,bool trace=false)
    {
        var parts=key.Split('/');
        if(key.Length>512||key.Contains('\\')||Path.IsPathRooted(key)||parts.Length>32||!parts.All(SafePart)
            ||(trace?(parts.Length!=1||!key.EndsWith(".csv",StringComparison.OrdinalIgnoreCase)):
                Path.GetExtension(key).ToLowerInvariant() is not (".svh" or ".vh" or ".inc" or ".hex" or ".mem" or ".memh" or ".memb" or ".v" or ".sv")))
            throw new InvalidDataException("便携工程包含不安全的依赖路径或不支持的文件类型。");
    }

    internal static byte[] ReadLocal(string path)
    {
        if(File.GetAttributes(path).HasFlag(FileAttributes.ReparsePoint))
            throw new InvalidDataException("请使用普通本地文件打包依赖。");
        using var stream=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.Read);
        if(stream.Length>MaxAsset)throw new InvalidDataException("单个便携依赖不能超过 4 MiB。");
        var bytes=new byte[stream.Length];stream.ReadExactly(bytes);
        return bytes;
    }

    private static void CheckData(byte[] data,ref long total)
    {
        total+=data.Length;
        if(data.Length>MaxAsset||total>MaxTotal)
            throw new InvalidDataException("便携依赖单个限 4 MiB，合计限 12 MiB。");
        if(data.Contains((byte)0))throw new InvalidDataException("便携工程只支持 UTF-8 文本依赖。");
        try {Utf8.GetCharCount(data);}
        catch(DecoderFallbackException){throw new InvalidDataException("便携工程只支持 UTF-8 文本依赖。");}
    }

    private void Check(IEnumerable<string> sources)
    {
        if(Files.Count>MaxCount)throw new InvalidDataException("依赖文件超过 512 个。");
        var all=new HashSet<string>(sources,StringComparer.OrdinalIgnoreCase);
        long total=0;
        foreach(var (key,data) in Files)
        {
            CheckName(key);
            if(!all.Add(key))throw new InvalidDataException("依赖路径重复或覆盖了 RTL 源文件。");
            CheckData(data,ref total);
        }
        foreach(var key in Files.Keys)
            for(int i=key.IndexOf('/');i>=0;i=key.IndexOf('/',i+1))
                if(all.Contains(key[..i]))throw new InvalidDataException("工程文件与目录名称冲突。");
        if(Trace!=null){CheckName(TraceName,true);CheckData(Trace,ref total);}
        else if(TraceName.Length!=0)throw new InvalidDataException("缺少内嵌 CSV 激励。");
    }

    internal static RtlBundle Create(IReadOnlyList<RtlWorkbench.Unit> files,RtlOptions options,RtlBundle? previous)
    {
        var dirs=options.IncludeDirs().Concat(files.Select(f=>Path.GetDirectoryName(f.SourcePath)).OfType<string>()).ToArray();
        var assets=RtlSources.Dependencies(files,dirs,true,previous?.Files);
        var path=options.Get("--trace");
        byte[]? trace=path.Length==0?null:options.TraceContent??ReadLocal(path);
        var result=new RtlBundle(assets,Path.GetFileName(path),trace);
        result.Check(files.Select(f=>f.Name));
        return result;
    }

    internal object Encode()=>new {files=Files,traceName=TraceName,trace=Trace};
    internal static RtlBundle? Decode(JsonElement element,IEnumerable<string> sources)
    {
        if(element.ValueKind is JsonValueKind.Null or JsonValueKind.Undefined)return null;
        if(element.ValueKind!=JsonValueKind.Object||!element.TryGetProperty("files",out var list)||
           list.ValueKind!=JsonValueKind.Object||!element.TryGetProperty("traceName",out var name)||
           name.ValueKind!=JsonValueKind.String||!element.TryGetProperty("trace",out var csv))
            throw new InvalidDataException("无效的便携工程依赖清单。");
        static byte[] Bytes(JsonElement value)
        {
            if(value.ValueKind!=JsonValueKind.String||!value.TryGetBytesFromBase64(out var bytes)||bytes.Length>MaxAsset)
                throw new InvalidDataException("依赖文件损坏或超过 4 MiB。");
            return bytes;
        }
        var files=new Dictionary<string,byte[]>(StringComparer.OrdinalIgnoreCase);
        foreach(var asset in list.EnumerateObject())
        {
            CheckName(asset.Name);
            if(files.Count>=MaxCount||!files.TryAdd(asset.Name,Bytes(asset.Value)))
                throw new InvalidDataException("依赖重复或超过 512 个。");
        }
        var result=new RtlBundle(files,name.GetString()!,csv.ValueKind==JsonValueKind.Null?null:Bytes(csv));
        result.Check(sources);
        return result;
    }

    internal static void Stage(string directory,IReadOnlyDictionary<string,byte[]> assets)
    {
        foreach(var (key,bytes) in assets)
        {
            CheckName(key);
            var parts=key.Split('/');
            string folder=directory;
            foreach(var part in parts[..^1])
            {
                folder=Path.Combine(folder,part);
                var info=Directory.CreateDirectory(folder);
                if(info.Attributes.HasFlag(FileAttributes.ReparsePoint))throw new IOException("依赖目录不能是链接。");
            }
            using var stream=new FileStream(Path.Combine(folder,parts[^1]),FileMode.CreateNew,FileAccess.Write,FileShare.None);
            stream.Write(bytes);
        }
    }
}
