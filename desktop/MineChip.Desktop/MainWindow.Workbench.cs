using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;
using Microsoft.Win32;
using MineChip.Desktop.Views;
using static MineChip.Desktop.Views.Ui;

namespace MineChip.Desktop;

public partial class MainWindow
{
    // The file list, module picker and editor all address the very same compilation units.
    // No example, previous board or inferred signal is loaded into a fresh project.
    private static Border Relief(UIElement content,bool inset=false,double weight=3,string fill="Stone")
    {
        var light=new SolidColorBrush(Color.FromRgb(246,246,246));
        var dark=new SolidColorBrush(Color.FromRgb(81,81,82));
        var material=fill=="Stone"?PixelSurfaces.Stone:fill=="Panel"?PixelSurfaces.Slot:Brush(fill);
        var inner=new Border{Background=material,Child=content};
        var grid=new Grid{Background=material};
        grid.Children.Add(inner);
        grid.Children.Add(new Border{IsHitTestVisible=false,BorderThickness=new Thickness(weight,weight,0,0),BorderBrush=inset?dark:light});
        grid.Children.Add(new Border{IsHitTestVisible=false,BorderThickness=new Thickness(0,0,weight,weight),BorderBrush=inset?light:dark});
        return new Border{Background=Brush("Edge"),BorderBrush=Brush("Edge"),BorderThickness=new Thickness(inset?0:3),
            Child=grid,SnapsToDevicePixels=true};
    }
    private static Grid Even(params FrameworkElement[] controls)
    {
        var grid=new Grid();
        for(int i=0;i<controls.Length;i++)
        {
            grid.ColumnDefinitions.Add(new ColumnDefinition());
            Grid.SetColumn(controls[i],i);
            grid.Children.Add(controls[i]);
        }
        return grid;
    }
    private static Button ArtAction(string name,string text,Func<Task> action,string style="BaseButton",int size=24)
    {
        var button=AsyncButton("",action,style);
        button.Content=Horizontal(BlockArt.Icon(name,size).Gap(right:7),new TextBlock{Text=text,VerticalAlignment=VerticalAlignment.Center});
        System.Windows.Automation.AutomationProperties.SetName(button,text);
        return button;
    }

    private static TextBlock StoneLabel(string label,double size=14,bool strong=true)
    {
        var text=Text(label,size>=20?24:16,"Charcoal",false,false,false);
        text.FontFamily=Token<FontFamily>("PixelUI");
        return text;
    }
    private async Task ChooseRtl()
    {
        var dlg=new OpenFileDialog{Multiselect=true,Filter="RTL 源码|*.sv;*.v|SystemVerilog|*.sv|Verilog|*.v",Title="添加 RTL 源文件"};
        if(dlg.ShowDialog(this)==true)await OpenMany(dlg.FileNames);
    }
    private async Task OpenStation()
    {
        var dlg=new OpenFolderDialog{Title="选择 MineChip 工程或含 .sv、.v 源码的目录",Multiselect=false};
        if(dlg.ShowDialog(this)==true)await OpenPathAsync(dlg.FolderName);
    }

