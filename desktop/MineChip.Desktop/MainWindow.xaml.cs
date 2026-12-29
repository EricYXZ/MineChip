using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Windows.Media;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Threading;
using MineChip.Desktop.Services;
using MineChip.Desktop.Views;
using static MineChip.Desktop.Views.Ui;

namespace MineChip.Desktop;

public partial class MainWindow : Window
{
    private DesktopContext _env;
    private List<ProjectItem> _all=[];
    private DesignData? _data;
    private readonly Jobs _jobs=new();
    private readonly RtlWorkbench _rtl;
    private readonly FirmwareView _flash;
    private readonly ChipViewport _viewport=new();
    private readonly Grid _layout;
    private readonly ContentControl _inspector=new(){HorizontalContentAlignment=HorizontalAlignment.Stretch,VerticalContentAlignment=VerticalAlignment.Stretch};
    private readonly Button[] _tabs;
    private readonly Button[] _other;
    private CircuitSimulator? _sim;
    private DeviceBench? _bench;
    private string? _loadedLayout;
    private string? _sourceOwner;
    private bool _editingNew;
    private static readonly Brush SelectedStone=PixelSurfaces.Active;
    private CancellationTokenSource? _active, _load;
    private bool _skipSelect, _compact, _hidden, _showLog, _disposed, _loaded;
    private string _view="Home";
    private string? _queuedLocate;
    private int _request;
    private int _refresh;
    private readonly DispatcherTimer _timer=new(){Interval=TimeSpan.FromSeconds(1)};
    private readonly Stopwatch _time=new();
    private string _taskName="";
    private ProjectItem? Selected=>_data?.Project;
    internal DesktopContext Context=>_env;
    internal MainWindow(DesktopContext env)
    {
        _env=env;
        InitializeComponent();
        Icon=BlockArt.Art("chip");
        _hidden=true;
        _tabs=[HomeBtn,CodeBtn,LayoutBtn,SimBtn,WaveBtn,PinsBtn,StockBtn,ProofBtn];
        _other=[LibraryBtn,FlashBtn,EnvBtn];
        _rtl=new RtlWorkbench();
        _rtl.StateChanged+=()=>{if(_loaded && _view=="Code")UpdateActions();};
        _flash=new FirmwareView(this);
        _layout=Split(_viewport,_inspector,264);
        _viewport.SourceRequested+=async(x,y,z)=>await Safe(()=>SelectSignal(x,y,z));
        _timer.Tick+=(_,_)=>{if(_active!=null)StateText.Text=$"{_taskName}    {_time.Elapsed:mm\\:ss}";};
        var work=SystemParameters.WorkArea;
        MinWidth=Math.Min(940,work.Width);
        MinHeight=Math.Min(620,work.Height);
        Width=Math.Clamp(env.SavedWidth>500?env.SavedWidth:1430,MinWidth,Math.Max(MinWidth,work.Width-24));
        Height=Math.Clamp(env.SavedHeight>420?env.SavedHeight:910,MinHeight,Math.Max(MinHeight,work.Height-26));
        if(_env.Maximized&&!env.Testing)WindowState=WindowState.Maximized;
        SettingsTitle.ToolTip=env.Python;
        EngineDot.Fill=Brush(env.CanCompile?"Accent":"Warm");
        EngineCaption.Text=env.CanCompile?"本地引擎":"查看模式";
        WorkspaceName.Text=new DirectoryInfo(_env.Home).Name;
        WorkspaceName.ToolTip=env.Home;
    }

    internal async Task StartAsync()
    {
        _loaded=true;
        ResizeView();
        await ReloadList();
        if(_env.ProjectOnLaunch is string file)await Safe(()=>OpenPathAsync(file));
        if(ContentPanel.Content==null)await Navigate("Home");
    }

