using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using Microsoft.Win32;
using MineChip.Desktop.Services;
using MineChip.Desktop.Views;
using static MineChip.Desktop.Views.Ui;

namespace MineChip.Desktop;

public partial class MainWindow
{
    internal void Status(string text,bool bad=false)
    {
        if(_active!=null&&!bad)return;
        StateText.Foreground=Brush(bad?"Error":"Sub");StateText.Text=text;StateText.ToolTip=text;
    }
    private void AddLog(string text)
    {
        if(_disposed)return;
        if(Log.Text.Length>110000)Log.Text=Log.Text[^65000..];
        Log.AppendText(text.TrimEnd()+"\r\n");
        Log.ScrollToEnd();
    }
    internal void Problem(string text)
    {
        Status(text,true);AddLog("×  "+text);
        ShowLog(true);JobLabel.Text="需要处理";JobLabel.Foreground=Brush("Error");
    }
    private void ShowLog(bool show)
    {
        _showLog=show;
        LogHeight.Height=new GridLength(show?Math.Max(116,Math.Min(218,ActualHeight*.24)):0);
        ConsoleArea.Visibility=Visible(show);
        LogCaption.Text=show?"收起输出":"构建输出";
    }
    private void ToggleLog(object sender,RoutedEventArgs e)=>ShowLog(!_showLog);
    private void StopJob(object sender,RoutedEventArgs e)=>_active?.Cancel();
    private async void JumpFromLog(object sender,MouseButtonEventArgs e)
    {
        if(Log.SelectionLength!=0)return;
        int index=Log.GetCharacterIndexFromPoint(e.GetPosition(Log),false);
        if(index<0)return;
        string text=Log.Text;
        int start=index==0?0:text.LastIndexOf('\n',index-1)+1;
        int end=text.IndexOf('\n',index);
        await Safe(()=>JumpToRtl(text[start..(end<0?text.Length:end)]));
    }
    internal async Task JumpToRtl(string message)
    {
        var location=RtlDiagnostics.FindLocation(message,_rtl.SourceNames,_rtl.EventMode);
        if(location is not { } pos)return;
        await Navigate("Code");
        _rtl.SelectSource(pos.Index);
        _rtl.Code.SelectLine(pos.Line);
        Status($"{_rtl.SourceNames[pos.Index]}   ·   第 {pos.Line} 行");
    }
    private void CopyLog(object sender,RoutedEventArgs e)
    {
        try {if(Log.Text.Length>0)Clipboard.SetText(Log.Text);}
        catch(Exception ex){Status(ex.Message,true);}
    }

    internal async Task<string> Run(string label,IEnumerable<string> args,string module="minechip",bool show=true)
    {
        if(_active!=null)throw new InvalidOperationException("前一项本地任务仍在运行。");
        var start=_env.Engine(args,module);
        using var cancel=new CancellationTokenSource();
        _active=cancel;
        _taskName=label;
        _time.Restart();
        _timer.Start();
        BusyBar.Visibility=Visibility.Visible;BusyBar.IsIndeterminate=true;
        StopBtn.Visibility=Visibility.Visible;
        JobLabel.Text=label;JobLabel.Foreground=Brush("Accent");
        StateText.Text=label+"…";StateText.Foreground=Brush("Accent");
        AddLog($"[{DateTime.Now:HH:mm:ss}]  {label}");
        if(show)ShowLog(true);
        UpdateActions();
        try
        {
            var log=show?new Progress<string>(AddLog):null;
            string output=await _jobs.ExecuteAsync(start,log,cancel.Token);
            AddLog($"✓  {label}    {_time.Elapsed.TotalSeconds:0.0} 秒");
            JobLabel.Text=label+" · 完成";
            return output;
        }
        catch(Exception e)
        {
            if(e is OperationCanceledException){JobLabel.Text="已取消";AddLog("任务已取消，先前的工程和世界保持原样。");}
            else {JobLabel.Text=label+" · 失败";JobLabel.Foreground=Brush("Error");}
            throw;
        }
        finally
        {
            _time.Stop();_timer.Stop();_active=null;
            BusyBar.IsIndeterminate=false;BusyBar.Visibility=Visibility.Collapsed;StopBtn.Visibility=Visibility.Collapsed;
            if(!_disposed){Status(JobLabel.Text);UpdateActions();}
        }
    }
    private bool DiscardRtl()
    {
        if(!_rtl.Modified||_env.Testing)return true;
        var decision=MessageBox.Show(this,"当前 RTL 有未保存的改动。先保存源文件吗？","MineChip",
            MessageBoxButton.YesNoCancel,MessageBoxImage.Question);
        return decision==MessageBoxResult.No||decision==MessageBoxResult.Yes&&_rtl.SaveAll();
    }

