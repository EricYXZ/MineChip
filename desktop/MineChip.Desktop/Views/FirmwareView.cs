using System.IO;
using System.Text;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using Microsoft.Win32;
using MineChip.Desktop.Services;
using static MineChip.Desktop.Views.Ui;

namespace MineChip.Desktop.Views;

internal sealed class FirmwareView : Grid
{
    private readonly MainWindow _host;
    private readonly ComboBox _boards = Pick([]);
    private readonly TextBlock _meta=Text("",12,"Sub"), _info=Text("",12,"Sub");
    private readonly TextBlock _caption=Text("机器码预览",15,strong:true);
    private readonly StackPanel _words=new();
    private readonly TextBlock _title=Text("snake.S",14,"Main",true,true,wrap:false);
    private readonly Button _cached, _alternate;
    private Button _burn=null!,_world=null!;
    private string _saved="";
    private bool _loading;
    public CodeEditor Editor {get;}=new(true);
    public string ImageName {get;private set;}="snake.S";
    public bool Modified=>_saved!=Editor.Source;
    public ProjectItem? Master=>_boards.SelectedItem as ProjectItem;
    public byte[]? Binary {get;private set;}
    private string InstructionContract
    {
        get
        {
            if (Master is not { } board) return "raw";
            var file=Path.Combine(board.Folder,"program-rom.json");
            if (!File.Exists(file)) return "raw";
            using var socket=JsonDocument.Parse(File.ReadAllBytes(file));
            return socket.RootElement.TryGetProperty("firmware_profile",out var mode)
                ? mode.GetString()??"raw" : "raw";
        }
    }
    public string ActiveProfile=>Master?.Top??"vex_snake";
    public bool HasPreview=>Binary!=null;

    public FirmwareView(MainWindow host)
    {
        _host=host;
        _boards.DisplayMemberPath=nameof(ProjectItem.BoardLabel);
        _boards.MinWidth=180;_boards.MaxWidth=276;_boards.Tag="firmware-board";
        _boards.SelectionChanged+=(_,_)=>{if(!_loading)BoardChanged();};
        var builtin=Button("出厂程序",()=>{if(Discard())UsePreset(false);},"BaseButton");
        _cached=Button("快速版",()=>{if(Discard())UseCached();},"BaseButton",
            "cached.S  ·  在寄存器中保留蛇头位置，通常每 12 拍提交一步").Gap(left:6);
        _alternate=Button("短循环",()=>{if(Discard())UsePreset(true);},"BaseButton").Gap(left:6);
        var open=AsyncButton("打开",Open,"BaseButton","汇编、逐行十六进制或小端二进制").Gap(left:7);
        var save=Button("另存为",()=>{try{Save();}catch(Exception ex){Notify(this,ex.Message);}},"FlatButton").Gap(left:4);
        var header=Split(_title,Horizontal(builtin,_cached,_alternate,open,save),gap:5);
        var editor=Rows(Editor,Box(header.Gap(9,9,12,10),0,false,"Panel",0),
            Box(_info.Gap(9,9,12,12),0,false,"Panel",0));
        var preview=Column(Split(_caption,Button("保存 BIN",SaveBinary,"FlatButton")).Gap(bottom:3),
            Text("字址   机器字           存储位",11,"Low",true).Gap(1,6),_words);
        var right=Box(Scroll(preview.Gap(11,12,15,15)),0,false,"Panel",0);
        right.BorderThickness=new Thickness(1,0,0,0);
        var body=Split(editor,right,244);
        _burn=AsyncButton("烧录投影与 NBT",()=>Burn(false),"PrimaryButton");
        _world=AsyncButton("另生成世界",()=>Burn(true),"BaseButton","从已验收主板生成世界副本，保留原档");
        var check=AsyncButton("汇编检查",Assemble,"BaseButton");
        var controls=Horizontal(check,_world.Gap(left:7),_burn.Gap(left:7));
        var actions=Box(Split(_meta,controls,gap:11).Gap(12,12,15,15),0,false,"Lift",0);
        var setup=Split(Column(Text("ROM 烧录",21,strong:true),Text("64 × 32 位   /   256 字节   ·   保持已布线的 CPU 和总线",12,"Sub").Gap(4)),
            Horizontal(Text("主板",12,"Sub").Gap(right:11),_boards),gap:8).Gap(15,15,18,18);
        Children.Add(Rows(body,setup,actions));
        Editor.Changed+=()=>{if(!_loading)Invalidate();};
        UsePreset(false);
    }