    private async Task ReloadList(string? select=null, bool showLayout=false)
    {
        int ticket=++_refresh;
        var ctx=_env;
        var list=await Task.Run(()=>ProjectItem.Find(ctx,select));
        if(_disposed||ticket!=_refresh)return;
        _all=list;
        var chosen=_all.FirstOrDefault(x=>x.Folder.Equals(select??Selected?.Folder,StringComparison.OrdinalIgnoreCase));
        _skipSelect=true;
        if(select!=null)Search.Text="";
        Filter(chosen);
        Projects.SelectedItem=chosen;
        _skipSelect=false;
        await BindProject(chosen,showLayout);
    }
    private void Filter(ProjectItem? preferred=null)
    {
        string term=Search.Text.Trim();
        var filtered=_all.Where(p=>term=="" || p.Top.Contains(term,StringComparison.OrdinalIgnoreCase)
                  || p.Title.Contains(term,StringComparison.OrdinalIgnoreCase)||p.Subtitle.Contains(term,StringComparison.OrdinalIgnoreCase))
                  .ToArray();
        Projects.ItemsSource=filtered.GroupBy(x=>RunHistory.Group(x.Folder)??x.Folder,StringComparer.OrdinalIgnoreCase)
            .Select(g=>g.FirstOrDefault(x=>x.Folder==(preferred??Selected)?.Folder)??g.OrderByDescending(x=>x.Folder,StringComparer.OrdinalIgnoreCase).First()).ToArray();
        FilterHint.Visibility=Visible(Search.Text.Length==0);
        NoProjects.Visibility=Visible(filtered.Length==0);
    }
    private void FilterChanged(object sender,TextChangedEventArgs e)
    {
        if(!_loaded||_skipSelect)return;
        _skipSelect=true;Filter();Projects.SelectedItem=Selected;_skipSelect=false;
    }
    private async void OnProjectChanged(object sender,SelectionChangedEventArgs e)
    {
        if(_skipSelect||Projects.SelectedItem is not ProjectItem chosen)return;
        if(chosen.Folder!=Selected?.Folder && !DiscardRtl()){
            _skipSelect=true;Projects.SelectedItem=Selected;_skipSelect=false;return;
        }
        _editingNew=false;
        await Safe(()=>BindProject(chosen,true));
    }
    private async Task BindProject(ProjectItem? selected,bool showLayout)
    {
        var ticket=++_request;
        var info=selected==null?null:await Task.Run(()=>new DesignData(selected));
        if(ticket!=_request||_disposed)return;
        if(selected?.Folder!=Selected?.Folder)
        {
            _loadedLayout=null;_sim=null;_bench=null;_inventory=null;_inventoryPath=null;
        }
        _data=info;
        _flash.Bind(_all,selected);
        if(info!=null)_inspector.Content=DesignInspector(info);
        if(showLayout)
        {
            if(_view=="Home" && !_sidebarExplicit)_hidden=ActualWidth<1220;
            ResizeView();
            await Navigate("Layout");
        }
        else if(ContentPanel.Content!=null)await Navigate(_view);
    }

    private void RefreshCaption()
    {
        var name=_view switch{
            "Home"=>_rtl.HasFiles?_rtl.Top:"空工程","Library"=>"电路模板",
            "Layers"=>"分层施工图","History"=>"构建历史与对比","Settings"=>"工作区与设置","Flash"=>"ROM 烧录", "Code"=>_rtl.Top+(_rtl.Modified?"  •":""),
            _=>Selected?.Title??"未选择工程"};
        TitleProject.Text=name;Title="MineChip   ·   "+name;
    }
    private bool _sidebarExplicit;
    private static bool HasSources(ProjectItem item)=>!item.IsBurn && item.BoardFormat is not (ProjectItem.HexFormat or ProjectItem.LinkFormat) && new[]{"source.sv","input.sv","desktop-project.json"}
        .Any(file=>File.Exists(Path.Combine(item.Folder,file)));

