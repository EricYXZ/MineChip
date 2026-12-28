using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;
using System.Text.Json;

namespace MineChip.Desktop.Services;

internal sealed class DesktopContext
{
    public string Home { get; }
    public string Code { get; }
    public string Output => Path.Combine(Home, "build", "desktop-projects");
    public string Python { get; }
    public string Samples => Path.Combine(Code, "examples");
    public string FrozenBoard => Path.Combine(AppContext.BaseDirectory, "samples", "snake");
    public string RouterDirectory => Path.Combine(AppContext.BaseDirectory, "runtime", "routers");
    public bool Packaged { get; }
    public bool CanCompile => File.Exists(Python) && File.Exists(Path.Combine(Code,"src","minechip","__main__.py"));
    public static string SettingsPath => Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "MineChip", "desktop.json");
    public string? ProjectOnLaunch { get; init; }
    public bool Testing { get; init; }
    public bool ReadSettings { get; init; }
    public bool CustomWorkspace { get; }
    public List<string> Recent { get; } = [];
    public string? LastProject { get; private set; }
    public double SavedWidth { get; private set; }
    public double SavedHeight { get; private set; }
    public bool Maximized { get; private set; }

    private static string? FindRepo(string start)
    {
        for (var p = new DirectoryInfo(start); p != null; p = p.Parent)
            if (File.Exists(Path.Combine(p.FullName, "pyproject.toml")) &&
                File.Exists(Path.Combine(p.FullName, "src","minechip", "cli.py"))) return p.FullName;
        return null;
    }

    private DesktopContext(string home, string code, string python, bool packaged, bool custom)
    {
        Home = Path.GetFullPath(home);
        Code = Path.GetFullPath(code);
        Python = python;
        Packaged = packaged;
        CustomWorkspace = custom;
    }

    public static DesktopContext Create(string[] args)
    {
        string? Value(string flag)
        {
            var index = Array.IndexOf(args, flag);
            return index < 0 || index+1 >= args.Length ? null : args[index+1];
        }
        var app = AppContext.BaseDirectory;
        var repo = FindRepo(app);
        var runtime = Path.Combine(app, "runtime");
        var python = Path.Combine(runtime, "python", "python.exe");
        var packaged = File.Exists(python);
        var code = packaged ? Path.Combine(runtime, "Code") : repo ?? FindRepo(Environment.CurrentDirectory)
            ?? Environment.GetEnvironmentVariable("MINECHIP_SOURCE") ?? Environment.CurrentDirectory;
        if (!packaged)
        {
            var configured = Environment.GetEnvironmentVariable("MINECHIP_PYTHON");
            python = new[] { configured, Path.Combine(code, ".venv", "Scripts", "python.exe"),
                Path.Combine(code, "build", "ember", "pure-env", "Scripts", "python.exe") }
                .FirstOrDefault(p => !string.IsNullOrWhiteSpace(p) && Path.IsPathFullyQualified(p) && File.Exists(p)) ?? "";
        }
        var test = args.Contains("--self-test") || args.Contains("--capture");
        var explicitHome = Value("--workspace") ?? Environment.GetEnvironmentVariable("MINECHIP_WORKSPACE");
        var settings = test ? default : JsonFiles.Read(SettingsPath);
        var remembered = settings.Text("Workspace");
        if (!Directory.Exists(remembered)) remembered = "";
        var defaultHome = repo ?? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "MineChip");
        var home = explicitHome ?? (remembered == "" ? defaultHome : remembered);
        var open = Value("--open") ?? (args.Length==1 && !args[0].StartsWith('-') ? args[0] : null);
        var context = new DesktopContext(home,code,python,packaged,explicitHome!=null) {
            Testing=test, ProjectOnLaunch=open, ReadSettings=!test,
        };
        context.ApplySettings(settings);
        return context;
    }

    public DesktopContext ChangeWorkspace(string home)
    {
        return new DesktopContext(home, Code, Python, Packaged, false){Testing=Testing, ReadSettings=ReadSettings};
    }

    private void ApplySettings(JsonElement data)
    {
        SavedWidth = data.Number("Width");
        SavedHeight = data.Number("Height");
        Maximized = data.Get("Maximized").ValueKind == JsonValueKind.True;
        if (!string.Equals(data.Text("Workspace"),Home,StringComparison.OrdinalIgnoreCase)) return;
        LastProject = data.Text("Project");
        foreach (var entry in data.List("Recent"))
            if (entry.ValueKind == JsonValueKind.String && entry.GetString() is string path && Directory.Exists(path))
                Recent.Add(path);
    }

    public void SaveSettings(string? project, double width, double height, bool maximized)
    {
        if(!ReadSettings || Testing) return;
        var data=new{Workspace=Home, Project=project, Recent=Recent.Take(25), Width=width, Height=height,Maximized=maximized};
        try { JsonFiles.AtomicWrite(SettingsPath, JsonSerializer.Serialize(data)); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { /* Settings are optional. */ }
    }

    public static string Resource(string name)
    {
        using var file = Assembly.GetExecutingAssembly().GetManifestResourceStream("MineChip.Desktop."+name)
            ?? throw new FileNotFoundException("找不到随附示例 "+name);
        using var reader = new StreamReader(file);
        return reader.ReadToEnd();
    }

    public string NewDirectory(string name)
    {
        Directory.CreateDirectory(Output);
        return Path.Combine(Output,$"{name}-{DateTime.Now:yyyyMMdd-HHmmss}-{Guid.NewGuid().ToString("N")[..6]}");
    }

    public ProcessStartInfo Engine(IEnumerable<string> argv, string module = "minechip")
    {
        if (!CanCompile) throw new InvalidOperationException("没有找到随附的 Python 后端。请将桌面程序和 runtime 目录一起解压。");
        Directory.CreateDirectory(Home);
        var start = new ProcessStartInfo {
            FileName=Python, UseShellExecute=false, CreateNoWindow=true, WorkingDirectory=Home,
            RedirectStandardOutput=true,RedirectStandardError=true,RedirectStandardInput=true,
            StandardOutputEncoding=Encoding.UTF8, StandardErrorEncoding=Encoding.UTF8
        };
        foreach (var arg in new[]{"-B","-X","utf8","-u","-P","-m",module}.Concat(argv))
            start.ArgumentList.Add(arg);
        var env=start.Environment;
        env.Remove("PYTHONHOME");
        if(!Testing) env.Remove("MINECHIP_PORTABLE_ROUTERS");
        env["MINECHIP_WORKSPACE"]=Home;
        env["MINECHIP_DESKTOP"]="1";
        env["PYTHONPATH"]=Path.Combine(Code,"src")+Path.PathSeparator+Code;
        env["PYTHONNOUSERSITE"]="1";
        env["PYTHONUTF8"]="1";
        env["PYTHONIOENCODING"]="utf-8";
        env["PYTHONSAFEPATH"]="1";
        env["OPENBLAS_NUM_THREADS"]="1";
        env["OMP_NUM_THREADS"]="1";
        env["MKL_NUM_THREADS"]="1";
        if (Packaged) env["MINECHIP_PORTABLE_ROUTERS"]=RouterDirectory;
        return start;
    }
}