    public void Bind(IEnumerable<ProjectItem> projects,ProjectItem? selected)
    {
        _loading=true;
        var keep=Master?.Folder;
        var boards=projects.Where(b=>b.IsOpenBoard).OrderByDescending(b=>b.State=="CLOSED").ToList();
        _boards.ItemsSource=boards;
        _boards.SelectedItem=boards.FirstOrDefault(p=>p.Folder==keep)??
            boards.FirstOrDefault(a=>a.Folder==selected?.Folder)??boards.FirstOrDefault();
        _loading=false;
        BoardChanged();
    }
    private void BoardChanged()
    {
        _meta.Text=Master switch {null=>"可先汇编。烧录需要带有指令口证明的主板。",
            {State:"CLOSED"}=>"主板已验收，可生成投影或世界副本。",_=>"已通过布局证明，世界需先做实机验收。"};
        _boards.ToolTip=Master?.Folder;
        _world.IsEnabled=Master?.State=="CLOSED";
        _burn.IsEnabled=Master!=null;
        bool programmable=ActiveProfile=="vex_snake";
        _cached.Visibility=programmable ? Visibility.Visible : Visibility.Collapsed;
        _alternate.Content=programmable ? "短循环" : "第二套程序";
        _alternate.ToolTip=programmable ? "short.S  ·  每步跳回循环开头，便于观察流水线" : "paired.S";
        if(!Modified && ActiveProfile=="vex_snake" && ImageName is ("well.S" or "paired.S"))UsePreset(false);
        if(!Modified && ActiveProfile=="vex_flash8" && ImageName is ("snake.S" or "cached.S" or "short.S"))UsePreset(false);
        Invalidate();
    }
    private void Invalidate()
    {
        _title.Text=ImageName+(Modified?"  •":"");_title.ToolTip=ImageName;
        Binary=null;_words.Children.Clear();_caption.Text="机器码预览";
        _words.Children.Add(Text("汇编后可查看每个字的编码、火把数和源码行。",12,"Sub").Gap(top:11));
        _info.Text=ActiveProfile=="vex_snake" ? "LW  100 头位置  ·  104 方向     SW  108 新位置  ·  10C 开局  （十六进制）"
                                            : "支持 ADDI、SLLI、SW 和页内 JAL x0";
    }
    public void SetText(string text,string file,bool draft=false)
    {
        _loading=true;
        ImageName=file;Editor.Source=text;_saved=draft?"":Editor.Source;
        _loading=false;Invalidate();
    }
    public void UsePreset(bool shortVersion)
    {
        string name=ActiveProfile=="vex_snake"?(shortVersion?"short.S":"snake.S"):(shortVersion?"paired.S":"well.S");
        SetText(DesktopContext.Resource(name),name);
    }
    public void UseCached()
    {
        if(ActiveProfile!="vex_snake")throw new InvalidOperationException("快速版需要 vex_snake 主板。");
        SetText(DesktopContext.Resource("cached.S"),"cached.S");
    }
    private bool Discard()
    {
        if(!Modified)return true;
        var answer=MessageBox.Show(_host,"先保存当前汇编草稿吗？","替换固件",MessageBoxButton.YesNoCancel,MessageBoxImage.Question);
        return answer==MessageBoxResult.No || answer==MessageBoxResult.Yes&&Save();
    }
    public bool Save()
    {
        var dlg=new SaveFileDialog{DefaultExt=".S",FileName=ImageName,Filter="RV32I 汇编|*.S;*.asm",OverwritePrompt=true};
        if(dlg.ShowDialog(_host)!=true)return false;
        _host.ProtectSource(dlg.FileName);
        JsonFiles.AtomicWrite(dlg.FileName,Editor.Source);ImageName=Path.GetFileName(dlg.FileName);_saved=Editor.Source;
        _title.Text=ImageName;return true;
    }
    private void SaveBinary()
    {
        if(Binary==null){Notify(this,"请先汇编检查。");return;}
        var dlg=new SaveFileDialog{DefaultExt=".bin",FileName=Path.GetFileNameWithoutExtension(ImageName)+".bin",
            Filter="小端机器码|*.bin|逐字十六进制|*.hex",OverwritePrompt=true};
        if(dlg.ShowDialog(_host)!=true)return;
        try {
            _host.ProtectSource(dlg.FileName);
            if(Path.GetExtension(dlg.FileName).Equals(".hex",StringComparison.OrdinalIgnoreCase))
                JsonFiles.AtomicWrite(dlg.FileName,string.Concat(Enumerable.Range(0,64).Select(i=>$"{BitConverter.ToUInt32(Binary,i*4):x8}\n")));
            else File.WriteAllBytes(dlg.FileName,Binary);
        }catch(Exception e){Notify(this,e.Message);}
    }
    private async Task Open()
    {
        var dialog=new OpenFileDialog{Filter="RV32I 固件|*.s;*.asm;*.bin;*.hex;*.mem"};
        if(dialog.ShowDialog(_host)==true)await LoadFile(dialog.FileName);
    }
    public async Task LoadFile(string file)
    {
        if(!Discard())return;
        if(new FileInfo(file).Length>1_048_576)throw new InvalidDataException("固件过大。此 ROM 容量为 64 个字。");
        if(Path.GetExtension(file).ToLowerInvariant() is ".s" or ".asm")SetText(File.ReadAllText(file),Path.GetFileName(file));
        else
        {
            var data=await _host.AssembleFile(file,InstructionContract);
            SetText(data.Text("source"),Path.GetFileNameWithoutExtension(file)+".S");
            Present(data);
        }
    }
    private void Present(JsonElement doc)
    {
        Binary=Convert.FromHexString(doc.Text("binary"));
        if(Binary.Length!=256)throw new InvalidOperationException("固件缺少必要的补齐字。");
        _words.Children.Clear();
        var listing=doc.Text("listing").Split('\n',StringSplitOptions.RemoveEmptyEntries).Skip(1).ToArray();
        var words=doc.List("words").ToList();
        if(words.Count!=64||listing.Length!=64)throw new InvalidDataException("汇编输出不完整。");
        _caption.Text="64 个机器字";
        for(int index=0;index<64;index++)
        {
            string hex=words[index].ToString();
            uint word=Convert.ToUInt32(hex,16);
            var count=System.Numerics.BitOperations.PopCount(word);
            var tokens=listing[index].Split(' ',StringSplitOptions.RemoveEmptyEntries);
            int line=tokens.Length<4?0:int.Parse(tokens[3]);
            var b=Button("",()=>Editor.SelectLine(line),"FlatButton",listing[index]);
            b.MinHeight=24;b.Padding=new Thickness(2,2,3,2);
            b.HorizontalContentAlignment=HorizontalAlignment.Stretch;
            b.Content=Split(Text($"{index:00}   0x{hex.ToUpperInvariant()}",12,word==19?"Low":"Main",true,wrap:false),
                            Text($"{count,2}  / 32",11,"Warm",true,wrap:false));
            _words.Children.Add(b);
        }
        _info.Text=$"汇编通过    {doc.Int("supplied")} 个输入字    ·    256 B    ·    {doc.Int("occupied")} 个火把位置";
    }
    public async Task Assemble()
    {
        var source=Editor.Source;
        var data=await _host.AssembleText(source,InstructionContract);
        if(Editor.Source==source)Present(data);
        else throw new InvalidOperationException("汇编期间源文件已变更，请再试一次。");
    }
    public async Task Burn(bool world)
    {
        if(Master==null)throw new InvalidOperationException("没有已布线的主板。");
        if(Binary==null)await Assemble();
        await _host.Burn(Master,Editor.Source,ImageName,world);
    }
}