    private void UpdateActions()
    {
        if(_tabs==null)return;
        foreach(var btn in _tabs.Concat(_other))
        {
            bool active=(btn.Tag as string)==_view;
            if(btn==EnvBtn){btn.Background=active?Brush("Lift"):Brushes.Transparent;continue;}
            btn.Background=active?SelectedStone:PixelSurfaces.Button;
            btn.Foreground=Brush(active?"Selected":"Main");
        }
        bool editing=_view=="Code", board=Selected!=null;
        bool artifacts=board&&_view is "Layers" or "Layout" or "Wave" or "Proof" or "Pins" or "Export" or "Materials" or "Sim";
        bool projectSetup=_view is "Home" or "Library" or "Settings";
        NewBtn.Visibility=BrowseBtn.Visibility=Visible(projectSetup||(!_compact&&!editing&&ActualWidth>=1270));
        LibraryBtn.Visibility=Visible(projectSetup||(!_compact&&!editing&&ActualWidth>1365));
        SaveRtlBtn.Visibility=BuildBtn.Visibility=Visible(editing);
        ProjectSaveBtn.Visibility=Visible(editing && _rtl.HasFiles && !_rtl.SnakeProject);
        BuildBtn.IsEnabled=_active==null && _env.CanCompile && _rtl.HasFiles;
        VerifyBtn.Visibility=Visible(artifacts && _data?.Files.Count>0 && !_compact);
        VerifyBtn.IsEnabled=_active==null;
        FolderBtn.Visibility=Visible(artifacts&&!_compact);
        ExportBtn.Visibility=Visible(artifacts);
        ExportBtn.Content=_view=="Export"?"返回版图":"导出版图";
        ExportBtn.IsEnabled=board;
        FlashBtn.Visibility=Visible(Selected?.IsOpenBoard==true||Selected?.IsBurn==true);
        CodeBtn.IsEnabled=_rtl.HasFiles || Selected!=null&&HasSources(Selected);
        LayoutBtn.IsEnabled=StockBtn.IsEnabled=board;
        PinsBtn.IsEnabled=board && Selected!.State!="IMPORTED";
        SimBtn.IsEnabled=board && Selected!.State!="IMPORTED" && File.Exists(Path.Combine(Selected.Folder,"physical.json"));
        ProofBtn.IsEnabled=board && Selected!.State!="IMPORTED";
        WaveBtn.IsEnabled=board && Selected!.State!="IMPORTED";
        RefreshCaption();
    }

    private async Task Navigate(string page)
    {
        if(_disposed)return;
        if(page=="Code" && !_rtl.HasFiles && (Selected==null || !HasSources(Selected)))page="Home";
        _load?.Cancel();_load?.Dispose();_load=new();
        var token=_load.Token;
        if(page is "Layers" or "Wave" or "Pins" or "Proof" or "Export" or "Layout" or "Sim" or "Materials" && _data==null)page="Home";
        if(page=="Home" && !_sidebarExplicit){_hidden=true;ResizeView();}
        _view=page;UpdateActions();
        switch(page)
        {
            case "Home":
                ContentPanel.Content=ProjectPage();
                Status(_rtl.HasFiles?"已读取源文件。选择顶层后可进入编辑或直接综合。":"就绪    ·    将 .sv 或 .v 源文件拖到工作台");
                break;
            case "Sim":
                if(_data!.IsEvents||_data.IsHex)
                {
                    _bench??=new DeviceBench(this,_data,()=>Navigate("Layout"),()=>Navigate("Wave"),Locate);
                    ContentPanel.Content=_bench;
                    await _bench.Initialize();
                    token.ThrowIfCancellationRequested();
                    Status(_data.IsHex?"输入信号强度 0 到 15，点击读数可定位比较器。":"拨动独立时钟拉杆测试单域，或同步触发全部时钟。");
                    break;
                }
                _sim??=new CircuitSimulator(this,_data!);
                ContentPanel.Content=_sim;
                Status("从已布线的方块提取逻辑，拨动输入拉杆查看灯的稳定值。");
                break;
            case "Layers":
                ContentPanel.Content=Empty("分层施工图","正在按高度整理版图…");
                var drawing=await LayerPlan.Open(_data!.Project.IsBurn&&_loadedLayout!=null?_loadedLayout:_data.Project.Layout,_env.Home,token);
                token.ThrowIfCancellationRequested();
                ContentPanel.Content=drawing;
                Status("从原版图读取施工坐标。查看变换后的施工副本时请打开相应的 NBT 或投影。");break;
            case "Materials":
                ContentPanel.Content=Empty("统计方块用量","正在读取方块和区块坐标…");
                var materials=await CollectMaterials(_data!,token);
                token.ThrowIfCancellationRequested();
                ContentPanel.Content=MaterialsPage(_data!,materials);
                Status("材料数量按实际版图统计，双击可定位对应方块。");
                break;
            case "History":await HistoryPage(token);Status("选择同一工程的两次构建，正值表示对照构建用量增加。");break;
            case "Flash":ContentPanel.Content=_flash;Status("一次布线，多次烧录。打开汇编、HEX 或小端 BIN 镜像。");break;
            case "Library":ContentPanel.Content=LibraryPage();Status("选择模板后可修改源文件副本。");break;
            case "Settings":ContentPanel.Content=SettingsPage();Status(_env.Home);break;
            case "Layout":await LayoutAsync(_data!,token);break;
            case "Wave":ContentPanel.Content=WavePage(_data!);Status("逐拍查看仿真或实机采样。");break;
            case "Pins":ContentPanel.Content=PinsPage(_data!);Status("选择一个物理触点，在三维版图中定位。");break;
            case "Proof":ContentPanel.Content=ProofPage(_data!);Status("离线证明和世界验收按不同阶段列出。");break;
            case "Export":ContentPanel.Content=ExportPage(_data!);Status("从本地直接保存，写入前后核对 SHA-256。");break;
            case "Code":
                ContentPanel.Content=_rtl;Status("Ctrl+S 保存    ·    Ctrl+F 查找    ·    Ctrl+Enter 编译");
                break;
        }
        UpdateActions();
    }

