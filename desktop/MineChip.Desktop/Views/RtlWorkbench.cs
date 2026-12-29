using System.IO;
using System.Text;
using System.Text.Json;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using Microsoft.Win32;
using MineChip.Desktop.Services;
using static MineChip.Desktop.Views.Ui;

namespace MineChip.Desktop.Views;

/// <summary>Ordered, in-memory translation units. Only an explicit save writes a user's source file.</summary>
internal sealed class RtlWorkbench : Grid
{
    internal sealed class Unit(string name,string content,string? original=null)
    {
        public string Name {get;set;}=name;
        public string Content {get;set;}=content;
        public string Saved {get;set;}=content;
        // A project snapshot may be newer than the explicitly opened source on disk.
        internal string DiskContent {get;set;}=content;
        public string Initial {get;}=content;
        public string? Original {get;set;}=original;
        public string? SourcePath {get;set;}=original;
        internal int Selection,Length;
        internal double HorizontalOffset,VerticalOffset;
        internal int Position;
        internal bool Dirty=>Content!=Saved;
        public override string ToString()
        {
            var file=Name.Length<=38?Name:Name[..21]+"…"+Name[^14..];
            return $"{Position}   {(Dirty?"* ":"")}{file}";
        }
    }

    private readonly List<Unit> _files=[];
    private Unit? _active;
    private RtlBundle? _bundle;
    internal bool Portable=>_bundle!=null;
    internal bool EventMode=>!SnakeProject&&_settings.EventMode;
    internal string ProjectKey {get;private set;}="";
    private readonly ComboBox _units=Pick([]);
    private readonly TextBox _top=Input();
    private readonly RtlOptions _settings=new();
    private readonly FrameworkElement _editFiles,_generic,_boardHost;
    private readonly Button _earlier,_later,_remove;
    private readonly TextBlock _sourceInfo=Text("",12,"Sub",wrap:false);
    private readonly TextBlock _plan=Text("",12,"Sub");
    private readonly CheckBox _reuse=new(){Content="复用已验证布线",IsChecked=true,
        Foreground=Brush("Main"),Margin=new Thickness(0,15,0,8)};
    private bool _programmatic;
    private static readonly string[] BoardUnits=["board.sv","profile.sv","VexRiscv_snake.v"];
    public bool SnakeProject {get;private set;}
    public readonly CodeEditor Code=new();
    public event Action? StateChanged;
    public string Top=>_top.Text.Trim();
    public bool Modified=>_files.Any(f=>f.Dirty);
    public string? SourceProject {get;private set;}
    public bool HasFiles=>_files.Count!=0;
    internal IReadOnlyList<string> SourceNames=>_files.Select(f=>f.Name).ToArray();
    internal IReadOnlyList<string> DiscoveredModules=>RtlSources.Discover(_files).Select(m=>m.Name).Distinct().ToArray();
    internal int ActiveIndex=>_active==null?-1:_files.IndexOf(_active);
    internal void SetTop(string name)=>_top.Text=name;
    internal void SetOption(string cliOption,string value)=>_settings.Set(cliOption,value);
    internal string GetOption(string cliOption)=>_settings.Get(cliOption);