    internal void ProtectSource(string path)
    {
        var full=Path.GetFullPath(path);
        static string Under(string p)=>Path.TrimEndingDirectorySeparator(Path.GetFullPath(p))+Path.DirectorySeparatorChar;
        if(_all.Any(p=>full.StartsWith(Under(p.Folder),StringComparison.OrdinalIgnoreCase))||
           full.StartsWith(Under(Path.Combine(AppContext.BaseDirectory,"runtime")),StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("请选择工程证据目录和运行时之外的位置保存文件。");
    }

    private async void NewDraft(object sender,RoutedEventArgs e)=>await Safe(NewProject);
    private async Task NewProject()
    {
        if(!DiscardRtl())return;
        _rtl.Reset("",[]);
        _sidebarExplicit=false;
        DetachProject();
        await Navigate("Home");
    }
    private static bool IsRtl(string name)=>Path.GetExtension(name).ToLowerInvariant() is ".sv" or ".v";
    private void DetachProject()
    {
        _sourceOwner=null;_editingNew=true;
        _data=null;_sim=null;_bench=null;_loadedLayout=null;_queuedLocate=null;
        _skipSelect=true;Projects.SelectedItem=null;_skipSelect=false;
        ShowLog(false);
    }
    private async Task LoadRtl(string[] paths,bool writable=true,bool editor=false)
    {
        var saved=(!_rtl.HasFiles && _view=="Home")?new[]{"--objective","--clock-source","--effort","--io","--return-path"}
            .Select(k=>(key:k,value:_rtl.GetOption(k))).ToArray():[];
        _rtl.LoadSources(paths,writable);
        foreach(var choice in saved)_rtl.SetOption(choice.key,choice.value);
        DetachProject();
        await Navigate(editor?"Code":"Home");
    }
    private async Task StartSource()
    {
        if(!DiscardRtl())return;
        _rtl.Reset("top",[new RtlWorkbench.Unit("top.sv","module top (\r\n    input  wire a,\r\n    input  wire b,\r\n    output wire led\r\n);\r\n    assign led = a & b;\r\nendmodule\r\n")]);
        DetachProject();await Navigate("Code");_rtl.Code.Entry.Focus();
    }
    private void SaveSnapshot(object sender,RoutedEventArgs e)=>SaveSourceSnapshot();
    private void SaveSourceSnapshot()
    {
        if(!_rtl.HasFiles||_rtl.SnakeProject)return;
        try
        {
            var filename=ProjectItem.SafeTop(_rtl.Top)?_rtl.Top:"redstone";
            var dialog=new SaveFileDialog{
                Title="保存工程 · 在文件类型中选择是否打包依赖",
                Filter=_rtl.Portable?"便携工程（内嵌头文件、ROM 和 CSV）|*.minechip":"工程快照（外部依赖）|*.minechip|便携工程（内嵌头文件、ROM 和 CSV）|*.minechip",
                DefaultExt=".minechip",FileName=filename+".minechip",OverwritePrompt=true
            };
            if(dialog.ShowDialog(this)!=true)return;
            ProtectSource(dialog.FileName);
            bool portable=_rtl.Portable||dialog.FilterIndex==2;
            _rtl.SaveProjectFile(dialog.FileName,portable);
            Status((portable?"便携工程已保存  ·  ":"工程快照已保存  ·  ")+dialog.FileName);
        }
        catch(Exception e){Problem(e.Message);}
    }

    private void SaveRtl(object sender,RoutedEventArgs e)
    {
        try { if(_rtl.Save(true))Status("已保存 RTL 文件。"); }
        catch(Exception ex){Problem(ex.Message);}
    }
    private async Task CompileRtl()
    {
        if(_active!=null)throw new InvalidOperationException("请等待当前任务完成。");
        if(!_rtl.HasFiles)throw new InvalidOperationException("先添加 .sv 或 .v 源文件，再选择顶层模块。");
        if(_rtl.Top.Length==0)throw new InvalidOperationException("请选择或填写顶层模块。");
        var context=_env;var work=_rtl.Prepare(context);
        var old=_rtl.Code.Source;
        ProjectItem result;
        try
        {
            await Run("综合、布线与形式证明",work.Command,_rtl.SnakeProject?"examples.snake.build":"minechip");
            result=ProjectItem.TryOpen(work.Folder)??throw new InvalidDataException("未找到有效的编译结果。");
            if(result.State is not ("LAYOUT_PROVED" or "LOCAL_TERMINALS"))
                throw new InvalidDataException("编译器已返回，但没有找到有效的离线证明。");
            RunHistory.Record(work.Folder,result.State);
        }
        catch(Exception ex)
        {
            RunHistory.Record(work.Folder,ex is OperationCanceledException?"CANCELLED":"FAILED",ex.Message);
            throw;
        }
        if(_disposed||context!=_env)return;
        if(_rtl.Code.Source==old&&_view is "Code" or "Home")
        {
            ShowLog(false);
            _editingNew=false;_sourceOwner=result.Folder;
            await ReloadList(result.Folder,true);
        }
        else await ReloadList();
        Status($"已完成布局布线    ·    {_data?.Count:N0} 个方块    ·    选择右上角「导出版图」保存投影和 NBT");
    }
    private async void BuildRtl(object sender,RoutedEventArgs e)=>await Safe(CompileRtl);
    private async void OpenFile(object sender,RoutedEventArgs e)
    {
        var dialog=new OpenFileDialog{Multiselect=true,Title="打开本机文件",
            Filter="MineChip 支持的文件|*.sv;*.v;*.minechip;*.litematic;*.nbt;*.json;*.s;*.asm;*.hex;*.mem;*.bin|MineChip RTL 工程|*.minechip|RTL 源码|*.sv;*.v|方块版图|*.litematic;*.nbt|工程清单|*.json|指令镜像|*.s;*.asm;*.hex;*.mem;*.bin"};
        if(dialog.ShowDialog(this)==true)await Safe(()=>OpenMany(dialog.FileNames));
    }
    private async void OpenProjectFolder(object sender,RoutedEventArgs e)
    {
        var dialog=new OpenFolderDialog{Title="选择 MineChip 工程目录",Multiselect=false};
        if(dialog.ShowDialog(this)==true)await Safe(()=>OpenPathAsync(dialog.FolderName));
    }
    private void OnFileDrag(object sender,DragEventArgs e)
    {
        if(!e.Data.GetDataPresent(DataFormats.FileDrop))return;
        e.Effects=DragDropEffects.Copy;e.Handled=true;
    }
    private async void OnFileDrop(object sender,DragEventArgs e)
    {
        if(e.Data.GetData(DataFormats.FileDrop) is not string[] files)return;
        e.Handled=true;
        await Safe(()=>OpenMany(files));
    }
    private async Task OpenMany(string[] files)
    {
        if(_view=="Home" && _rtl.HasFiles && !_rtl.SnakeProject && files.All(IsRtl)){
            _rtl.AddSources(files);DetachProject();await Navigate("Home");return;
        }
        if(files.Length==1){await OpenPathAsync(files[0]);return;}
        if(!files.All(f=>Path.GetExtension(f).ToLowerInvariant() is ".sv" or ".v"))
            throw new ArgumentException("一次可打开一项工程或多个 RTL 文件。");
        if(!DiscardRtl())return;
        await LoadRtl(files);
    }
    private async Task OpenPathAsync(string input)
    {
        var path=Path.GetFullPath(input);
        if(File.Exists(path))
        {
            switch(Path.GetExtension(path).ToLowerInvariant())
            {
                case ".minechip":
                    if(!DiscardRtl())return;
                    _rtl.LoadProjectFile(path);DetachProject();await Navigate("Home");return;
                case ".s":case ".asm":case ".hex":case ".mem":case ".bin":
                    await Navigate("Flash");await _flash.LoadFile(path);return;
                case ".v":case ".sv":
                    if(!DiscardRtl())return;
                    await LoadRtl([path]);return;
                case ".litematic":case ".nbt":
                    var dest=_env.NewDirectory("view");
                    await Run("解析投影与方块实体",["preview",path,"--out",dest],"minechip.desktop");
                    ShowLog(false);path=dest;break;
                case ".json":
                    var spec=JsonFiles.Read(path,1024*1024);
                    if((spec.Text("format") is "minechip/hex-1" or "minechip/hex-2") && !(
                       Path.GetFileName(path)=="design.json"&&File.Exists(Path.Combine(Path.GetDirectoryName(path)!,"closure.json"))))
                    {
                        await CompileHex(path);return;
                    }
                    path=Path.GetDirectoryName(path)!;
                    if(Path.GetFileName(path)=="exports")path=Path.GetDirectoryName(path)!;
                    break;
                default:throw new ArgumentException("请选择 RTL、固件、投影、NBT 或 MineChip 工程。");
            }
        }
        var project=ProjectItem.TryOpen(path);
        if(project==null && Directory.Exists(path))
        {
            var sources=Directory.EnumerateFiles(path).Where(IsRtl).OrderBy(f=>f,StringComparer.OrdinalIgnoreCase).ToArray();
            if(sources.Length>0){if(DiscardRtl())await LoadRtl(sources);return;}
        }
        if(project==null)throw new InvalidDataException("未找到电路。请选择含 .sv、.v 源文件或 MineChip 版图的目录。");
        if(Selected?.Folder!=project.Folder && !DiscardRtl())return;
        _editingNew=false;
        _env.Recent.RemoveAll(p=>StringComparer.OrdinalIgnoreCase.Equals(p,project.Folder));
        _env.Recent.Insert(0,project.Folder);
        await ReloadList(project.Folder,true);
    }
    private async void RefreshProjects(object sender,RoutedEventArgs e)=>await Safe(()=>ReloadList());
    private async void OpenSettings(object sender,RoutedEventArgs e)=>await Safe(()=>Navigate("Settings"));
    private async void ShowExport(object sender,RoutedEventArgs e)
    {
        await Safe(async()=>{
            await Navigate(_view=="Export"?"Layout":"Export");
        });
    }

    private void Reveal(object sender,RoutedEventArgs e)
    {
        try{RevealPath(Selected?.Folder??_env.Home);}catch(Exception ex){Problem(ex.Message);}
    }
    internal void RevealPath(string folder)
    {
        if(!Directory.Exists(folder))throw new DirectoryNotFoundException(folder);
        if(_env.Testing)return;
        var start=new ProcessStartInfo{FileName=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows),"explorer.exe"),UseShellExecute=false};
        start.ArgumentList.Add(Path.GetFullPath(folder));Process.Start(start);
    }
    private async void RunChecks(object sender,RoutedEventArgs e)
    {
        if(_data!=null)await Safe(()=>VerifyOutputs(_data));
    }
    private ProjectItem? MasterFor(ProjectItem project)
    {
        if(!project.IsBurn)return project;
        var receipt=JsonFiles.Read(Path.Combine(project.Folder,"flash.json"));
        return _all.Where(p=>p.IsOpenBoard&&p.Top==project.Top)
                   .FirstOrDefault(p=>JsonFiles.Read(Path.Combine(p.Folder,"signoff.json")).Get("bindings").Text("route.json")==receipt.Text("route_sha256"));
    }
    internal async Task VerifyOutputs(DesignData info)
    {
        var project=info.Project;
        foreach(var asset in info.Files)await asset.VerifyAsync(CancellationToken.None);
        var master=MasterFor(project);
        if(master!=null)
        {
            List<string> args=["export",master.Folder,"--verify"];
            if(project.IsBurn)args.AddRange(["--burn",project.Folder]);
            await Run("逐方块复核投影与结构分片",args);
            if(info.IsDevice)
            {
                var mode=info.IsEvents?"events":info.IsHex?"hex":"link";
                await Run("复核器件、采样与等价证明",[mode,"verify",master.Folder]);
            }
        }
        else Status("导出文件摘要通过。未找到原始主板，未执行物理重组。");
    }

