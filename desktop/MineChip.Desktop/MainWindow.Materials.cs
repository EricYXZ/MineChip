using System.IO;
using System.Text;
using System.Windows;
using System.Windows.Controls;
using Microsoft.Win32;
using MineChip.Desktop.Services;
using MineChip.Desktop.Views;
using static MineChip.Desktop.Views.Ui;

namespace MineChip.Desktop;

public partial class MainWindow
{
    private BlockInventory? _inventory;
    private string? _inventoryPath;
    private async Task<BlockInventory> CollectMaterials(DesignData data,CancellationToken token)
    {
        string source=data.Project.Layout;
        if(data.Project.IsBurn&&!File.Exists(source)&&_loadedLayout!=null)source=_loadedLayout;
        var file=new FileInfo(source);
        if(!file.Exists)throw new InvalidDataException("请先打开实体版图。");
        string key=$"{source}|{file.Length}|{file.LastWriteTimeUtc.Ticks}";
        if(_inventoryPath==key&&_inventory!=null)return _inventory;
        var result=await Task.Run(()=>BlockInventory.Read(source,token),token);
        token.ThrowIfCancellationRequested();
        _inventory=result;_inventoryPath=key;
        return result;
    }
    private FrameworkElement MaterialsPage(DesignData data,BlockInventory inventory)
    {
        var query=Input();query.MinWidth=150;query.MaxWidth=262;query.ToolTip="筛选方块名或原版 ID";
        var save=Button("导出材料 CSV",()=>{
            try {
                var dialog=new SaveFileDialog{Title="保存方块清单",DefaultExt=".csv",FileName=data.Project.Top+"-materials.csv",
                    Filter="方块清单|*.csv",OverwritePrompt=true};
                if(dialog.ShowDialog(this)!=true)return;
                ProtectSource(dialog.FileName);
                File.WriteAllText(dialog.FileName,inventory.Csv(),new UTF8Encoding(true));
                Status("已保存材料清单  ·  "+dialog.FileName);
            }catch(Exception ex){Problem(ex.Message);}
        },"PrimaryButton");
        var head=Bar("材料与区块",$"{inventory.Items.Count} 种材料    /    {inventory.Blocks:N0} 个方块",
            Text("筛选",13,"Sub").Gap(right:8),query,save.Gap(left:9),
            AsyncButton("施工图",()=>Navigate("Layers")).Gap(left:9));
        var rows=new ListBox{Background=Brush("Canvas"),BorderThickness=new Thickness(0),ItemContainerStyle=Ui.Style("RailItem")};
        ScrollViewer.SetHorizontalScrollBarVisibility(rows,ScrollBarVisibility.Disabled);
        var total=Text("",13,"Sub");
        void Filter()
        {
            rows.Items.Clear();int count=0;
            foreach(var item in inventory.Items)
            {
                var needle=query.Text.Trim();
                if(!item.Name.Contains(needle,StringComparison.OrdinalIgnoreCase) &&
                   !item.Id.Contains(needle,StringComparison.OrdinalIgnoreCase))continue;
                var label=Horizontal(BlockArt.Icon(item.Icon,32).Gap(right:10),
                    Column(Text(item.Name,14,strong:true,wrap:false),Text(item.Id,12,"Sub",true,wrap:false).Gap(2)));
                var locate=AsyncButton("定位",()=>Locate(item.Point),"FlatButton","前往 "+item.Point);
                var body=Split(label,Horizontal(Fixed(Text(item.Count.ToString("N0"),14,"Main",true),95),
                    Fixed(Text(item.Stacks,13,"Warm",true),117),locate));
                body.Tag=item.Point;body.ToolTip=$"样本坐标  {item.Point}";
                rows.Items.Add(body);count+=item.Count;
            }
            total.Text=$"当前显示 {rows.Items.Count} 种材料，共 {count:N0} 个方块";
        }
        query.TextChanged+=(_,_)=>Filter(); Filter();
        rows.MouseDoubleClick+=async(_,_)=>{if(rows.SelectedItem is Grid{Tag:string point})await Safe(()=>Locate(point));};
        var titles=Split(Text("材料名称与原版 ID",12,"Sub"),Horizontal(
            Fixed(Text("数量",12,"Sub"),95),Fixed(Text("按 64 个一组",12,"Sub"),117),Fixed(Text("版图",12,"Sub"),61)));
        var table=Rows(rows,Box(titles,11,false,"Lift",0),total.Gap(10,2,2));
        var right=Column(Horizontal(BlockArt.Icon("chest",30).Gap(right:10),Text("施工统计",16,strong:true)),
            Rule(),Pair("硬件占用",Fmt(inventory.Chunks," 个区块")),
            Pair("区块 X",$"{inventory.Left} … {inventory.Right}"),
            Pair("区块 Z",$"{inventory.North} … {inventory.South}"),
            Pair("高度 Y",$"{inventory.MinY} … {inventory.MaxY}"),
            Pair("最密区块",$"{inventory.BusiestX}, {inventory.BusiestZ}"),
            Pair("该区块方块数",Fmt(inventory.Peak)),Rule(14),
            Text("按版图坐标每 16 × 16 格统计一个区块。移动投影后，跨区块的情况可能改变。",12.5,"Sub"),
            Text("红石线计作红石粉，墙上的火把和直立火把合并统计。数量按放置位置估算，多格物品请以实际合成为准。",12.5,"Sub").Gap(12));
        var content=Split(table,Box(Scroll(right)),_compact?224:278,15);
        return Rows(content.Gap(0,17,20,20),head);
    }
}