    public RtlWorkbench()
    {
        _units.ItemsSource=_files;
        _units.FontFamily=Token<System.Windows.Media.FontFamily>("MonoUI");
        AutomationProperties.SetName(_units,"RTL 编译顺序");
        AutomationProperties.SetAutomationId(_units,"rtl-sources");
        _units.SelectionChanged+=(_,_)=>{
            if(!_programmatic&&_units.SelectedItem is Unit unit)SelectSource(_files.IndexOf(unit));
        };
        var add=Button("添加",AddMore,"BaseButton","添加 .sv 或 .v 文件，按列表顺序编译");
        _earlier=Button("↑",()=>MoveSource(-1),"BaseButton","将当前文件提前编译");
        _later=Button("↓",()=>MoveSource(1),"BaseButton","将当前文件推后编译");
        _remove=Button("移除",RemoveCurrent,"FlatButton","仅移出编译清单，保留磁盘文件");
        _editFiles=Horizontal(add,_earlier,_later,_remove);
        foreach(var button in new[]{add,_earlier,_later,_remove})
        {
            button.Margin=new Thickness(3,0,0,0);
            button.Padding=new Thickness(8,4,8,4);
        }
        _earlier.Width=_later.Width=33;
        var header=Split(_units,_editFiles,gap:3);
        var editor=Rows(Code,Box(header.Gap(8,8,9,9),0,false,"Panel",0));
        var select=Button("选择",()=>OpenModuleList(),"BaseButton","从全部编译单元选择顶层，并跳到声明行");
        select.Padding=new Thickness(9,4,9,4);
        AutomationProperties.SetName(_top,"顶层模块");
        AutomationProperties.SetAutomationId(_top,"rtl-top");
        _top.ToolTip="可直接输入模块名，或从全部源文件中选择声明。";
        var module=Column(Split(Text("顶层模块",14,strong:true),_sourceInfo,gap:5).Gap(2,7),
            Split(_top,select,gap:5).Gap(0,11));
        _generic=Rows(_settings,module);
        _boardHost=Scroll(Column(Text("处理器主板",16,strong:true),Text("VexRiscv  /  16 × 16 红石灯",12,"Accent",true).Gap(6,10),
            Text("源文件清单包含顶层、指令接口和处理器。修改后会在新目录重新生成电路。",13,"Sub").Gap(6),
            Rule(15),Text("固定配置",14,strong:true),Pair("存储器","64 × 32 ROM"),
            Pair("布线","Cut 4D  /  H 树"),Pair("优化","低更新量"),_reuse,_plan,Rule(15),
            Text("只更新指令时，可在 ROM 烧录器中保留已有处理器和布线。",13,"Sub").Gap(6)));
        var side=new Grid();
        side.Children.Add(_generic);
        side.Children.Add(_boardHost);
        var formHost=Box(side.Gap(11,6,12,9),0,true,"Panel",0);
        var layout=Split(editor,formHost,298,4);
        Children.Add(layout);
        SizeChanged+=(_,e)=>{
            double width=e.NewSize.Width;
            layout.ColumnDefinitions[2].Width=new GridLength(width<800?256:width<1000?280:304);
            _earlier.Width=_later.Width=width<760?28:33;
            add.Padding=_remove.Padding=new Thickness(width<760?5:9,4,width<760?5:9,4);
        };
        Code.Changed+=()=>{
            if(_programmatic||_active==null)return;
            bool wasDirty=_active.Dirty;
            _active.Content=Code.Source;
            if(wasDirty!=_active.Dirty)RefreshUnits();
            UpdateBoardPlan();
            StateChanged?.Invoke();
        };
        _top.TextChanged+=(_,_)=>{if(!_programmatic)StateChanged?.Invoke();};
        Reset("",[]);
    }

    private void OpenModuleList()
    {
        var modules=RtlSources.Discover(_files);
        var list=new StackPanel();
        var popup=new Popup{PlacementTarget=_top,Placement=PlacementMode.Bottom,StaysOpen=false};
        if(modules.Count==0)
            list.Children.Add(Text("未发现模块声明，可直接输入顶层。",12,"Sub").Gap(7,7,8,8));
        foreach(var location in modules)
        {
            var file=_files[location.Index];
            var button=Button("",()=>{
                popup.IsOpen=false;
                SetTop(location.Name);
                SelectSource(location.Index);
                Code.SelectLine(location.Line);
            },location.Name==Top?"BaseButton":"FlatButton",file.SourcePath??file.Name);
            button.HorizontalContentAlignment=HorizontalAlignment.Stretch;
            button.Content=Column(Text(location.Name,13,"Main",true,true,false),
                Text($"{file.Name}  ·  第 {location.Line} 行",11.5,"Sub",wrap:false).Gap(2));
            list.Children.Add(button);
        }
        var scroll=Scroll(list);
        scroll.MaxHeight=305;
        var panel=Box(scroll,4,true,"Panel",0);
        panel.Width=Math.Max(226,_generic.ActualWidth);
        popup.Child=panel;
        popup.IsOpen=true;
    }

    private void RefreshUnits()
    {
        bool previous=_programmatic;
        _programmatic=true;
        try
        {
            for(int i=0;i<_files.Count;i++)_files[i].Position=i+1;
            _units.Items.Refresh();
            _units.SelectedItem=_active;
            _units.ToolTip=_active?.SourcePath??_active?.Name??"添加 .sv 或 .v 源文件";
            _sourceInfo.Text=$"{_files.Count} 个源文件";
            _earlier.IsEnabled=ActiveIndex>0;
            _later.IsEnabled=ActiveIndex>=0&&ActiveIndex<_files.Count-1;
            _remove.IsEnabled=_files.Count>1;
            _units.IsEnabled=HasFiles;
            Code.Entry.IsReadOnly=!HasFiles;
        }
        finally{_programmatic=previous;}
    }