internal static class JsonFiles
{
    public static JsonElement Read(string file, long limit = 9_000_000)
    {
        if (!File.Exists(file)) return default;
        try {
            var f = new FileInfo(file);
            if(f.Length>limit || f.Length==0) return default;
            using var stream = new FileStream(file,FileMode.Open,FileAccess.Read,FileShare.ReadWrite | FileShare.Delete);
            using var json=JsonDocument.Parse(stream);
            return json.RootElement.Clone();
        }
        catch(Exception e) when(e is IOException or JsonException or UnauthorizedAccessException) {return default;}
    }
    public static JsonElement Get(this JsonElement element, string key) =>
        element.ValueKind==JsonValueKind.Object && element.TryGetProperty(key, out var result) ? result : default;
    public static string Text(this JsonElement element,string key,string fallback="") =>
        element.Get(key).ValueKind==JsonValueKind.String ? element.Get(key).GetString() ?? fallback : fallback;
    public static double Number(this JsonElement element,string key,double fallback=0) =>
        element.Get(key).ValueKind==JsonValueKind.Number && element.Get(key).TryGetDouble(out var v) && double.IsFinite(v) ? v : fallback;
    public static long Int(this JsonElement element,string key,long fallback=0) =>
        element.Get(key).ValueKind==JsonValueKind.Number && element.Get(key).TryGetInt64(out var v) ? v : fallback;
    public static IEnumerable<JsonElement> List(this JsonElement element, string key) =>
        element.Get(key).ValueKind==JsonValueKind.Array ? element.Get(key).EnumerateArray() : [];
    public static string Coordinates(this JsonElement element, string key, string divider=", ") =>
        string.Join(divider, element.List(key).Select(i => i.ToString()));

    public static void AtomicWrite(string path,string content)
    {
        string folder = Path.GetDirectoryName(Path.GetFullPath(path))!;
        Directory.CreateDirectory(folder);
        var temp=Path.Combine(folder,".write-"+Guid.NewGuid().ToString("N")+".tmp");
        try
        {
            using (var file = new FileStream(temp,FileMode.CreateNew,FileAccess.Write,FileShare.None))
            using (var writer = new StreamWriter(file,new UTF8Encoding(false))) writer.Write(content);
            File.Move(temp,path,true);
        }
        finally { if(File.Exists(temp)) File.Delete(temp); }
    }
}
