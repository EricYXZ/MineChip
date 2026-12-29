using System.IO;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using MineChip.Desktop.Services;
using MineChip.Desktop.Views;
using static MineChip.Desktop.Views.Ui;
using Entry=MineChip.Desktop.Services.RunHistory.Entry;

namespace MineChip.Desktop;

public partial class MainWindow
{
    private sealed record RunSummary(Entry Entry,DesignData? Design,BlockInventory? Inventory)
    {
        internal static RunSummary Read(Entry run,CancellationToken token)
        {
            token.ThrowIfCancellationRequested();
            var data=ProjectItem.TryOpen(run.Folder);
            return data==null?new(run,null,null):
                new(run,new DesignData(data),BlockInventory.Read(data.Layout,token));
        }
    }

    private async Task HistoryPage(CancellationToken token)
    {
        var ctx=_env;
        var runs=await Task.Run(()=>RunHistory.List(ctx),token);
        token.ThrowIfCancellationRequested();
        if(runs.Count==0)
        {
            ContentPanel.Content=Empty("尚无构建历史","从 RTL 工作台编译后，可在这里比较同一工程的两次构建。",AsyncButton("返回工作台",()=>OpenPage("Home")));
            return;
        }
        var groups=runs.GroupBy(x=>x.Key).ToList();
        string? preferred=Selected==null?_rtl.ProjectKey:RunHistory.Group(Selected.Folder);
        var project=Pick(groups.Select(g=>$"{g.Key}   ·   {g.Count()} 次构建").ToArray(),
                         Math.Max(0,groups.FindIndex(g=>g.Key==preferred)));
        AutomationProperties.SetAutomationId(project,"history-project");
        var first=Pick([]);var second=Pick([]);
        AutomationProperties.SetAutomationId(first,"history-left");
        AutomationProperties.SetAutomationId(second,"history-right");
        var comparison=new ContentControl{HorizontalContentAlignment=HorizontalAlignment.Stretch};
        var clean=AsyncButton("清理旧构建",async()=>{
            if(_active!=null)throw new InvalidOperationException("任务运行期间不能清理历史。");
            var key=groups[project.SelectedIndex].Key;
            var keep=new[]{Selected?.Folder,_sourceOwner,_rtl.SourceProject,
                (first.SelectedItem as Entry)?.Folder,(second.SelectedItem as Entry)?.Folder};
            var old=await Task.Run(()=>RunHistory.Retirable(ctx,key,keep),token);
            if(old.Count==0){Status("没有可清理的旧构建。正在对比、已验收和最近成功的构建会保留。");return;}
            if(_env.Testing||MessageBox.Show(this,$"将 {key} 的 {old.Count} 次旧构建（含本次源码副本和导出文件）移入回收站？\n\n保留当前、正在对比、最近成功的构建和实机世界。","清理旧构建",
                    MessageBoxButton.YesNo,MessageBoxImage.Warning,MessageBoxResult.No)!=MessageBoxResult.Yes)return;
            await Task.Run(()=>RunHistory.Recycle(ctx,key,keep,old),token);
            await ReloadList();
            Status($"已将 {old.Count} 次旧构建移入回收站。");
        });
        async Task Inspect(ComboBox picker)
        {
            if(picker.SelectedItem is not Entry e)return;
            if(e.Status=="FAILED"&&ProjectItem.TryOpen(e.Folder)?.State=="COUNTEREXAMPLE")
            {
                if(!DiscardRtl())return;
                _editingNew=false;
                await ReloadList(e.Folder);await Navigate("Proof");return;
            }
            if(e.Status is "FAILED" or "CANCELLED" or "RUNNING"){RevealPath(e.Folder);return;}
            if(e.Folder!=Selected?.Folder&&!DiscardRtl())return;
            _editingNew=false;
            await ReloadList(e.Folder,true);
        }
        FrameworkElement Side(string title,ComboBox picker)=>Column(Text(title,12,"Sub").Gap(0,5),
            Split(picker,AsyncButton("打开",()=>Inspect(picker)),gap:6));
        var choices=new System.Windows.Controls.Primitives.UniformGrid{Columns=2};
        choices.Children.Add(Side("基准构建",first).Gap(right:8));
        choices.Children.Add(Side("对照构建",second).Gap(left:8));
        var header=Column(Bar("构建历史","同一工程的输入、物理开销和签核结果",clean),
            Split(project,Text("按生成时间倒序排列",12,"Sub"),gap:10).Gap(0,14,21,21),
            choices.Gap(0,17,21,21),Rule(0));
        ContentPanel.Content=Rows(Scroll(comparison.Gap(12,22,21,21)),header);
        int version=0;
        bool updating=false;
        async Task Compare()
        {
            if(updating||first.SelectedItem is not Entry a||second.SelectedItem is not Entry b)return;
            int generation=++version;
            comparison.Content=Text("正在从两份版图统计材料和区块…",13,"Sub");
            var pair=await Task.Run(()=>{
                var left=RunSummary.Read(a,token);
                return(left,right:a.Folder==b.Folder?left:RunSummary.Read(b,token));
            },token);
            if(token.IsCancellationRequested||version!=generation)return;
            comparison.Content=CompareRuns(pair.left,pair.right);
        }
        async Task SelectGroup()
        {
            if(project.SelectedIndex<0)return;
            var entries=groups[project.SelectedIndex].ToList();
            updating=true;
            first.ItemsSource=second.ItemsSource=entries;
            int index=entries.FindIndex(e=>e.Folder==Selected?.Folder);
            second.SelectedIndex=Math.Max(0,index);
            first.SelectedIndex=entries.Count>1?(index<=0?1:0):0;
            updating=false;
            await Compare();
        }
        first.SelectionChanged+=async(_,_)=>await Safe(Compare);
        second.SelectionChanged+=async(_,_)=>await Safe(Compare);
        project.SelectionChanged+=async(_,_)=>await Safe(SelectGroup);
        await SelectGroup();
    }

