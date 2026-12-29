using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using MineChip.Desktop.Services;
using MineChip.Desktop.Views;

namespace MineChip.Desktop;

public partial class MainWindow
{
    private async Task TestPortableDraft(string reportDir)
    {
        var home=Directory.CreateDirectory(Path.Combine(reportDir,"portable-"+Guid.NewGuid().ToString("N")[..6])).FullName;
        var inc=Directory.CreateDirectory(Path.Combine(home,"inc")).FullName;
        var rtl=Path.Combine(home,"probe.sv");
        var csv=Path.Combine(home,"vectors.csv");
        var file=Path.Combine(reportDir,"portable.minechip");
        var header=Path.Combine(inc,"defs.svh");
        File.WriteAllText(header,"\u0060define VALUE 1'b1\n");
        File.WriteAllText(Path.Combine(home,"image.hex"),"03\n");
        File.WriteAllText(csv,"inputs\n0\n1\n");
        File.WriteAllText(rtl,"\u0060include \"inc/defs.svh\"\nmodule probe(input a, output y);\n\u0060ifdef MEMORY\ninitial $readmemh(\"image.hex\", m);\n\u0060endif\nassign y = a ^ \u0060VALUE;\nendmodule\n");
        await NewProject();await OpenPathAsync(rtl);
        _rtl.SetOption("--trace",csv);
        _rtl.SetOption("--effort","fast");
        _rtl.SaveProjectFile(file,portable:true);
        File.WriteAllText(header,"changed\n");
        File.WriteAllText(csv,"changed\n");
        await NewProject();await OpenPathAsync(file);
        if(!_rtl.Portable)throw new InvalidDataException("missing bundled dependencies");
        var key=_rtl.ProjectKey;
        var job=_rtl.Prepare(_env);
        string Output(string relative)=>Path.Combine(job.Folder,relative);
        if(!File.ReadAllText(Output("sources/inc/defs.svh")).Contains("VALUE")||
           File.ReadAllText(Output("sources/image.hex"))!="03\n"||File.ReadAllText(Output("stimulus/vectors.csv"))!="inputs\n0\n1\n")
            throw new InvalidDataException("embedded data did not survive a project move");
        await Run("验证便携工程",job.Command);
        RunHistory.Record(job.Folder,"LAYOUT_PROVED");
        if(ProjectItem.TryOpen(job.Folder)?.State!="LAYOUT_PROVED")throw new InvalidDataException("portable project did not compile");
        foreach(string unsafePath in new[]{"../defs.svh","inc//x.svh","/outside.svh","c:foo.svh","a\\b.mem","aux.hex","rom.exe"})
        {
            bool rejected=false;
            try{RtlBundle.CheckName(unsafePath);}catch(InvalidDataException){rejected=true;}
            if(!rejected)throw new InvalidOperationException("unsafe bundle path accepted");
        }
        var bad=Path.Combine(reportDir,"invalid.minechip");
        File.WriteAllText(bad,File.ReadAllText(file).Replace("inc/defs.svh","../escape.svh"));
        bool denied=false;
        try{_rtl.LoadProjectFile(bad);}catch(InvalidDataException){denied=true;}
        if(!denied||_rtl.ProjectKey!=key||File.Exists(Path.Combine(reportDir,"escape.svh")))
            throw new InvalidOperationException("invalid bundle changed the project");
    }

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
            _rtl.SetOption("--reuse-macros",test);
            _rtl.SetOption("--pdk",Path.Combine(test,"local-pdk.json"));
            _rtl.SetOption("--cell",Path.Combine(test,"local-cell.json"));
            _rtl.SetOption("--library",Path.Combine(test,"local-library.json"));
            _rtl.SetOption("--clock-span","69");
            _rtl.SetOption("--clock-line","rail");
            _rtl.SaveProjectFile(snapshot);
            Check(!File.ReadAllText(snapshot).Contains("--reuse-macros"),"local macro path leaked into project");
            await NewProject();
            await OpenPathAsync(snapshot);
            Check(new[]{"--reuse-macros","--pdk","--cell","--library"}.All(key=>_rtl.GetOption(key)==""),
                "unexpected local build input after portable reopen");
            Check(_rtl.GetOption("--clock-span")=="69" && _rtl.GetOption("--clock-line")=="rail",
                "clock trunk settings lost on project reopen");
            _rtl.SetOption("--clock-span","");
            _rtl.SetOption("--clock-line","");
            Check(_rtl.Top=="counter_panel" && _rtl.GetOption("--clock-source")=="ring" &&
                _rtl.SourceNames.SequenceEqual(["bcd_counter.sv","counter_panel.v"]) && _rtl.ActiveIndex==1 &&
                _rtl.Code.Source.Replace("\r\n","\n")==wrapper,"incomplete project snapshot");
            await Navigate("Code");
            await JumpToRtl($"MineChip: {leaf}:2:1 | test");
            Check(_rtl.ActiveIndex==0&&_rtl.Code.Entry.SelectedText.Contains("module bcd_counter"),"source jump missed the leaf module");
            await JumpToRtl($"MineChip: {top}:2:1 | test");
            Check(_rtl.ActiveIndex==1&&_rtl.Code.Entry.SelectedText.Contains("module counter_panel"),"source jump missed the top module");
            _rtl.Code.Entry.Select(0,0);
            var hints=RtlDiagnostics.Analyze("module m; // ) ignored\nlogic [2:0] x; assign x = 4'd8;\nalways_comb if (a) y = x;\nendmodule",CancellationToken.None);
            Check(hints.Any(h=>h.Line==2)&&hints.Any(h=>h.Line==3)&&hints.Count==2,"incorrect width or latch hints");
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
            if(args.Contains("--extended"))
            {
                await ShowSimulationLayout(sim);
                Check(_viewport.Highlighted,"level mask did not reach the renderer");
                await Capture("levels");
                await HighlightPath(design.Report.List("critical_path"),"路径");
                await Capture("path");
                var q=sim.OutputNames.First();
                var contact=design.Pins.List("pins").First(p=>p.Text("name")==q).List("contact").Select(p=>p.GetInt32()).ToArray();
                await SelectSignal(contact[0],contact[1],contact[2]);
                Check(_view=="Code"&&_rtl.Code.Entry.SelectionLength>0,"no source association for a physical port");
                await Navigate("Sim");
                await sim.PreviewTicks();
                Check(_view=="Wave"&&sim.TickTrace!=null&&sim.TickTrace.Samples[^1].Outputs=="0110"&&sim.Cycle==5,"GT preview mutated stable simulator or missed a pulse");
                await Capture("gt");
                await Navigate("Sim");
            }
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
            if(args.Contains("--extended"))
            {
                await Navigate("Layers");var drawing=(LayerPlan)ContentPanel.Content;
                int before=drawing.Done;drawing.Mark(true);
                Check(drawing.Done==before+1,"completion mark not written");
                drawing.Step(1);await Capture("construction");await Capture("construction-small",1000,674);
                await Navigate("Layers");var reopened=(LayerPlan)ContentPanel.Content;
                Check(reopened.Done==before+1&&reopened.Level==drawing.Level,"layer progress not restored");
                reopened.Step(-1);reopened.Mark(false);
            }
            await Navigate("Proof");await Capture("proof");
            await Navigate("Export");await Capture("export");
            foreach(var file in design.Files)await file.CopyCheckedAsync(Path.Combine(reportDir,file.Name),CancellationToken.None);
            await VerifyOutputs(design);ShowLog(false);
            project=new{top=design.Project.Top,state=design.Project.State,path=design.Project.Folder,files=_rtl.SourceNames,blocks=design.Count,
                dimensions=design.Size,period_gt=design.Period,chunks=_inventory.Chunks,materials=_inventory.Items.Count,
                outputs=design.Files.Select(f=>f.Name),clock_test="5 pulses => 0101; reset + 1 pulse => 0000"};
            if(args.Contains("--extended"))
            {
                await OpenPage("Code");
                _rtl.SetOption("--target-version","1.21.4");
                _rtl.SetOption("--objective","compact");
                var options=Visuals(_rtl).OfType<RtlOptions>().Single();
                void RejectClock(string expected)
                {
                    try{options.AppendArguments([]);}
                    catch(ArgumentException e) when(e.Message.Contains(expected)){return;}
                    throw new InvalidOperationException("invalid clock option accepted: "+expected);
                }
                options.Set("--io","rail");
                RejectClock("周边引脚");
                options.Set("--io","pads");
                options.Set("--clock-line","rail");
                RejectClock("时钟距离");
                options.Set("--clock-span","257");
                RejectClock("256");
                options.Set("--clock-span","69");
                options.Set("--clock-source","external");
                options.Set("--clock-line","pads");
                var external=new List<string>();
                options.AppendArguments(external);
                Check(external[external.IndexOf("--clock-span")+1]=="69"&&external[external.IndexOf("--clock-line")+1]=="pads",
                    "external clock trunk arguments lost");
                options.Set("--clock-source","ring");
                options.Set("--clock-line","rail");
                await Capture("clock-options");
                await Capture("clock-options-small",1000,674);
                var line=Visuals(options).OfType<ComboBox>().Single(c=>
                    System.Windows.Automation.AutomationProperties.GetAutomationId(c)=="rtl-clock-line");
                Check(line.IsVisible&&line.ActualWidth>85&&line.SelectedItem?.ToString()=="动力铁轨","clock selector unreachable");
                Width=1440;Height=910;
                await CompileRtl();
                var trunk=_data!.Timing.Get("clock_check");
                Check(trunk.Text("status")=="PASS"&&trunk.Text("line")=="rail"&&trunk.Int("span")==69&&
                    trunk.Int("trunk_gt")==14&&trunk.Get("oscillator").Int("edges")==12,"missing clock timing evidence");
                var group=RunHistory.Group(design.Project.Folder)!;
                var previous=RunHistory.List(_env,group);
                Check(previous.Count>=2&&previous.Any(e=>e.Folder==Selected?.Folder),"build history lost a run");
                Check(_data!.Manifest.Int("data_version")==4189,"target version lost");
                await Navigate("History");await Capture("comparison");
                await Capture("comparison-small",1000,674);
                Check(RunHistory.Retirable(_env,group,[design.Project.Folder,Selected!.Folder]).All(r=>
                      r.Folder!=design.Project.Folder&&r.Folder!=Selected.Folder),"cleanup includes a protected run");
                await TestPortableDraft(reportDir);
                var eventOptions=new RtlOptions();
                eventOptions.Set("--clock-domains","true");
                eventOptions.Set("--clock-source","ring");
                eventOptions.Set("--mapper","bulb");
                eventOptions.Set("-P","WIDTH=4");
                eventOptions.Set("--internal-span","69");
                eventOptions.Set("--reset-span","23");
                eventOptions.Set("--max-peak-per-gt","64");
                eventOptions.Set("--clock-period","send_clk=312 receive_clk=324");
                var eventArgs=new List<string>();
                eventOptions.AppendArguments(eventArgs);
                Check(eventArgs.Count(x=>x=="--clock-period")==2&&eventArgs.Contains("WIDTH=4")
                      &&eventArgs.Contains("bulb")&&eventArgs.Contains("--internal-span")&&eventArgs.Contains("--reset-span")
                      &&eventArgs.Contains("--max-peak-per-gt")&&!eventArgs.Contains("--cts")&&!eventArgs.Contains("--objective"),"lost multi-clock options");
                var clockSnapshot=JsonSerializer.SerializeToElement(new{options=eventOptions.Snapshot()});
                var restored=new RtlOptions();
                restored.Restore(default,clockSnapshot,null);
                var restoredArgs=new List<string>();
                restored.AppendArguments(restoredArgs);
                Check(restoredArgs.SequenceEqual(eventArgs),"multi-clock options changed on reopen");
                restored.Set("--clock-period","send_clk=311");
                bool invalid=false;
                try{restored.AppendArguments([]);}
                catch(ArgumentException e) when(e.Message.Contains("倍数")){invalid=true;}
                Check(invalid,"non-integral oscillator period accepted");
            }
            await OpenPathAsync(design.Files[0].FilePath);
            Check(Selected?.State=="IMPORTED"&&_data!.Count==design.Count,"import did not restore the physical layout");
            await Capture("reopened");
            await NewProject();
            Check(Selected==null && !_rtl.HasFiles && _view=="Home","new design inherited the previous project");
        }
        if(args.Contains("--extended")&&args.Contains("--self-test"))
        {
            await Navigate("Library");await Capture("device-templates");
            Check(Widget<Button>("hex_hold").IsVisible&&Widget<Button>("link-masters").IsVisible,"missing device templates");
            var blocks=new[]{"request","polarity"};
            foreach(string block in blocks)
            {
                var component=Path.Combine(_env.Samples,"links",block+".sv");
                await Run("验证组合硬宏", [component,"--mapper","compound","--effort","fast","--out",_env.NewDirectory(block)],show:false);
            }
            await ReloadList();
            await OpenConnector();FrameGrid.UpdateLayout();
            for(int i=0;i<blocks.Length;i++)
            {
                var select=Widget<ComboBox>("master-"+i);
                int match=Enumerable.Range(0,select.Items.Count).First(j=>select.Items[j].ToString()!.StartsWith(blocks[i]+" "));
                select.SelectedIndex=match;
                var port=Widget<ComboBox>("master-port-"+i);
                port.SelectedItem="req";
                Check(port.SelectedIndex>=0,"could not select request pin");
            }
            Widget<ComboBox>("macro-interconnect").SelectedIndex=1;
            await Capture("connect-masters",1050,730);
            Widget<Button>("master-route").RaiseEvent(new RoutedEventArgs(System.Windows.Controls.Primitives.ButtonBase.ClickEvent));
            var until=DateTime.UtcNow.AddSeconds(60);
            while(DateTime.UtcNow<until && _data?.IsLink!=true)await Task.Delay(100);
            Check(_data?.IsLink==true && _data.Report.Int("blocks")==173,"macro link did not verify");
            await Navigate("Sim");
            var linked=_sim??throw new InvalidOperationException("no macro simulator");
            await linked.InitializeAsync();
            linked.SetInput("src_a",true);await linked.EvaluateAsync();
            Check(linked.Outputs["dst_lamp"]==1,"link receiver did not follow transmitter");
            await Capture("linked");
            await VerifyOutputs(_data!);ShowLog(false);
            await NewProject();
            await OpenPathAsync(Path.Combine(_env.Samples,"hex","hex_hold.json"));
            var analog=_bench??throw new InvalidOperationException("missing signal-strength simulator");
            Check(_data!.IsHex&&analog.Outputs["y"]==0,"latch power-up");
            await analog.Set("a",12);await analog.Set("write",1);await analog.Set("write",0);await analog.Set("a",3);
            Check(analog.Outputs["y"]==12&&analog.HighLevels?.Any(b=>b!=0)==true,"strength not retained");
            Check(analog.SessionTrace.Samples[^1].Outputs=="c","wrong Hex wave level");
            await Capture("strength");await Capture("strength-small",1000,674);
            await Navigate("Wave");await Capture("strength-wave");
            Check(analog.TickTrace?.Samples[^1].Outputs=="c"&&analog.TickTrace.Samples[^1].Inputs=="30","wrong analog GT trace");
            Widget<ComboBox>("trace-picker").SelectedIndex=Widget<ComboBox>("trace-picker").Items.Count-1;
            await Capture("strength-gt");
            await Navigate("Pins");await Capture("strength-pins");
            await Navigate("Proof");await Capture("strength-proof");
            await VerifyOutputs(_data);ShowLog(false);
            await NewProject();
            await LoadRtl([Path.Combine(_env.Samples,"clocked","event_bank.sv")],false);
            Check(_rtl.EventMode,"independent clocks were not recognized");
            await Capture("event-home");
            await Navigate("Code");await Capture("event-source");
            await CompileRtl();
            Check(_data!.IsEvents&&_data.Project.State=="LAYOUT_PROVED","event module did not prove");
            await Navigate("Sim");
            var bank=_bench??throw new InvalidOperationException("missing independent clocks");
            await bank.Set("rst_n",1);await bank.Set("en",1);await bank.Set("d[0]",1);await bank.Pulse("clk_a");
            Check(bank.Outputs["left[0]"]==1&&bank.Outputs["right[0]"]==0,"uncommanded domain capture");
            await bank.Set("d[0]",0);await bank.Set("d[1]",1);await bank.Pulse(null);
            Check(bank.Outputs["left[1]"]==1&&bank.Outputs["right[0]"]==1&&bank.Outputs["right[1]"]==0,"wrong common edge");
            await Capture("domains");await Capture("domains-small",1000,674);
            Check(bank.TickTrace!=null&&bank.TickTrace.Samples.Count(s=>s.Outputs.StartsWith("11"))==8,"detector width not displayed as 8 GT");
            await Navigate("Wave");FrameGrid.UpdateLayout();
            Widget<ComboBox>("trace-picker").SelectedIndex=Widget<ComboBox>("trace-picker").Items.Count-1;
            await Capture("domains-gt");
            await Navigate("Layout");await Capture("domains-levels");
            await bank.Set("rst_n",0);
            Check(bank.Outputs["left[1]"]==0&&bank.Outputs["right[0]"]==1,"asynchronous reset crossed clock domains");
            await VerifyOutputs(_data);ShowLog(false);
            await Navigate("Wave");await Capture("domain-wave");
            var reload=new DesignData(ProjectItem.TryOpen(Selected!.Folder)!);
            _rtl.LoadProject(reload);
            Check(_rtl.EventMode&&_rtl.Code.Source.Contains("posedge clk_a")&&!_rtl.Code.Source.Contains("__mc_event_step"),
                  "reopen substituted the formal observation step for the source RTL");
            await NewProject();
        }
        if(args.Contains("--library")){await Navigate("Library");await Capture("templates");}
        var receipt=new {status="PASS",_env.Packaged,runtime=_env.CanCompile,project,screens};
        JsonFiles.AtomicWrite(Path.Combine(reportDir,"check.json"),JsonSerializer.Serialize(receipt,new JsonSerializerOptions{WriteIndented=true}));
    }
}
