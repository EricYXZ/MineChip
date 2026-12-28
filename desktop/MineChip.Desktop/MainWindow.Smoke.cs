using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using MineChip.Desktop.Services;

namespace MineChip.Desktop;

public partial class MainWindow
{
    /// <summary>One representative multi-file RTL job, through the production editor and engine.</summary>
    internal async Task CheckApplication(string reportDir,string[] args)
    {
        if(!_env.Testing)throw new InvalidOperationException();
        static void Check(bool condition,string issue){if(!condition)throw new InvalidOperationException(issue);}
        WindowStartupLocation=WindowStartupLocation.Manual;
        Left=-29000;Top=-29000;Width=1440;Height=910;
        ShowActivated=false;ShowInTaskbar=false;Opacity=0;
        Show();
        var screens=new List<string>();
        async Task Capture(string name,int width=1440,int height=910)
        {
            Width=width;Height=height;
            await Dispatcher.InvokeAsync(()=>{},DispatcherPriority.ApplicationIdle);
            FrameGrid.UpdateLayout();
            await Task.Delay(175);
            await Dispatcher.InvokeAsync(()=>{},DispatcherPriority.ApplicationIdle);
            var bitmap=new RenderTargetBitmap((int)FrameGrid.ActualWidth,(int)FrameGrid.ActualHeight,96,96,PixelFormats.Pbgra32);
            bitmap.Render(FrameGrid);var encoder=new PngBitmapEncoder();
            encoder.Frames.Add(BitmapFrame.Create(bitmap));
            using var stream=File.Create(Path.Combine(reportDir,name+".png"));
            encoder.Save(stream);screens.Add(name);
        }
        static IEnumerable<DependencyObject> Visuals(DependencyObject root)
        {
            yield return root;
            for(int i=0;i<VisualTreeHelper.GetChildrenCount(root);i++)
                foreach(var item in Visuals(VisualTreeHelper.GetChild(root,i)))yield return item;
        }
        T Widget<T>(string tag) where T:FrameworkElement =>
            Visuals(ContentPanel).OfType<T>().Single(e=>Equals(e.Tag,tag));

        await StartAsync();
        if(_env.ProjectOnLaunch==null)
        {
            Check(_view=="Home" && Selected==null && !_rtl.HasFiles && !_showLog,"startup must be an empty RTL project");
            await Capture("workbench");
            Check(!Widget<ComboBox>("top-module").IsEnabled && !Widget<Button>("build-redstone").IsEnabled,"empty project permits a build");
            await Capture("workbench-small",1000,674);
            Check(Widget<Button>("add-sources").IsVisible,"cannot open RTL on a small window");
        }
        else await Capture("opened");
        object? project=null;
        if(args.Contains("--self-test"))
        {
            Check(_env.CanCompile,"local toolchain missing");
            string test=Path.Combine(reportDir,"rtl");
            Directory.CreateDirectory(test);
            string leaf=Path.Combine(test,"bcd_counter.sv");
            string top=Path.Combine(test,"counter_panel.v");
            var origin=File.ReadAllBytes(Path.Combine(_env.Samples,"clocked","bcd_counter.sv"));
            File.WriteAllBytes(leaf,origin);
            const string wrapper="// Four physical lamps, one reset lever, one board clock.\nmodule counter_panel(input wire clk, input wire reset, output wire [3:0] q);\n    bcd_counter digit(.clk(clk), .reset(reset), .q(q));\nendmodule\n";
            File.WriteAllText(top,wrapper);
            Width=1440;Height=910;FrameGrid.UpdateLayout();
            await OpenMany([leaf,top]);await Capture("sources");
            var modules=Widget<ComboBox>("top-module");
            Check(modules.Items.Count==2&&modules.IsEnabled&&_rtl.SourceNames.Count==2,"missing module or source");
            modules.SelectedItem="bcd_counter";Check(_rtl.Top=="bcd_counter","ignored top selection");
            modules.SelectedItem="counter_panel";
            Check(_rtl.Top=="counter_panel","top-module chooser detached from editor");
            Widget<ComboBox>("--clock-source").SelectedIndex=1;
            Widget<ComboBox>("--effort").SelectedIndex=0;
            Check(_rtl.GetOption("--clock-source")=="ring","redstone clock did not propagate");
            _rtl.SelectSource(1);
            string snapshot=Path.Combine(reportDir,"counter_panel.minechip");
            _rtl.SaveProjectFile(snapshot);
            await NewProject();
            await OpenPathAsync(snapshot);
            Check(_rtl.Top=="counter_panel" && _rtl.GetOption("--clock-source")=="ring" &&
                _rtl.SourceNames.SequenceEqual(["bcd_counter.sv","counter_panel.v"]) && _rtl.ActiveIndex==1 &&
                _rtl.Code.Source.Replace("\r\n","\n")==wrapper,"incomplete project snapshot");
            await Navigate("Code");
            await Capture("rtl");await Capture("rtl-small",1000,674);
            Check(_rtl.Code.ActualWidth>280 && _rtl.Code.ActualHeight>158,"source editor is occluded");
            Width=1440;Height=910;
            await CompileRtl();
            var design=_data??throw new InvalidOperationException("missing compiled board");
            Check(_view=="Layout" && design.Project.State=="LAYOUT_PROVED" && design.Project.Top=="counter_panel","RTL build failed");
            Check(design.Files.Take(2).Select(a=>a.Kind).SequenceEqual(["litematic","nbt"]),"missing projection or structure");
            Check(File.ReadAllBytes(leaf).SequenceEqual(origin) && File.ReadAllText(top)==wrapper,"input file changed");
            await Capture("layout");
            await Capture("layout-small",1000,674);
            await Navigate("Sim");
            var sim=_sim??throw new InvalidOperationException("simulation not connected");
            await sim.InitializeAsync();
            Check(sim.Clock=="clk" && sim.Inputs.ContainsKey("reset"),"incorrect physical ports");
            await sim.EvaluateAsync(5);
            Check(sim.Cycle==5 && sim.Outputs["q[0]"]==1 && sim.Outputs["q[1]"]==0 && sim.Outputs["q[2]"]==1,"clocked circuit did not count to five");
            await Capture("simulation");
            sim.SetInput("reset",true);await sim.EvaluateAsync(1);
            Check(sim.Outputs.Values.All(v=>v==0),"reset lever did not clear the four physical outputs");
            Check(sim.SessionTrace.Samples.Count==3 && sim.SessionTrace.Samples[1].Edge=="5" &&
                sim.SessionTrace.Samples[1].Outputs=="1010","incorrect physical sample history");
            await Navigate("Wave");await Capture("wave");
            var selector=Widget<ComboBox>("trace-picker");
            selector.SelectedItem=sim.SessionTrace.Source;
            await Capture("wave-sim");
            Check(Widget<Slider>("trace-position").Maximum==3,"trial samples did not reach the waveform viewer");
            await Navigate("Pins");await Capture("pins");
            await Navigate("Materials");await Capture("materials");
            Check(_inventory!=null && _inventory.Blocks==design.Count && _inventory.Items.Sum(m=>m.Count)==design.Count,"material count mismatch");
            File.WriteAllText(Path.Combine(reportDir,"materials.csv"),_inventory!.Csv(),new System.Text.UTF8Encoding(true));
            await Navigate("Proof");await Capture("proof");
            await Navigate("Export");await Capture("export");
            foreach(var file in design.Files)await file.CopyCheckedAsync(Path.Combine(reportDir,file.Name),CancellationToken.None);
            await VerifyOutputs(design);ShowLog(false);
            project=new{top=design.Project.Top,state=design.Project.State,path=design.Project.Folder,files=_rtl.SourceNames,blocks=design.Count,
                dimensions=design.Size,period_gt=design.Period,chunks=_inventory.Chunks,materials=_inventory.Items.Count,
                outputs=design.Files.Select(f=>f.Name),clock_test="5 pulses => 0101; reset + 1 pulse => 0000"};
            await OpenPathAsync(design.Files[0].FilePath);
            Check(Selected?.State=="IMPORTED"&&_data!.Count==design.Count,"import did not restore the physical layout");
            await Capture("reopened");
            await NewProject();
            Check(Selected==null && !_rtl.HasFiles && _view=="Home","new design inherited the previous project");
        }
        if(args.Contains("--library")){await Navigate("Library");await Capture("templates");}
        var receipt=new {status="PASS",_env.Packaged,runtime=_env.CanCompile,project,screens};
        JsonFiles.AtomicWrite(Path.Combine(reportDir,"check.json"),JsonSerializer.Serialize(receipt,new JsonSerializerOptions{WriteIndented=true}));
    }
}
