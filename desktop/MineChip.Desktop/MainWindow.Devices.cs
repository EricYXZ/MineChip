using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using Microsoft.Win32;
using MineChip.Desktop.Services;
using MineChip.Desktop.Views;
using static MineChip.Desktop.Views.Ui;

namespace MineChip.Desktop;

public partial class MainWindow
{
    private void AddDeviceTemplates(StackPanel root)
    {
        var directory=Path.Combine(_env.Samples,"hex");
        if(Directory.Exists(directory))
        {
            var shelf=new WrapPanel();
            var names=new Dictionary<string,string>{
                ["hex_add"]="饱和加法",["hex_sub"]="减法",["hex_compare"]="比较器",["hex_ge"]="阈值判断",
                ["hex_hold"]="模拟锁存器",["hex_mux"]="十六选一",["hex_decode"]="独热译码",["hex_display"]="运算与显示"
            };
            foreach(var file in Directory.EnumerateFiles(directory,"*.json").OrderBy(n=>n))
            {
                var id=Path.GetFileNameWithoutExtension(file);
                var element=ArtAction(id=="hex_hold"?"bulb":id=="hex_display"?"lamp":"comparator",
                                    names.GetValueOrDefault(id,id),()=>CompileHex(file),size:22);
                element.Tag=id;element.ToolTip=id+"  ·  生成版图和完整预检";element.MinWidth=140;
                shelf.Children.Add(element.Gap(0,6,0,6));
            }
            var open=AsyncButton("打开强度设计",async()=>{
                var file=new OpenFileDialog{Title="打开 Hex 信号强度设计",Filter="MineChip Hex|*.json"};
                if(file.ShowDialog(this)==true)await CompileHex(file.FileName);
            });
            root.Children.Add(Box(Column(Split(Column(Text("信号强度  0–15",17,strong:true),
                     Text("每条红石线传输一个十六进制数，点击模板即可在本机编译。",12,"Sub").Gap(5,10)),open,gap:10),shelf),14).Gap(0,11,19,19));
        }
        var button=ArtAction("rail","连接硬宏",OpenConnector);
        button.Tag="link-masters";
        root.Children.Add(Box(Split(Column(Text("组合逻辑硬宏",17,strong:true),
             Text("复用已证明的模块。选择一盏输出灯和一个输入端，按给定距离连接。",12,"Sub").Gap(5)),button,gap:12),14).Gap(0,5,19,19));
    }

    private async Task CompileHex(string file)
    {
        var spec=JsonFiles.Read(file,1024*1024);
        if(spec.Text("format")!="minechip/hex-1")throw new InvalidDataException("请选择 minechip/hex-1 格式的 JSON 文件。");
        await BuildDevice(spec.Text("top"),file,"检查信号强度与锁存窗口",["hex",file]);
    }

    private async Task BuildDevice(string top,string identity,string label,List<string> command)
    {
        if(!ProjectItem.SafeTop(top))throw new InvalidDataException("请为电路设置有效的模块名。");
        if(!DiscardRtl())return;
        var key=RunHistory.ProjectKey(top,identity);
        var output=RunHistory.Allocate(_env,key);
        command.AddRange(["--out",output]);
        await Run(label,command);
        var compiled=ProjectItem.TryOpen(output);
        if(compiled?.State!="LAYOUT_PROVED")throw new InvalidDataException("未找到通过证明的物理电路。");
        JsonFiles.AtomicWrite(Path.Combine(output,"desktop-project.json"),JsonSerializer.Serialize(new{
            format="minechip/desktop-1",projectKey=key,top,device=compiled.BoardFormat
        }));
        RunHistory.Record(output,compiled.State);
        _rtl.Reset("",[]);
        _editingNew=false;_sourceOwner=null;
        ShowLog(false);
        await ReloadList(output,true);
        if(compiled.BoardFormat==ProjectItem.HexFormat)await Navigate("Sim");
    }

