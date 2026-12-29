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
                ["hex_hold"]="模拟锁存器",["hex_mux"]="十六选一",["hex_decode"]="独热译码",["hex_display"]="运算与显示",
                ["hex_store"]="双级锁存",["hex_fork"]="多路分支",["hex_split"]="饱和加法与分支",
                ["hex_fade"]="双级保持与比较",["hex_join"]="分支与汇合",["hex_parallel"]="双总线并行运算",
                ["hex_wrap"]="四位加法"
            };
            foreach(var file in Directory.EnumerateFiles(directory).Where(f=>Path.GetExtension(f).ToLowerInvariant() is ".json" or ".sv" or ".v").OrderBy(n=>n))
            {
                var id=Path.GetFileNameWithoutExtension(file);
                var element=ArtAction(id is "hex_hold" or "hex_fade" or "hex_store"?"bulb":id=="hex_display"?"lamp":"comparator",
                                    names.GetValueOrDefault(id,id),()=>CompileHex(file),size:22);
                element.Tag=id;element.ToolTip=id+"  ·  生成版图和完整预检";element.MinWidth=140;
                shelf.Children.Add(element.Gap(0,6,0,6));
            }
            var open=AsyncButton("打开强度设计",async()=>{
                var file=new OpenFileDialog{Title="打开 Hex 信号强度设计",Filter="MineChip Hex|*.json;*.sv;*.v|SystemVerilog|*.sv;*.v|JSON|*.json"};
                if(file.ShowDialog(this)==true)await CompileHex(file.FileName);
            });
            root.Children.Add(Box(Column(Split(Column(Text("信号强度  0–15",17,strong:true),
                     Text("每条红石线传输一个十六进制数。打开 SystemVerilog 或 JSON，在本机编译与验证。",12,"Sub").Gap(5,10)),open,gap:10),shelf),14).Gap(0,11,19,19));
        }
        var button=ArtAction("rail","连接硬宏",OpenConnector);
        button.Tag="link-masters";
        root.Children.Add(Box(Split(Column(Text("组合与时序硬宏",17,strong:true),
             Text("用单线或总线连接已证明的模块。更换外设时可复用已有布局。",12,"Sub").Gap(5)),button,gap:12),14).Gap(0,5,19,19));
    }

    private async Task CompileHex(string file)
    {
        string top;
        if(Path.GetExtension(file).ToLowerInvariant() is ".sv" or ".v")
            top=RtlSources.SuggestTop([RtlWorkbench.FromFile(file,false)]);
        else
        {
            var spec=JsonFiles.Read(file,1024*1024);
            if(spec.Text("format") is not ("minechip/hex-1" or "minechip/hex-2"))
                throw new InvalidDataException("请选择 Hex 格式的 JSON 或 SystemVerilog 源文件。");
            top=spec.Text("top");
        }
        await BuildDevice(top,file,"检查信号强度与锁存窗口",["hex",file]);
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
        var paths=new List<string>();
        var ports=new[]{Pick([]),Pick([])};
        var endpoints=new List<(string[] Outputs,string[] Inputs)>();
        var links=new List<(ComboBox Source,ComboBox Target)>();
        var modules=Column();
        var extra=Column();
        var body=Column(modules);
        var panel=Box(body,18);
        panel.MaxWidth=840;
        panel.HorizontalAlignment=HorizontalAlignment.Stretch;
        static string Instance(int index)=>index switch {0=>"src",1=>"dst",_=>"m"+index};
        static string[] Pins(JsonElement design,string role)
        {
            var pins=design.Get(role);
            if(pins.ValueKind!=JsonValueKind.Object)throw new InvalidDataException("请选择具有周边引脚的硬宏。");
            var bits=pins.EnumerateObject().Select(k=>k.Name).Where(n=>n!=design.Text("clock")).ToArray();
            var buses=bits.Where(n=>n.Contains('[')).Select(n=>n.Split('[')[0]).Distinct();
            return buses.Concat(bits).ToArray();
        }
        void RefreshLinks()
        {
            var sources=endpoints.SelectMany((row,i)=>row.Outputs.Select(n=>Instance(i)+"."+n)).ToArray();
            var targets=endpoints.SelectMany((row,i)=>row.Inputs.Select(n=>Instance(i)+"."+n)).ToArray();
            static void Update(ComboBox field,string[] options)
            {
                var old=field.SelectedItem as string;
                field.ItemsSource=options;
                field.SelectedItem=old;
            }
            foreach(var (source,target) in links){Update(source,sources);Update(target,targets);}
        }
        void AddModule()
        {
            int i=paths.Count;
            paths.Add("");endpoints.Add(([],[]));
            var label=(i switch {0=>"输出硬宏",1=>"接收硬宏",_=>"扩展硬宏"})+"  ·  "+Instance(i);
            var path=Input("","也可以打开解压后的硬宏包");path.IsReadOnly=true;
            var pick=Pick(choices.Select(p=>p.BoardLabel).ToArray(),-1);
            pick.Tag="master-"+i;
            void Select(string folder)
            {
                var design=JsonFiles.Read(Path.Combine(folder,"layout.json"),256*1024*1024);
                endpoints[i]=(Pins(design,"outputs"),Pins(design,"inputs"));
                paths[i]=folder;
                path.Text=folder;path.ToolTip=folder;path.CaretIndex=folder.Length;
                if(i<2)
                {
                    ports[i].ItemsSource=i==0?endpoints[i].Outputs:endpoints[i].Inputs;
                    ports[i].SelectedIndex=0;
                }
                RefreshLinks();
            }
            pick.SelectionChanged+=(_,_)=>{
                if(pick.SelectedIndex<0)return;
                try{Select(choices[pick.SelectedIndex].Folder);}
                catch(Exception ex)
                {
                    pick.SelectedIndex=-1;paths[i]="";endpoints[i]=([],[]);path.Text="";
                    if(i<2)ports[i].ItemsSource=null;
                    RefreshLinks();Problem(ex.Message);
                }
            };
            var browse=Button("打开目录",()=>{
                var dialog=new OpenFolderDialog{Title=label,Multiselect=false};
                if(dialog.ShowDialog(this)==true)
                {
                    try{Select(dialog.FolderName);pick.SelectedIndex=-1;}
                    catch(Exception ex){Problem(ex.Message);}
                }
            });
            var heading=Horizontal(BlockArt.Icon(i==0?"lamp":"lever",25).Gap(right:9),Text(label,15,strong:true));
            var part=Column();
            if(i<2)
            {
                ports[i].Width=151;ports[i].Tag="master-port-"+i;
                part.Children.Add(heading.Gap(3,7));
                part.Children.Add(Split(pick,ports[i],gap:9).Gap(bottom:7));
            }
            else
            {
                var remove=Button("移除",()=>{
                    if(i!=paths.Count-1){Problem("请从最后一个扩展硬宏开始移除。");return;}
                    paths.RemoveAt(i);endpoints.RemoveAt(i);modules.Children.Remove(part);RefreshLinks();
                });
                part.Children.Add(Split(heading,remove).Gap(3,7));
                part.Children.Add(pick.Gap(bottom:7));
            }
            part.Children.Add(Split(path,browse,gap:9).Gap(bottom:10));
            modules.Children.Add(part);
        }
        void AddWire()
        {
            var source=Pick([],-1);var target=Pick([],-1);
            source.ToolTip="输出引脚或总线";target.ToolTip="接收引脚或总线";
            links.Add((source,target));
            var pair=Even(source.Gap(right:8),target.Gap(right:8));
            var row=Column();
            var remove=Button("移除",()=>{links.Remove((source,target));extra.Children.Remove(row);});
            row.Children.Add(Split(pair,remove).Gap(bottom:7));extra.Children.Add(row);
            RefreshLinks();
        }
        AddModule();AddModule();
        body.Children.Add(extra);
        body.Children.Add(Horizontal(Button("添加硬宏",AddModule).Gap(right:8),Button("添加连线",AddWire)).Gap(1,8));
        body.Children.Add(Rule(5));
        body.Children.Add(Even(Column(Text("顶层模块",12,"Sub").Gap(bottom:5),title).Gap(right:8),
            Column(Text("连接距离（格）",12,"Sub").Gap(bottom:5),length).Gap(right:8),
            Column(Text("连接工艺",12,"Sub").Gap(bottom:5),line)).Gap(7,9));
        var previous=Input("","打开已有互联工程，锁定未改动的模块");previous.IsReadOnly=true;
        var reuse=Button("复用布局",()=>{
            var dialog=new OpenFolderDialog{Title="打开旧版互联工程",Multiselect=false};
            if(dialog.ShowDialog(this)==true)previous.Text=dialog.FolderName;
        });
        body.Children.Add(Split(previous,Horizontal(reuse.Gap(right:7),Button("清除",()=>previous.Text="")),gap:9).Gap(bottom:9));
        body.Children.Add(Text("首条连线从 src 到 dst。选择总线名可同时连接所有位。多线或时序工程使用中继器，距离取模块间距。动力铁轨适用于无毛刺的单线组合逻辑。",12,"Sub"));
        async Task Connect()
        {
            if(paths.Any(string.IsNullOrEmpty)||ports.Any(p=>p.SelectedItem==null)||
               links.Any(w=>w.Source.SelectedItem==null||w.Target.SelectedItem==null))
                throw new InvalidDataException("请选择全部工程和对应接口。");
            if(!int.TryParse(length.Text,out int span)||span is <7 or >256)throw new InvalidDataException("连接距离应为 7 到 256 格。");
            var command=new List<string>{"link"};
            command.AddRange(paths);
            command.AddRange(["--connect",ports[0].SelectedItem+":"+ports[1].SelectedItem,"--link-span",span.ToString(),
                   "--io",line.SelectedIndex==1?"rail":"pads","--top",title.Text.Trim()]);
            foreach(var wire in links)command.AddRange(["--connect",wire.Source.SelectedItem+":"+wire.Target.SelectedItem]);
            if(previous.Text.Length>0)command.AddRange(["--reuse",previous.Text]);
            await BuildDevice(title.Text.Trim(),paths[0],"重放硬宏证明与验证互连",command);
        }
        var route=AsyncButton("连接并验证",Connect,"PrimaryButton");
        route.Tag="master-route";
        var back=AsyncButton("返回模板",()=>Navigate("Library"));
        var header=Bar("连接硬宏","使用已证明的工程或解压后的硬宏目录。",back.Gap(right:9),route);
        ContentPanel.Content=Rows(Scroll(panel.Gap(2,12,18,18)),header);
        Status("固定核心，复用内部布线并验证顶层互联。");
        return Task.CompletedTask;
    }
}
