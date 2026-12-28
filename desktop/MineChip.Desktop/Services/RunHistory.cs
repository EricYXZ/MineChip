using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using Microsoft.VisualBasic.FileIO;

namespace MineChip.Desktop.Services;

/// <summary>A project owns a set of immutable run directories. Old flat builds remain readable.</summary>
internal static class RunHistory
{
    private const string Format="minechip/desktop-run-1";
    private static readonly Regex Key=new(@"^[A-Za-z_][A-Za-z0-9_]{0,39}-[0-9a-f]{12}\z");
    private static readonly Regex Run=new(@"^[0-9]{8}-[0-9]{6}-[0-9a-f]{10}\z");
    internal static bool ValidKey(string name)=>Key.IsMatch(name);

    internal static string ProjectKey(string top,string? source)
    {
        var slug=ProjectItem.SafeTop(top)?top:"design";
        var salt=source==null?Guid.NewGuid().ToString("N"):Path.GetFullPath(source).ToUpperInvariant();
        var hash=Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(salt))).ToLowerInvariant();
        return slug[..Math.Min(40,slug.Length)]+"-"+hash[..12];
    }

    internal static string? Group(string folder)
    {
        var dir=new DirectoryInfo(folder);
        if(dir.Parent?.Name!="runs"||dir.Parent.Parent is not DirectoryInfo project||
            !ValidKey(project.Name)||!Run.IsMatch(dir.Name))return null;
        return project.Name;
    }

    private static bool Plain(DirectoryInfo dir)=>dir.Exists&&!dir.Attributes.HasFlag(FileAttributes.ReparsePoint);
    internal static string Allocate(DesktopContext env,string key)
    {
        if(!ValidKey(key))throw new InvalidDataException("无效的工程标识。");
        var home=Directory.CreateDirectory(env.Output);
        if(!Plain(home))throw new InvalidDataException("构建目录不能是链接。");
        var project=home.CreateSubdirectory(key);
        if(!Plain(project))throw new InvalidDataException("工程目录不能是链接。");
        var runs=project.CreateSubdirectory("runs");
        if(!Plain(runs))throw new InvalidDataException("构建历史目录不能是链接。");
        return Path.Combine(runs.FullName,$"{DateTime.Now:yyyyMMdd-HHmmss}-{Guid.NewGuid().ToString("N")[..10]}");
    }

    internal static void Record(string folder,string state,string? problem=null)
    {
        if(Group(folder) is not string key||!File.Exists(Path.Combine(folder,"desktop-project.json")))return;
        JsonFiles.AtomicWrite(Path.Combine(folder,"desktop-run.json"),JsonSerializer.Serialize(new{
            format=Format,projectKey=key,id=Path.GetFileName(folder),status=state,
            updated=DateTimeOffset.UtcNow,reason=problem is null?null:problem[..Math.Min(3000,problem.Length)]}));
    }

    internal sealed record Entry(string Folder,string Key,string Top,string Status,string Reason)
    {
        public string Id=>Path.GetFileName(Folder);
        public string Time=>$"{Id[..4]}-{Id[4..6]}-{Id[6..8]}  {Id[9..11]}:{Id[11..13]}:{Id[13..15]}";
        public override string ToString()=>$"{Time}  ·  {Id[^6..]}";
    }

    internal static List<Entry> List(DesktopContext env,string? group=null)
    {
        var result=new List<Entry>();
        var root=new DirectoryInfo(env.Output);
        if(!Plain(root))return result;
        foreach(var project in root.EnumerateDirectories().Where(d=>ValidKey(d.Name)&&(group==null||d.Name==group)&&Plain(d)))
        {
            var runs=new DirectoryInfo(Path.Combine(project.FullName,"runs"));
            if(!Plain(runs))continue;
            foreach(var dir in runs.EnumerateDirectories().Where(d=>Run.IsMatch(d.Name)&&Plain(d)))
            {
                var stamp=JsonFiles.Read(Path.Combine(dir.FullName,"desktop-run.json"),16384);
                if(stamp.Text("format")!=Format||stamp.Text("projectKey")!=project.Name||stamp.Text("id")!=dir.Name)continue;
                var draft=JsonFiles.Read(Path.Combine(dir.FullName,"desktop-project.json"));
                if(draft.Text("projectKey")!=project.Name||!ProjectItem.SafeTop(draft.Text("top")))continue;
                string status=stamp.Text("status");
                if(status is "LAYOUT_PROVED" or "LOCAL_TERMINALS" or "CLOSED")
                    status=JsonFiles.Read(Path.Combine(dir.FullName,"closure.json")).Text("status",status);
                result.Add(new Entry(dir.FullName,project.Name,draft.Text("top"),status,stamp.Text("reason")));
            }
        }
        return result.OrderByDescending(x=>x.Id,StringComparer.Ordinal).ToList();
    }

    // Never delete imported directories, old flat layouts, worlds, links, in-progress
    // work or the newest successful run. Only move marked generated runs to the bin.
    internal static List<Entry> Retirable(DesktopContext env,string key,IEnumerable<string?> keep)
    {
        var protectedDirs=keep.OfType<string>().ToHashSet(StringComparer.OrdinalIgnoreCase);
        var histories=List(env,key);
        var newest=histories.FirstOrDefault(r=>r.Status is "LAYOUT_PROVED" or "CLOSED" or "LOCAL_TERMINALS");
        if(newest!=null)protectedDirs.Add(newest.Folder);
        return histories.Skip(1).Where(e=>!protectedDirs.Contains(e.Folder)
            &&e.Status is "LAYOUT_PROVED" or "LOCAL_TERMINALS" or "FAILED" or "CANCELLED"
            &&!File.Exists(Path.Combine(e.Folder,e.Top+".zip"))
            &&!File.Exists(Path.Combine(e.Folder,"flash.json"))).ToList();
    }

    internal static void Recycle(DesktopContext env,string key,IEnumerable<string?> keep,IReadOnlyList<Entry> selected)
    {
        var allowed=Retirable(env,key,keep).ToHashSet();
        foreach(var entry in selected)
        {
            if(!allowed.Contains(entry))throw new IOException("构建记录已变化，请刷新历史后重试。");
            var stack=new Stack<DirectoryInfo>();stack.Push(new DirectoryInfo(entry.Folder));
            while(stack.TryPop(out var dir))
            {
                if(!Plain(dir))throw new IOException("跳过包含链接的构建。");
                foreach(var item in dir.EnumerateFileSystemInfos())
                {
                    if(item.Attributes.HasFlag(FileAttributes.ReparsePoint))
                        throw new IOException("跳过包含链接的构建。");
                    if(item is DirectoryInfo sub)stack.Push(sub);
                }
            }
            FileSystem.DeleteDirectory(entry.Folder,UIOption.OnlyErrorDialogs,RecycleOption.SendToRecycleBin);
        }
    }
}