    private FrameworkElement ProjectPage()
    {
        bool ready=_rtl.HasFiles;
        bool special=_rtl.SnakeProject;
        var root=new Grid{Background=PixelSurfaces.Rock,Tag="empty-workbench"};
        root.Children.Add(new ValleyScene());
        var chassis=new Grid{MaxWidth=1124,MaxHeight=656,Margin=new Thickness(32,18,32,20)};
        chassis.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});
        chassis.RowDefinitions.Add(new RowDefinition());
        chassis.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});
        var title=Horizontal(BlockArt.Icon("work",42).Gap(right:11),
            StoneLabel(ready?"红石工程":"新建红石工程",23));
        var open=ArtAction("folder","打开工程目录",OpenStation);
        open.ToolTip="打开已生成的工程，或读取目录中的 RTL 源文件";
        var saveProject=Button("保存工程",SaveSourceSnapshot,"BaseButton","保存 RTL 源码、顶层和编译选项    Ctrl+Alt+S");
        saveProject.Visibility=Visible(ready && !special);saveProject.Height=open.Height=40;
        var heading=Split(title,Horizontal(saveProject.Gap(right:8),open),gap:10);
        heading.Margin=new Thickness(19,11,19,10);
        chassis.Children.Add(heading);

        var body=new Grid{Margin=new Thickness(20,0,20,2)};
        body.ColumnDefinitions.Add(new ColumnDefinition{Width=new GridLength(1.58,GridUnitType.Star)});
        body.ColumnDefinitions.Add(new ColumnDefinition{Width=new GridLength(1,GridUnitType.Star)});
        Grid.SetRow(body,1);chassis.Children.Add(body);
        var leftTitle=Horizontal(BlockArt.Icon("rtl",23).Gap(right:7),Text("RTL 源文件",15,"Main",strong:true));
        var sourceHeader=Split(leftTitle,Text(ready?$"{_rtl.SourceNames.Count} 个文件":"0 个文件",13,"Sub"));
        sourceHeader.Margin=new Thickness(17,13,19,5);
        var files=new Grid();
        StackPanel? summary=null;
        if(!ready)
        {
            var emblem=BlockArt.Icon("bench-on",348);
            emblem.Width=348;emblem.Height=138;
            var dropLabel=Text("将 RTL 源文件拖到这里",21,"Main");
            dropLabel.FontFamily=Token<FontFamily>("PixelUI");
            dropLabel.HorizontalAlignment=HorizontalAlignment.Center;
            var formats=Text("SystemVerilog  .sv     /     Verilog  .v",14,"Sub",mono:true);
            formats.HorizontalAlignment=HorizontalAlignment.Center;
            var create=ArtAction("new","新建 RTL",StartSource);
            var add=ArtAction("folder","添加源码",ChooseRtl,"PrimaryButton");
            add.Margin=new Thickness(0,0,9,0);add.MinWidth=138;create.MinWidth=127;
            add.Height=create.Height=42;
            add.Tag="add-sources";
            var buttons=Horizontal(add,create);
            buttons.HorizontalAlignment=HorizontalAlignment.Center;
            var empty=Column(emblem.Gap(0,11),dropLabel,formats.Gap(6,17),buttons);
            empty.HorizontalAlignment=HorizontalAlignment.Center;
            var fit=new Viewbox{Stretch=Stretch.Uniform,StretchDirection=StretchDirection.DownOnly,
                Margin=new Thickness(9,1,9,12),Child=empty};
            files.Children.Add(fit);
        }
        else
        {
            var list=new ListBox{Background=Brush("Canvas"),BorderThickness=new Thickness(0),
                ItemContainerStyle=Ui.Style("RailItem"),Tag="source-list"};
            ScrollViewer.SetHorizontalScrollBarVisibility(list,ScrollBarVisibility.Disabled);
            foreach(var name in _rtl.SourceNames)
            {
                int index=list.Items.Count;
                var label=Horizontal(Text((index+1).ToString("00"),12,"Low",true).Gap(right:11),BlockArt.Icon("file",24));
                var row=Split(Text(name,14,"Main",true,wrap:false).Gap(5,5,9),Text(Path.GetExtension(name),12,"Sub",true));
                var container=new Grid();
                container.ColumnDefinitions.Add(new ColumnDefinition{Width=GridLength.Auto});
                container.ColumnDefinitions.Add(new ColumnDefinition());
                container.Children.Add(label);Grid.SetColumn(row,1);container.Children.Add(row);
                container.ToolTip=name;list.Items.Add(container);
            }
            list.SelectedIndex=Math.Max(0,_rtl.ActiveIndex);
            list.SelectionChanged+=(_,_)=>{if(list.SelectedIndex>=0)_rtl.SelectSource(list.SelectedIndex);};
            list.MouseDoubleClick+=async(_,_)=>await Safe(()=>Navigate("Code"));
            var add=ArtAction("folder","追加文件",ChooseRtl);add.IsEnabled=!special;
            var clear=AsyncButton("清空",NewProject,"FlatButton");
            var buttons=Split(add,clear);
            var image=BlockArt.Icon("bench-on",174);image.Height=69;
            summary=Horizontal(image,Column(Text("源文件已就绪",14,"Accent",strong:true),
                Text("双击文件进入编辑器",12,"Sub").Gap(top:4)).Gap(left:13));
            summary.Visibility=Visible(!_compact);
            files.Children.Add(Rows(list.Gap(6,8),summary,buttons).Gap(4,15,16,16));
        }
        var well=Relief(Rows(files,sourceHeader),true,3,"Panel");
        Grid.SetColumn(well,0);body.Children.Add(well);
        var parameters=new Grid{Margin=new Thickness(22,0,0,0)};
        Grid.SetColumn(parameters,1);body.Children.Add(parameters);
        var entries=new StackPanel();
        var modules=_rtl.DiscoveredModules.ToList();
        if(ready&&_rtl.Top!=""&&!modules.Contains(_rtl.Top))modules.Insert(0,_rtl.Top);
        var top=Pick(ready?modules.ToArray():["添加源码后选择"],ready?Math.Max(0,modules.IndexOf(_rtl.Top)):0);
        top.Tag="top-module";top.FontFamily=Token<FontFamily>("MonoUI");top.FontSize=15;
        top.IsEnabled=ready&&!special&&modules.Count>0;
        top.SelectionChanged+=(_,_)=>{if(top.SelectedItem is string m){_rtl.SetTop(m);RefreshCaption();}};
        var topLine=Split(StoneLabel("顶层模块"),Text(ready?$"{modules.Count} 个候选":"",12,"Carved"));
        entries.Children.Add(topLine.Gap(1,6));entries.Children.Add(top);
        ComboBox Option(string key,(string value,string name)[] choices)
        {
            int active=Array.FindIndex(choices,t=>t.value==_rtl.GetOption(key));
            var picker=Pick(choices.Select(t=>t.name).ToArray(),Math.Max(active,0));picker.Tag=key;picker.IsEnabled=!special;
            picker.SelectionChanged+=(_,_)=>{if(picker.SelectedIndex>=0)_rtl.SetOption(key,choices[picker.SelectedIndex].value);};
            return picker;
        }
        if(_rtl.EventMode)
        {
            var version=Option("--target-version",[("26.4","Java 26.4"),("1.21.4","Java 1.21.4"),
                ("1.21.1","Java 1.21.1"),("1.20.4","Java 1.20.4")]);
            var gating=Option("--no-clock-gating",[("false","使能门控"),("true","数据回送")]);
            gating.ToolTip="寄存器默认按使能门控。锁存器使用独立的电平使能。";
            entries.Children.Add(Horizontal(BlockArt.Icon("clock",25).Gap(right:7),
                StoneLabel("多时钟域与锁存器")).Gap(14,4));
            entries.Children.Add(Text(_rtl.GetOption("--clock-source")=="ring"
                ?"板钟独立运行。切换输入前请先停钟。":"可独立触发时钟和异步复位。",13,"Carved").Gap(2,6));
            entries.Children.Add(Even(Column(StoneLabel("导出版本").Gap(10,6),version).Gap(right:5),
                Column(StoneLabel("寄存器写入").Gap(10,6),gating).Gap(left:5)));
            entries.Children.Add(Even(Column(StoneLabel("时钟源").Gap(6,4),Option("--clock-source",
                [("auto","自动"),("external","外部时钟"),("ring","板载环振")])).Gap(right:5),
                Column(StoneLabel("存储映射").Gap(6,4),Option("--mapper",
                [("auto","自动"),("bulb","铜灯触发器"),("factor","因式分解")])).Gap(left:5)));
            entries.Children.Add(Text("在「编辑 RTL → 约束」设置周期、铁轨或切回普通综合。",12,"Carved").Gap(8,2));
        }
        else
        {
            var objective=Option("--objective",[("balanced","均衡"),("compact","少占方块"),("quiet","减少方块更新"),("speed","缩短延迟"),("throughput","提高吞吐率"),("wallclock","墙钟频率")]);
            var timing=Option("--clock-source",[("auto","自动识别"),("ring","板载红石环振"),("external","外部时钟")]);
            var effort=Option("--effort",[("fast","快速"),("normal","标准"),("high","精细")]);
            entries.Children.Add(StoneLabel("优化目标").Gap(13,6));entries.Children.Add(objective);
            entries.Children.Add(Even(Column(StoneLabel("时钟源").Gap(13,6),timing).Gap(right:5),
                                      Column(StoneLabel("搜索力度").Gap(13,6),effort).Gap(left:5)));
            var io=Option("--io",[("pads","拉杆与红石灯"),("local","局部端子"),("rail","动力铁轨")]);
            var feedback=Option("--return-path",[("auto","自动选择"),("column","侦测器列"),("wall","墙柱传递"),("critical","按关键路径")]);
            io.ToolTip="周边拉杆与红石灯可直接接线。局部端子适合复用模块，动力铁轨接入矩阵边缘。";
            feedback.ToolTip="垂直传递可用侦测器列或墙柱。关键路径方式适用于折叠寄存器网格。";
            var physical=Even(Column(StoneLabel("输入与输出").Gap(13,6),io).Gap(right:5),
                              Column(StoneLabel("跨层回送").Gap(13,6),feedback).Gap(left:5));
            entries.Children.Add(physical);
        }
        var technology=Horizontal(BlockArt.Icon("repeater",27).Gap(right:7),StoneLabel("红石工艺   ·   Java 26.4",13));
        var explain=Text("采用原版方块，按红石刻与游戏刻计算延迟。",12,"Carved");
        var note=Column(technology,explain.Gap(top:4)).Gap(15,5);
        entries.Children.Add(note);
        var edit=AsyncButton("编辑 RTL",()=>Navigate("Code"));edit.IsEnabled=ready;
        var compile=ArtAction("layout","综合与布线",CompileRtl,"PrimaryButton");
        compile.Tag="build-redstone";compile.IsEnabled=ready&&_env.CanCompile&&_active==null;
        compile.Height=edit.Height=42;
        edit.Margin=new Thickness(0,0,7,0);
        var pair=Even(edit,compile);
        var config=Rows(Scroll(entries),null,pair.Gap(8,2));parameters.Children.Add(config);
        var examples=new[]{("logic","全加器","full_adder.sv"),("clock","BCD 计数器","clocked/bcd_counter.sv"),
            ("lamp","移位灯阵","clocked/shift_lights.sv"),("rom","字模 ROM","memory/rom/hex_font16.sv"),
            ("sram","4×4 存储阵列","memory/sram/sram_4x4.sv")};
        var shelf=new UniformGrid{Rows=1,Columns=examples.Length+1};
        foreach(var (art,caption,rel) in examples)
        {
            var path=Path.Combine(_env.Samples,rel);
            var choice=ArtAction(art,caption,async()=>{
                if(DiscardRtl())await LoadRtl([path],false);
            },"BaseButton",28);
            choice.HorizontalContentAlignment=HorizontalAlignment.Center;
            choice.FontSize=16;choice.Padding=new Thickness(4,4,4,5);choice.ToolTip=path;
            choice.Height=49;choice.Margin=new Thickness(0,0,5,0);
            choice.IsEnabled=File.Exists(path);
            shelf.Children.Add(choice);
        }
        var library=ArtAction("book","全部模板",()=>Navigate("Library"),"BaseButton",28);
        library.Height=49;library.Padding=new Thickness(5,4,5,5);shelf.Children.Add(library);
        var shelfLine=Split(StoneLabel("电路模板"),Text("打开副本，不会改写模板源文件",12,"Carved"));
        var bottom=Column(shelfLine.Gap(14,8),shelf).Gap(0,20,20,20);
        Grid.SetRow(bottom,2);chassis.Children.Add(bottom);
        var frame=Relief(chassis,false,4);
        // Keep the textured surround visible while letting the work area stretch down to 940×620.
        frame.MaxWidth=1130;frame.MaxHeight=637;
        chassis.Margin=new Thickness(4);
        frame.Margin=new Thickness(22,16,22,17);
        root.Children.Add(frame);
        root.SizeChanged+=(_,_)=>{
            bool tight=root.ActualHeight<655 || root.ActualWidth<960;
            note.Visibility=Visible(root.ActualHeight>=660);
            if(summary!=null)summary.Visibility=Visible(!tight);
            explain.Visibility=Visible(!tight);
            heading.Margin=new Thickness(19,tight?4:11,19,tight?4:10);
            bottom.Margin=new Thickness(20,0,20,tight?11:20);
            shelfLine.Margin=new Thickness(0,tight?6:14,0,tight?4:8);
            foreach(FrameworkElement item in shelf.Children)item.Height=tight?40:49;
            foreach(Button item in shelf.Children)
            {
                if(item.Content is StackPanel a&&a.Children[0] is BlockStamp sprite)
                    sprite.Visibility=Visible(root.ActualWidth>=918);
            }
        };
        return root;
    }
}