    internal void SelectSource(int index)
    {
        if(index<0||index>=_files.Count)throw new ArgumentOutOfRangeException(nameof(index));
        var unit=_files[index];
        if(_active!=unit)
        {
            if(_active!=null)
            {
                _active.Selection=Code.Entry.SelectionStart;
                _active.Length=Code.Entry.SelectionLength;
                _active.HorizontalOffset=Code.Entry.HorizontalOffset;
                _active.VerticalOffset=Code.Entry.VerticalOffset;
            }
            _programmatic=true;
            try
            {
                _active=unit;
                Code.Source=unit.Content;
                Code.SetLanguage(unit.Name);
                Code.Entry.Select(unit.Selection,unit.Length);
                Code.Entry.ScrollToHorizontalOffset(unit.HorizontalOffset);
                Code.Entry.ScrollToVerticalOffset(unit.VerticalOffset);
            }
            finally{_programmatic=false;}
        }
        RefreshUnits();
        StateChanged?.Invoke();
    }

    internal void MoveSource(int delta)
    {
        int index=ActiveIndex,target=index+delta;
        if(SnakeProject||index<0||target<0||target>=_files.Count||index==target)return;
        _files.RemoveAt(index);
        _files.Insert(target,_active!);
        RefreshUnits();
        StateChanged?.Invoke();
    }

    private void UpdateBoardPlan()
    {
        if(!SnakeProject)return;
        var changed=_files.Any(f=>f.Content!=f.Initial);
        _reuse.IsEnabled=!changed&&File.Exists(Path.Combine(SourceProject!,"route.json"));
        _plan.Text=changed?"RTL 已修改。将重新证明、布局和布线，请保留主板接口。":
            _reuse.IsEnabled?"复用前会核对源码、逻辑连接和方块坐标。取消勾选可重新搜索布线。":"当前工程没有可复用的布线记录。";
    }

    public void Reset(string name,IEnumerable<Unit> files,string? sourceProject=null,JsonElement recipe=default,bool snake=false)
    {
        var staged=files.ToList();
        ValidateNames(staged);
        _programmatic=true;
        try
        {
            SourceProject=sourceProject;
            _bundle=null;
            ProjectKey=(sourceProject==null?null:RunHistory.Group(sourceProject))??RunHistory.ProjectKey(name,staged.FirstOrDefault()?.SourcePath);
            _active=null;
            SnakeProject=snake;
            _generic.Visibility=_editFiles.Visibility=Visible(!snake);
            _boardHost.Visibility=Visible(snake);
            _reuse.IsChecked=true;
            _files.Clear();
            _files.AddRange(staged);
            _top.Text=name;
            UpdateBoardPlan();
            var desktop=sourceProject==null?default:JsonFiles.Read(Path.Combine(sourceProject,"desktop-project.json"));
            _settings.Restore(recipe,desktop,sourceProject);
            if(sourceProject==null&&!snake&&RtlSources.SuggestEvents(staged))
            {
                _settings.Set("--clock-domains","true");
                if(name is "bulb_bank" or "soc_banks" or "soc_mailbox")_settings.Set("--mapper","bulb");
                if(name is "soc_banks" or "soc_mailbox")_settings.Set("--clock-source","ring");
            }
            if(!HasFiles)Code.Source="";
        }
        finally{_programmatic=false;}
        if(HasFiles)SelectSource(0);
        else {RefreshUnits();StateChanged?.Invoke();}
    }

    public static string ModuleOf(string text,string preferred)
    {
        var names=RtlSources.Discover([new Unit("source.sv",text)]).Select(m=>m.Name).ToList();
        return names.Contains(preferred)?preferred:names.FirstOrDefault()??preferred;
    }

    public static Unit FromFile(string file,bool writable)
    {
        var info=new FileInfo(file);
        if(!info.Exists||info.Length>8*1024*1024)throw new IOException($"{info.Name} 不存在或超过 8 MiB。");
        try
        {
            string content=File.ReadAllText(info.FullName,new UTF8Encoding(false,true));
            return new Unit(info.Name,content,writable?info.FullName:null){SourcePath=info.FullName};
        }
        catch(DecoderFallbackException){throw new InvalidDataException($"{info.Name} 不是有效的 UTF-8 源文件。");}
    }