    private async Task SaveOutput(OutputFile file)
    {
        var extension=Path.GetExtension(file.Name);
        var dialog=new SaveFileDialog{FileName=file.Name,Filter=$"{file.Title}|*{extension}",
            DefaultExt=extension,OverwritePrompt=true,Title="保存"+file.Title};
        if(dialog.ShowDialog(this)!=true)return;
        ProtectSource(dialog.FileName);
        await file.CopyCheckedAsync(dialog.FileName,CancellationToken.None);
        Status("已保存并核对文件  ·  "+dialog.FileName);
    }
    private FrameworkElement ExportVariantOptions(DesignData data)
    {
        var versions=new[]{"26.4","1.21.4","1.21.1","1.20.4"};
        var version=Pick(versions,Math.Max(0,Array.IndexOf(versions,data.Manifest.Get("target").Text("java"))));
        version.Width=110;
        var rotation=Pick(["0°","90°","180°","270°"]);rotation.Width=90;
        var at=Input(data.Manifest.Coordinates("low"," "),"版图最低角 X Y Z");at.Width=168;
        var colors=Input("","可选，例如 blue_concrete=blue_wool，多个映射用空格分隔");
        var make=AsyncButton("另存施工副本…",async()=>{
            var coords=at.Text.Split(new[]{' ',','},StringSplitOptions.RemoveEmptyEntries);
            if(coords.Length!=3||coords.Any(x=>!int.TryParse(x,out _)))throw new ArgumentException("请输入最低角 X Y Z 三个整数。");
            var dialog=new OpenFolderDialog{Title="选择保存目录，将在其中新建施工副本"};
            if(dialog.ShowDialog(this)!=true)return;
            string folder=Path.Combine(dialog.FolderName,$"{data.Project.Top}-{versions[version.SelectedIndex]}-{Guid.NewGuid().ToString("N")[..6]}");
            ProtectSource(folder);
            List<string> args=["export",data.Project.Folder,"--out",folder,"--target-version",versions[version.SelectedIndex],
                "--rotate",(rotation.SelectedIndex*90).ToString(),"--at",..coords];
            foreach(var change in colors.Text.Split(' ',StringSplitOptions.RemoveEmptyEntries))args.Add("--replace="+change);
            if(data.Manifest.Text("state")=="parked-world")args.Add("--settled");
            await Run("生成施工副本",args);
            await Run("重组并复核施工副本",["export",data.Project.Folder,"--out",folder,"--verify"]);
            ShowLog(false);
            Status("已复核施工副本  ·  "+folder);
            RevealPath(folder);
        },"PrimaryButton");
        var settings=new WrapPanel();
        foreach(var pair in new[]{("Java 版本",(FrameworkElement)version),("顺时针",rotation),("最低角 X Y Z",at)})
            settings.Children.Add(Column(Text(pair.Item1,12,"Sub").Gap(bottom:5),pair.Item2).Gap(8,8,0,14));
        return Box(Column(Text("调整施工位置与材料",14,strong:true),settings,Text("替换色块（可选）",12,"Sub").Gap(3,5),
            Split(colors,make,gap:10),Text("例如 blue_concrete=blue_wool。另存到新目录，保留本次构建和签核。",12,"Sub").Gap(8)));
    }