    private async Task LayoutAsync(DesignData info,CancellationToken token)
    {
        var file=info.Project.Layout;
        if(info.Project.IsBurn && !File.Exists(file))
        {
            var nbt=info.Files.FirstOrDefault(f=>f.Kind=="nbt");
            if(nbt!=null)
            {
                var snap=Path.Combine(_env.Home,"build","desktop-preview",nbt.Sha256);
                file=Path.Combine(snap,"layout.json");
                if(!File.Exists(file))
                {
                    if(_active!=null){ContentPanel.Content=ExportPage(info);return;}
                    ContentPanel.Content=Empty("正在读取烧录后的方块","从新镜像的原版 NBT 恢复实际火把位置。");
                    await nbt.VerifyAsync(token);
                    await Run("恢复烧录版图",["preview",nbt.FilePath,"--out",snap],"minechip.desktop",false);
                    token.ThrowIfCancellationRequested();
                }
            }
        }
        if(!File.Exists(file)){ContentPanel.Content=ExportPage(info);return;}
        ContentPanel.Content=_layout;
        ResizeView();
        if(_loadedLayout!=file)
        {
            Status("正在读取实体方块…");
            await _viewport.LoadAsync(file,token);
            token.ThrowIfCancellationRequested();
            _loadedLayout=file;
        }
        if((_bench?.HighLevels??_sim?.HighLevels) is byte[] levels)_viewport.ShowHighlights(levels,"电平");
        Status($"{info.Project.Top}    ·    {info.Count:N0} 个方块    ·    {info.Size}    ·    {info.Project.GroupHint}");
        if(_queuedLocate is string location)
        {
            _queuedLocate=null;
            if(!_viewport.Locate(location))Problem("没有找到 "+location);
        }
    }
    private async Task SelectSignal(int x,int y,int z)
    {
        if(Selected==null)return;
        var target=Selected;
        var site=await Task.Run(()=>SourceMap.Resolve(target.Folder,x,y,z));
        if(Selected!=target)return;
        if(site==null){Status("这个方块没有可回溯的 RTL 端点。");return;}
        await OpenPage("Code");
        if(_view!="Code")return;
        int index=_rtl.SourceNames.ToList().FindIndex(f=>f.Equals(site.File,StringComparison.OrdinalIgnoreCase));
        if(index<0){Status("当前编辑清单没有对应文件 "+site.File);return;}
        _rtl.SelectSource(index);_rtl.Code.SelectLine(site.Line);
        Status($"关联端点 {site.Signal}   ·   {site.File} 第 {site.Line} 行"+(_rtl.Modified?"   ·   当前编辑内容可能已移行":""));
    }
    private async Task HighlightPath(IEnumerable<System.Text.Json.JsonElement> points,string label)
    {
        var path=points.Where(p=>p.ValueKind==System.Text.Json.JsonValueKind.Array&&p.GetArrayLength()>=3)
                       .Select(p=>(p[0].GetInt32(),p[1].GetInt32(),p[2].GetInt32())).ToHashSet();
        await Navigate("Layout");
        _viewport.ShowPath(path,label);
        Status($"{label}  ·  {path.Count:N0} 个接点  ·  青色路径穿透遮挡显示，Ctrl+单击查关联 RTL 端点");
    }
    private async Task Locate(string name)
    {
        _queuedLocate=name;
        await Navigate("Layout");
    }
    private async Task OpenPage(string page)
    {
        if(page is "Home" or "Code" && Selected!=null && HasSources(Selected) &&
            _sourceOwner!=Selected.Folder && !_editingNew)
        {
            if(!DiscardRtl())return;
            _rtl.LoadProject(_data!);
            _sourceOwner=Selected.Folder;
        }
        if(page is "Home" or "Library")ShowLog(false);
        await Navigate(page);
    }
    private async void ChangePage(object sender,RoutedEventArgs e)
    {
        if(sender is Button{Tag:string page})await Safe(()=>OpenPage(page));
    }
    private void ToggleSidebar(object sender,RoutedEventArgs e){_sidebarExplicit=true;_hidden=!_hidden;ResizeView();}
    private void ResizeShell(object sender,SizeChangedEventArgs e)=>ResizeView();
    private void ResizeView()
    {
        if(!_loaded)return;
        var width=Math.Max(ActualWidth,100);
        _compact=width<1240;
        double side=_hidden?0:(_compact?182:222);
        SidebarWidth.Width=new GridLength(side);
        Sidebar.Visibility=Visible(!_hidden);
        bool showFacts=width-side>=968;
        _layout.ColumnDefinitions[2].Width=new GridLength(showFacts?264:0);
        _inspector.Visibility=Visible(showFacts);
        foreach(var tab in _tabs)
        {
            tab.Padding=new Thickness(width<1040?8:_compact?11:12,5,width<1040?8:_compact?11:12,5);
            if(tab.Content is StackPanel panel)panel.Children[0].Visibility=Visible(!_compact || tab==HomeBtn || tab==CodeBtn);
        }
        UpdateActions();
    }
    private void StateChangedShell(object? sender,EventArgs e)
    {
        if(FrameGrid==null)return;
        var max=WindowState==WindowState.Maximized;
        FrameGrid.Margin=max?new Thickness(7):new Thickness(0);
        MaxBtn.Content=max?"\uE923":"\uE922";MaxBtn.ToolTip=max?"向下还原":"最大化";

    }
    private void MinimizeWindow(object sender,RoutedEventArgs e)=>WindowState=WindowState.Minimized;
    private void MaximizeWindow(object sender,RoutedEventArgs e)=>WindowState=WindowState==WindowState.Maximized?WindowState.Normal:WindowState.Maximized;
    private void CloseWindow(object sender,RoutedEventArgs e)=>Close();