    private static void ValidateNames(IEnumerable<Unit> files)
    {
        var names=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach(var f in files)
        {
            if(!RtlProjectFile.IsUnitName(f.Name))
                throw new InvalidDataException($"请选择 .sv 或 .v 源文件。文件名无效：{f.Name}");
            if(!names.Add(f.Name))throw new InvalidDataException($"编译清单中已有同名文件 {f.Name}，请先为文件改名。");
        }
    }

    public void LoadSources(string[] paths,bool writable=true)
    {
        if(paths.Length==0)throw new ArgumentException("请选择至少一个 .sv 或 .v 源文件。");
        var units=paths.Select(p=>FromFile(p,writable)).ToList();
        Reset(RtlSources.SuggestTop(units),units);
    }

    internal void SaveProjectFile(string file,bool portable=false)
    {
        if(SnakeProject)throw new InvalidOperationException("该处理器主板需保留专用接口和签核记录，请使用原工程目录。");
        if(!HasFiles)throw new InvalidOperationException("请先添加 RTL 源文件。");
        var target=Path.GetFullPath(file);
        if(Window.GetWindow(this) is MainWindow owner)owner.ProtectSource(target);
        if(SourceProject!=null&&target.StartsWith(
            Path.TrimEndingDirectorySeparator(SourceProject)+Path.DirectorySeparatorChar,StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("请选择签核目录之外的位置保存工程。");
        ValidateNames(_files);
        var assets=portable||_bundle!=null?RtlBundle.Create(_files,_settings,_bundle):null;
        RtlProjectFile.Write(target,Top,_files,ActiveIndex,_settings,assets,ProjectKey);
        foreach(var unit in _files)unit.Saved=unit.Content;
        RefreshUnits();
        StateChanged?.Invoke();
    }

    internal void LoadProjectFile(string file)
    {
        // Validate the entire draft before replacing the editor. No project evidence is inherited.
        var draft=RtlProjectFile.Read(file,_settings);
        Reset(draft.Top,draft.Files);
        bool inferred=EventMode&&draft.Settings.Get("options").Get("--clock-domains").ValueKind==JsonValueKind.Undefined;
        _settings.Restore(default,draft.Settings,null);
        if(inferred)_settings.Set("--clock-domains","true");
        _settings.Set("-I",draft.Includes);
        _bundle=draft.Bundle;
        ProjectKey=draft.ProjectKey??RunHistory.ProjectKey(draft.Top,file);
        _settings.LoadTrace(_bundle?.TraceName??draft.Trace,_bundle?.Trace);
        if(draft.Active!=0)SelectSource(draft.Active);
        else StateChanged?.Invoke();
    }

    internal void AddSources(string[] paths)
    {
        if(SnakeProject)throw new InvalidOperationException("此主板使用固定的编译清单。");
        if(paths.Length==0)return;
        if(!HasFiles){LoadSources(paths);return;}
        var added=paths.Select(p=>FromFile(p,true)).ToList();
        ValidateNames(_files.Concat(added));
        int first=_files.Count;
        _files.AddRange(added);
        if(Top.Length==0)SetTop(RtlSources.SuggestTop(_files));
        SelectSource(first);
    }

    public void LoadProject(DesignData data)
    {
        string home=data.Project.Folder;
        if(data.Project.Top=="vex_snake"&&File.Exists(Path.Combine(home,"phase","binding.json")))
        {
            var sourceUnits=BoardUnits.Select(n=>FromFile(Path.Combine(home,"phase","rtl",n),false)).ToArray();
            Reset(data.Project.Top,sourceUnits,home,data.Recipe,true);
            return;
        }
        var sources=JsonFiles.Read(Path.Combine(home,"desktop-project.json"));
        if(data.IsEvents||data.Recipe.Get("physical").Text("mapper")=="events")
        {
            // input.sv is a normalized symbolic step for the miter. Editing
            // it would silently replace the user's real clocks and reset.
            var originals=sources.List("files").Select(i=>i.ValueKind==JsonValueKind.String?i.GetString()??"":"").ToArray();
            Unit[] sourceUnits;
            if(originals.Length>0&&originals.All(n=>RtlProjectFile.IsUnitName(n)&&File.Exists(Path.Combine(home,"sources",n))))
                sourceUnits=originals.Select(n=>FromFile(Path.Combine(home,"sources",n),false)).ToArray();
            else
            {
                var unit=FromFile(Path.Combine(home,"source","design.sv"),false);
                unit.Name=data.Project.Top+".sv";
                sourceUnits=[unit];
            }
            Reset(data.Project.Top,sourceUnits,home,data.Recipe);
            var spec=JsonFiles.Read(Path.Combine(home,"design.json"));
            if(spec.Get("optimization").Text("mapper") is "auto" or "factor" or "bulb")
                _settings.Set("--mapper",spec.Get("optimization").Text("mapper"));
            else if(spec.Get("copper").ValueKind==JsonValueKind.True)_settings.Set("--mapper","bulb");
            if(spec.Get("rings") is {ValueKind:JsonValueKind.Object} periods)
            {
                _settings.Set("--clock-source","ring");
                if(sources.Get("options").Get("--clock-period").ValueKind==JsonValueKind.Undefined)
                    _settings.Set("--clock-period",string.Join(" ",periods.EnumerateObject().Select(p=>p.Name+"="+p.Value)));
            }
            if(spec.Get("parameters") is {ValueKind:JsonValueKind.Object} parameters)
                _settings.Set("-P",string.Join(" ",parameters.EnumerateObject().Select(p=>p.Name+"="+p.Value)));
            foreach(var key in new[]{"internal_span","reset_span"})
                if(spec.Get(key) is {ValueKind:JsonValueKind.Number} span)
                    _settings.Set("--"+key.Replace('_','-'),span.ToString());
            if(spec.Get("limits") is {ValueKind:JsonValueKind.Object} limits)
                foreach(var limit in limits.EnumerateObject())
                    if(limit.Name is "max_blocks" or "max_volume" or "max_area" or "max_delay" or "max_period_gt")
                        _settings.Set("--"+limit.Name.Replace('_','-'),limit.Value.ToString());
            _settings.Set("--clock-domains","true");
            if(data.Manifest.Get("target").Text("java") is "26.4" or "1.21.4" or "1.21.1")
                _settings.Set("--target-version",data.Manifest.Get("target").Text("java"));
            return;
        }
        var list=sources.List("files").Select(i=>i.GetString()??"").Where(n=>n!=""&&n==Path.GetFileName(n)
            &&Path.GetExtension(n).ToLowerInvariant() is ".sv" or ".v").Select(n=>Path.Combine(home,"sources",n)).ToArray();
        bool merged=list.Length==0;
        if(merged)
        {
            var candidates=data.Recipe.Get("pipeline").ValueKind is JsonValueKind.String or JsonValueKind.Number
                ? new[]{Path.Combine("pipeline","input.sv")} : new[]{"source.sv","input.sv"};
            var file=candidates.Select(n=>Path.Combine(home,n)).FirstOrDefault(File.Exists);
            if(file==null)throw new InvalidOperationException("此版图没有可恢复的 RTL 源文件。");
            list=[file];
        }
        var units=list.Select(p=>FromFile(p,false)).ToArray();
        if(merged)units[0].Name=data.Project.Top+".sv";
        Reset(data.Project.Top,units,home,data.Recipe);
    }

    private void RemoveCurrent()
    {
        if(_active==null||_files.Count<2||SnakeProject)return;
        if(_active.Dirty&&MessageBox.Show(Window.GetWindow(this),$"移除 {_active.Name} 会丢失未保存的编辑，仍要移除吗？",
            "编译清单",MessageBoxButton.YesNo,MessageBoxImage.Warning,MessageBoxResult.No)!=MessageBoxResult.Yes)return;
        int index=ActiveIndex;
        bool containedTop=RtlSources.Discover([_active]).Any(m=>m.Name==Top);
        _files.RemoveAt(index);
        if(containedTop&&!DiscoveredModules.Contains(Top))SetTop(RtlSources.SuggestTop(_files));
        SelectSource(Math.Min(index,_files.Count-1));
    }

    private void AddMore()
    {
        try
        {
            var dialog=new OpenFileDialog{Title="添加到编译清单",Filter="RTL 源文件|*.sv;*.v",Multiselect=true};
            if(dialog.ShowDialog(Window.GetWindow(this))==true)AddSources(dialog.FileNames);
        }
        catch(Exception e){Notify(this,e.Message);}
    }

    public bool Save(bool asNew,Unit? file=null)
    {
        if((file??_active) is not Unit unit)return false;
        var target=unit.Original;
        if(asNew||target==null)
        {
            var dialog=new SaveFileDialog{FileName=unit.Name,DefaultExt=".sv",Filter="SystemVerilog|*.sv|Verilog|*.v",
                FilterIndex=Path.GetExtension(unit.Name).Equals(".v",StringComparison.OrdinalIgnoreCase)?2:1,OverwritePrompt=true};
            if(dialog.ShowDialog(Window.GetWindow(this))!=true)return false;
            target=dialog.FileName;
        }
        else if(File.Exists(target)&&File.ReadAllText(target)!=unit.DiskContent)
        {
            if(MessageBox.Show(Window.GetWindow(this),"磁盘内容已改变。确定要用当前编辑覆盖吗？","保存源文件",
                MessageBoxButton.YesNo,MessageBoxImage.Warning,MessageBoxResult.No)!=MessageBoxResult.Yes)return false;
        }
        if(Window.GetWindow(this) is MainWindow owner)owner.ProtectSource(target);
        if(SourceProject!=null&&Path.GetFullPath(target).StartsWith(
            Path.TrimEndingDirectorySeparator(SourceProject)+Path.DirectorySeparatorChar,StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("请选择签核目录之外的位置保存源码。");
        if(!SnakeProject)
            ValidateNames(_files.Where(f=>f!=unit).Append(new Unit(Path.GetFileName(target),"")));
        JsonFiles.AtomicWrite(target,unit.Content);
        unit.SourcePath=unit.Original=target;
        if(!SnakeProject)unit.Name=Path.GetFileName(target);
        unit.Saved=unit.DiskContent=unit.Content;
        if(unit==_active)Code.SetLanguage(unit.Name);
        UpdateBoardPlan();
        RefreshUnits();
        StateChanged?.Invoke();
        return true;
    }

    public bool SaveAll()
    {
        foreach(var file in _files.Where(f=>f.Dirty).ToArray())if(!Save(false,file))return false;
        return true;
    }

    public (List<string> Command,string Folder) Prepare(DesktopContext env)
    {
        if(!HasFiles)throw new ArgumentException("请先添加 RTL 源文件。");
        if(!ProjectItem.SafeTop(Top))throw new ArgumentException("顶层模块名以英文字母或下划线开头，只能包含字母、数字和下划线。");
        if(_files.FirstOrDefault(f=>string.IsNullOrWhiteSpace(f.Content)) is Unit empty)
            throw new ArgumentException($"{empty.Name} 没有 RTL 内容。");
        ValidateNames(_files);
        if(EventMode&&_files.Sum(f=>(long)Encoding.UTF8.GetByteCount(f.Content))>8*1024*1024)
            throw new ArgumentException("多时钟域工程的 RTL 源码合计不能超过 8 MiB。");
        var output=SnakeProject?env.NewDirectory(Top):RunHistory.Allocate(env,ProjectKey);
        var args=new List<string>();
        if(SnakeProject)
        {
            var phase=Path.Combine(SourceProject!,"phase");
            var sourceDir=Path.Combine(phase,"rtl");
            var same=_files.All(f=>File.ReadAllText(Path.Combine(sourceDir,f.Name))==f.Content);
            if(same)
            {
                args.AddRange(["--proof",phase]);
                if(_reuse.IsChecked==true&&_reuse.IsEnabled)
                    args.AddRange(["--checkpoint",Path.Combine(SourceProject!,"route.json")]);
            }
            else
            {
                sourceDir=output+".rtl";
                foreach(var f in _files)JsonFiles.AtomicWrite(Path.Combine(sourceDir,f.Name),f.Content);
            }
            args.AddRange(["--out",output,"--rtl-dir",sourceDir]);
            return(args,output);
        }
        string sources=Path.Combine(output,"sources");
        foreach(var f in _files)args.Add(Path.Combine(sources,f.Name));
        args.AddRange(["--top",Top,"--out",output]);
        if(!EventMode)args.AddRange(["--offline","--frontend","native","--proof-engine","redproof-native"]);
        _settings.AppendArguments(args);
        foreach(var file in _files)JsonFiles.AtomicWrite(Path.Combine(sources,file.Name),file.Content);
        {
            var includes=_settings.IncludeDirs().Concat(_files.Select(f=>Path.GetDirectoryName(f.SourcePath)).OfType<string>())
                .Where(Directory.Exists).Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
            foreach(string dir in includes)args.AddRange(["-I",dir]);
            RtlBundle.Stage(sources,RtlSources.Dependencies(_files,includes,_bundle!=null,_bundle?.Files));
            if(!EventMode)_settings.WriteTrace(args,output);
        }
        JsonFiles.AtomicWrite(Path.Combine(output,"desktop-project.json"),JsonSerializer.Serialize(new {
            format="minechip/desktop-1",projectKey=ProjectKey,top=Top,files=SourceNames,options=_settings.Snapshot()
        }));
        RunHistory.Record(output,"RUNNING");
        return(args,output);
    }
}