    private Task OpenConnector()
    {
        var choices=_all.Where(p=>!p.IsBurn&&!p.IsDevice&&p.State is "CLOSED" or "LAYOUT_PROVED"
                &&File.Exists(Path.Combine(p.Folder,"signoff.json"))).ToArray();
        var title=Input("linked");
        var length=Input("69","7 到 256 格");
        var line=Pick(["中继器","动力铁轨"]);line.Tag="macro-interconnect";
        var paths=new string[2];
        var ports=new ComboBox[2];
        var body=Column();
        var panel=Box(body,18);
        panel.MaxWidth=840;
        panel.HorizontalAlignment=HorizontalAlignment.Stretch;
        for(int side=0;side<2;side++)
        {
            int i=side;
            var role=side==0?"outputs":"inputs";
            var label=side==0?"输出硬宏":"接收硬宏";
            var path=Input("","也可以打开解压后的硬宏包");path.IsReadOnly=true;
            var pick=Pick(choices.Select(p=>p.BoardLabel).ToArray(),-1);
            pick.Tag="master-"+i;ports[i]=Pick([]);ports[i].Width=151;ports[i].Tag="master-port-"+i;
            void Select(string folder)
            {
                var design=JsonFiles.Read(Path.Combine(folder,"layout.json"),32*1024*1024);
                var pins=design.Get(role);
                if(pins.ValueKind!=JsonValueKind.Object || design.Get("clock").ValueKind==JsonValueKind.String)
                    throw new InvalidDataException("请选择具有引脚的组合逻辑模块。");
                paths[i]=folder;
                path.Text=folder;path.ToolTip=folder;path.CaretIndex=folder.Length;
                ports[i].ItemsSource=pins.EnumerateObject().Select(k=>k.Name).ToArray();
                ports[i].SelectedIndex=0;
            }
            pick.SelectionChanged+=(_,_)=>{
                if(pick.SelectedIndex<0)return;
                try{Select(choices[pick.SelectedIndex].Folder);}
                catch(Exception ex){pick.SelectedIndex=-1;paths[i]="";ports[i].ItemsSource=null;path.Text="";Problem(ex.Message);}
            };
            var browse=Button("打开目录",()=>{
                var dialog=new OpenFolderDialog{Title=label,Multiselect=false};
                if(dialog.ShowDialog(this)==true)
                {
                    try{Select(dialog.FolderName);pick.SelectedIndex=-1;}
                    catch(Exception ex){Problem(ex.Message);}
                }
            });
            body.Children.Add(Horizontal(BlockArt.Icon(i==0?"lamp":"lever",27).Gap(right:9),Text(label,16,strong:true)).Gap(4,8));
            body.Children.Add(Split(pick,ports[i],gap:9).Gap(bottom:7));
            body.Children.Add(Split(path,browse,gap:9).Gap(bottom:12));
        }
        body.Children.Add(Rule(5));
        body.Children.Add(Even(Column(Text("顶层模块",12,"Sub").Gap(bottom:5),title).Gap(right:8),
            Column(Text("连接距离（格）",12,"Sub").Gap(bottom:5),length).Gap(right:8),
            Column(Text("连接工艺",12,"Sub").Gap(bottom:5),line)).Gap(7,9));
        body.Children.Add(Text("选择固定周边引脚的组合逻辑工程。铁轨仅适用于起始电平为低、单次改变一个输入且不会产生毛刺的连接。",12,"Sub"));
        async Task Connect()
        {
            if(paths.Any(string.IsNullOrEmpty)||ports.Any(p=>p.SelectedItem==null))throw new InvalidDataException("请选择两个工程及对应接口。");
            if(!int.TryParse(length.Text,out int span)||span is <7 or >256)throw new InvalidDataException("连接距离应为 7 到 256 格。");
            await BuildDevice(title.Text.Trim(),paths[0],"重放硬宏证明与验证互连",["link",paths[0],paths[1],
                   "--connect",ports[0].SelectedItem+":"+ports[1].SelectedItem,"--link-span",span.ToString(),
                   "--io",line.SelectedIndex==1?"rail":"pads","--top",title.Text.Trim()]);
        }
        var route=AsyncButton("连接并验证",Connect,"PrimaryButton");
        route.Tag="master-route";
        var back=AsyncButton("返回模板",()=>Navigate("Library"));
        var header=Bar("连接组合硬宏","已证明的工程或解压后的硬宏目录均可用。",back.Gap(right:9),route);
        ContentPanel.Content=Rows(Scroll(panel.Gap(2,12,18,18)),header);
        Status("保留两个模块的内部布线，顶层引脚按新布局重新编号。");
        return Task.CompletedTask;
    }
}