    private static double? ClockMetric(DesignData? design,string key)
    {
        if(design==null)return null;
        var wall=design.Report.Get("wallclock");
        if(key.StartsWith("measured_")&&(design.Project.State!="CLOSED"||
           design.Report.Get("game").Text("status")!="PASS"||
           wall.Get("measurement").Text("sha256").Length!=64))return null;
        double value=wall.Number(key,-1);
        if(value>=0)return value;
        long period=design.Report.Get("cts").Get("source").Int("period_gt",
                    design.Report.Get("autonomous").Int("period_gt",design.Period));
        if(period<=0)return null;
        return key switch {"nominal_hz"=>20d/period,"period_gt"=>period,_=>null};
    }

    private static string ClockBasis(DesignData? design)
    {
        if(design==null||ClockMetric(design,"period_gt")==null)return "—";
        return design.Report.Get("cts").Get("source").Int("period_gt")>0||
               design.Report.Get("autonomous").Int("period_gt")>0||design.Period>0?"板钟周期":"测试采样";
    }

    private static FrameworkElement CompareRuns(RunSummary a,RunSummary b)
    {
        var table=new StackPanel();
        void Row(string title,string left,string right,string delta="",string ink="Sub")
        {
            var row=new Grid();
            foreach(var weight in new[]{1.15,1d,1d,.65})
                row.ColumnDefinitions.Add(new ColumnDefinition{Width=new GridLength(weight,GridUnitType.Star)});
            int i=0;
            foreach(var value in new[]{title,left,right,delta})
            {
                var cell=Text(value,13,i==3?ink:i==0?"Sub":"Main",mono:i!=0,wrap:true).Gap(5,5,7,7);
                Grid.SetColumn(cell,i++);row.Children.Add(cell);
            }
            table.Children.Add(row);
        }
        void Number(string title,long? x,long? y)
        {
            long? d=y-x;
            Row(title,x?.ToString("N0")??"—",y?.ToString("N0")??"—",d?.ToString("+#,0;-#,0;0")??"—",
                d<0?"Accent":d>0?"Warm":"Sub");
        }
        static long? Metric(RunSummary s,string name)=>s.Design?.Report.Int(name,-1) is >=0 and long value?value:null;
        static string Option(RunSummary r,string key)=>r.Design?.Recipe.Get("physical").Text(key,"—")??"—";
        Row("构建",a.Entry.Id[^10..],b.Entry.Id[^10..],"变化");
        foreach(var run in new[]{a.Entry,b.Entry}.Distinct().Where(e=>e.Reason!=""))
            table.Children.Add(Text(run.Reason,12,"Error").Gap(6,7,7,7));
        static string InputHash(RunSummary run)
        {
            var sha=run.Design?.Report.Get("formal").Text("rtl_sha256")??"";
            return sha.Length==64?sha[..12]:"—";
        }
        Row("顶层",a.Entry.Top,b.Entry.Top);
        Row("RTL 摘要",InputHash(a),InputHash(b));
        Row("导出版本",a.Design?.Manifest.Get("target").Text("java","—")??"—",b.Design?.Manifest.Get("target").Text("java","—")??"—");
        Row("状态",a.Entry.Status,b.Entry.Status);
        Row("目标与力度",Option(a,"objective")+" / "+Option(a,"effort"),Option(b,"objective")+" / "+Option(b,"effort"));
        Row("等价证明",a.Design?.Report.Get("formal").Text("status","—")??"—",b.Design?.Report.Get("formal").Text("status","—")??"—");
        Row("物理约束",a.Design?.Report.Get("constraints").Text("status","—")??"—",b.Design?.Report.Get("constraints").Text("status","—")??"—");
        table.Children.Add(Rule(8));
        Number("方块数",a.Inventory?.Blocks,b.Inventory?.Blocks);
        Row("尺寸 X × Y × Z",a.Design?.Size??"—",b.Design?.Size??"—");
        Number("占地 XZ",Metric(a,"area"),Metric(b,"area"));
        Number("体积 XYZ",Metric(a,"volume"),Metric(b,"volume"));
        Number("占用区块",a.Inventory?.Chunks,b.Inventory?.Chunks);
        Number("最长延迟 RT",Metric(a,"delay_rt"),Metric(b,"delay_rt"));
        Number("板钟周期 GT",a.Design?.Period>0?a.Design.Period:null,b.Design?.Period>0?b.Design.Period:null);
        if(ClockMetric(a.Design,"nominal_hz")!=null||ClockMetric(b.Design,"nominal_hz")!=null)
        {
            table.Children.Add(Rule(8));
            table.Children.Add(Text("墙钟频率与负载",14,strong:true).Gap(3,7,7,7));
            static string Attribute(RunSummary run,string key)=>run.Design?.Report.Get("wallclock").Text(key,"—")??"—";
            static string Source(RunSummary run)=>Attribute(run,"source") switch
            {
                "gt_preview"=>"离线 GT 预检","java_activity"=>"Java 活动计数",_=>"—"
            };
            bool sameModel=Attribute(a,"model")==Attribute(b,"model");
            bool sameBasis=ClockBasis(a.Design)==ClockBasis(b.Design);
            void Rate(string title,string key,int direction=1,bool calibrated=false)
            {
                double? x=ClockMetric(a.Design,key),y=ClockMetric(b.Design,key);
                double? delta=sameBasis&&(!calibrated||sameModel)?y-x:null;
                Row(title,x?.ToString("0.######")??"—",y?.ToString("0.######")??"—",
                    delta?.ToString("+0.######;-0.######;0")??"—",
                    delta*direction>0?"Accent":delta*direction<0?"Warm":"Sub");
            }
            Row("计量窗口",ClockBasis(a.Design),ClockBasis(b.Design));
            Row("计数来源",Source(a),Source(b));
            Row("参考模型",Attribute(a,"model"),Attribute(b,"model"));
            Rate("计量周期 GT","period_gt",-1);
            Rate("标称频率 Hz","nominal_hz");
            Rate("每拍相对代价","relative_cost",-1,true);
            Rate("单刻峰值","peak_per_gt",-1);
            Rate("参考估算 Hz","estimated_hz",1,true);
            Rate("本机实测 Hz","measured_hz");
            Rate("本机实测 GT/s","measured_tps");
            table.Children.Add(Text("标称值按每秒 20 GT 换算。相对代价按每拍加权更新计算。测试采样只表示样本吞吐量。本机实测需有满载记录。",12,"Sub").Gap(7,6,7,7));
        }
        if(a.Inventory==null||b.Inventory==null)return table;
        var l=a.Inventory.Items.ToDictionary(x=>x.Id,x=>x.Count);
        var r=b.Inventory.Items.ToDictionary(x=>x.Id,x=>x.Count);
        var changed=l.Keys.Union(r.Keys).Where(id=>l.GetValueOrDefault(id)!=r.GetValueOrDefault(id))
            .OrderByDescending(id=>Math.Abs(l.GetValueOrDefault(id)-r.GetValueOrDefault(id))).ToList();
        table.Children.Add(Rule(8));
        table.Children.Add(Text(changed.Count==0?"材料用量一致":$"材料变化  ·  {changed.Count} 种",14,strong:true).Gap(3,7,7,7));
        foreach(var id in changed)
            Number(BlockInventory.Label(id).Label,l.GetValueOrDefault(id),r.GetValueOrDefault(id));
        return table;
    }
}