    private void OnClosing(object? sender,CancelEventArgs e)
    {
        if(_env.Testing)return;
        try
        {
            if(_active!=null&&MessageBox.Show(this,"仍有本地任务在运行。停止该任务并退出吗？","MineChip",
                MessageBoxButton.YesNo,MessageBoxImage.Question)!=MessageBoxResult.Yes){e.Cancel=true;return;}
            if(!DiscardRtl()){e.Cancel=true;return;}
            if(_flash.Modified)
            {
                var result=MessageBox.Show(this,"退出前保存固件草稿吗？","MineChip",MessageBoxButton.YesNoCancel,MessageBoxImage.Question);
                if(result==MessageBoxResult.Cancel || result==MessageBoxResult.Yes&&!_flash.Save()){e.Cancel=true;return;}
            }
            var bounds=RestoreBounds;
            _env.SaveSettings(Selected?.Folder,bounds.Width,bounds.Height,WindowState==WindowState.Maximized);
        }catch(Exception ex){Problem(ex.Message);e.Cancel=true;}
    }
    private void OnWindowClosed(object? sender,EventArgs e)
    {
        _disposed=true;_timer.Stop();_load?.Cancel();_active?.Cancel();
        _viewport.Dispose();_load?.Dispose();
    }
    private async Task Safe(Func<Task> operation)
    {
        try {await operation();}
        catch(OperationCanceledException){Status("已停止任务。");}
        catch(Exception e){if(_env.Testing)throw;Problem(e.Message);}
    }
}