    private async Task ExportAssets(DesignData data)
    {
        var project=data.Project;
        var master=MasterFor(project)??throw new InvalidOperationException("请先打开生成此镜像的主板。");
        List<string> args=["export",master.Folder];
        if(project.IsBurn)args.AddRange(["--burn",project.Folder]);
        if(project.State=="CLOSED")args.Add("--settled");
        await Run("按原始版图重新生成投影和 NBT",args);
        await ReloadList(project.Folder);ShowLog(false);
    }

    private bool AskGame(string label)
    {
        return !_env.Testing && MessageBox.Show(this,label,"Minecraft Java 26.4",
            MessageBoxButton.OKCancel,MessageBoxImage.Information)==MessageBoxResult.OK;
    }
    private async Task World(DesignData data)
    {
        var p=data.Project;
        var master=MasterFor(p)??throw new InvalidOperationException("未找到匹配的已验收主板。");
        if(p.IsBurn)
        {
            await Run("生成可加载的世界副本",["flash",master.Folder,"--out",p.Folder,"--world"]);
        }
        else
        {
            if(!AskGame("实机验收将启动本地 Java 26.4 隔离客户端。通过后生成独立的世界 ZIP，现有玩家存档保持原样。"))return;
            await Run("游戏实测与世界回读",["release",p.Folder,"--no-install"]);
        }
        await ReloadList(p.Folder);
    }
    internal async Task<JsonElement> AssembleText(string source,string profile)
    {
        var temp=Path.Combine(_env.Home,"build","desktop-scratch",Guid.NewGuid().ToString("N")+".S");
        JsonFiles.AtomicWrite(temp,source);
        try{return await AssembleFile(temp,profile);}
        finally{File.Delete(temp);}
    }
    internal async Task<JsonElement> AssembleFile(string path,string profile)
    {
        var raw=await Run("汇编与检查 64 个指令字",["assemble",path,"--profile",profile],"minechip.desktop",false);
        using var doc=JsonDocument.Parse(raw);return doc.RootElement.Clone();
    }
    internal async Task Burn(ProjectItem master,string source,string name,bool world)
    {
        var title=Path.GetFileNameWithoutExtension(name);
        if(!ProjectItem.SafeTop(title))title="firmware";
        var input=_env.NewDirectory(".image");
        var file=Path.Combine(input,title+".S");
        var dest=_env.NewDirectory("rom-"+title);
        JsonFiles.AtomicWrite(file,source);
        List<string> args=["flash",master.Folder,file,"--out",dest];
        if(world)args.Add("--world");
        try{await Run("烧录指令 ROM 与逐字回读",args);}
        finally{File.Delete(file);if(!Directory.EnumerateFileSystemEntries(input).Any())Directory.Delete(input);}
        await ReloadList(dest);ShowLog(false);await Navigate("Export");
    }
    private async void OnHotkey(object sender,KeyEventArgs e)
    {
        if(Keyboard.Modifiers==ModifierKeys.Control)
        {
            switch(e.Key)
            {
                case Key.O:OpenFile(this,new());break;
                case Key.N:NewDraft(this,new());break;
                case Key.B:ToggleSidebar(this,new());break;
                case Key.J:ShowLog(!_showLog);break;
                case Key.K:_hidden=false;ResizeView();Search.Focus();Search.SelectAll();break;
                case Key.S:
                    if(_view=="Code"||_view=="Flash")
                    {
                        try
                        {
                            if(_view=="Code")_rtl.Save(false);else _flash.Save();
                        }catch(Exception ex){Problem(ex.Message);}
                    }else return;
                    break;
                case Key.Enter:
                    if(_view is "Code" or "Home")await Safe(CompileRtl);
                    else if(_view=="Flash")await Safe(_flash.Assemble);
                    else return;
                    break;
                default:return;
            }
        }
        else if(Keyboard.Modifiers==(ModifierKeys.Control|ModifierKeys.Shift)&&e.Key==Key.S&&_view=="Code")SaveRtl(this,new());
        else if(Keyboard.Modifiers==(ModifierKeys.Control|ModifierKeys.Alt) && (e.Key==Key.S||e.SystemKey==Key.S) && _view is "Home" or "Code")SaveSourceSnapshot();
        else if(e.Key==Key.F5 && Keyboard.Modifiers==ModifierKeys.None)await Safe(()=>ReloadList());
        else return;
        e.Handled=true;
    }
}
