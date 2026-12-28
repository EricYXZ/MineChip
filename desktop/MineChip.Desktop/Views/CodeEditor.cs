using System.Globalization;
using System.IO;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using static MineChip.Desktop.Views.Ui;

namespace MineChip.Desktop.Views;

/// <summary>Native text editing. The overlay paints only visible syntax tokens and line numbers.</summary>
internal sealed class CodeEditor : Grid
{
    // The text surface and the masking rectangles must always have the same color,
    // regardless of the stone/chrome palette selected by the surrounding workbench.
    private static readonly Brush Slate=Solid(0x1B2026),Gutter=Solid(0x13171D),Edge=Solid(0x090C0F),
        Ink=Solid(0xE2EBF0),CursorInk=Solid(0x81E8CD),Selection=Solid(0x327F75),LineBar=Solid(0x2A383D);
    private static SolidColorBrush Solid(int rgb)
    {
        var brush=new SolidColorBrush(Color.FromRgb((byte)(rgb>>16),(byte)(rgb>>8),(byte)rgb));
        brush.Freeze();
        return brush;
    }
    private readonly SyntaxLayer _layer;
    private readonly SourceLines _lines=new();
    private readonly TextBlock _where=Ui.Text("",12,"Sub",true,wrap:false);
    private readonly TextBox _query=Input();
    private readonly Grid _find;
    private readonly TextBlock _mode;
    private readonly Button _next,_previous;
    private readonly Button _issue;
    private CancellationTokenSource? _check;
    private List<RtlDiagnostics.Issue> _issues=[];
    private int _nextIssue;
    private bool _jump;
    private string _lastSearch="";
    internal TextBox Entry { get; }
    internal string Source {get=>Entry.Text; set{Entry.Text=value;Entry.Select(0,0);Entry.IsUndoEnabled=false;Entry.IsUndoEnabled=true; Entry.ScrollToHome();}}
    public event Action? Changed;
    public CodeEditor(bool assembly=false)
    {
        Background=Slate;
        _mode=Ui.Text(assembly?"RV32I · 汇编":"SystemVerilog",12,"Sub",true,wrap:false);
        _mode.ToolTip="Ctrl+F 查找文本，F3 下一个，Shift+F3 上一个。";
        _where.ToolTip="定位行号   Ctrl+G";
        _where.Cursor=Cursors.Hand;
        _where.MouseLeftButtonUp+=(_,_)=>ShowJump();
        Entry=new TextBox{
            AcceptsReturn=true,AcceptsTab=true,FontFamily=Token<FontFamily>("MonoUI"),
            // Keep the native line height. A fixed TextBlock.LineHeight changes
            // the glyph spacing without changing TextBox's line-index metrics.
            FontSize=15,BorderThickness=new Thickness(0),VerticalContentAlignment=VerticalAlignment.Top,
            VerticalScrollBarVisibility=ScrollBarVisibility.Auto,HorizontalScrollBarVisibility=ScrollBarVisibility.Auto,
            Background=Slate,TextWrapping=TextWrapping.NoWrap,Foreground=Ink,
            SelectionBrush=Selection,SelectionOpacity=0.8,CaretBrush=CursorInk,
            Padding=new Thickness(10,10,10,9),Margin=new Thickness(55,0,0,0),UndoLimit=250,
            SpellCheck={IsEnabled=false}
        };
        AutomationProperties.SetName(Entry,assembly?"汇编源文件":"RTL 源文件");
        AutomationProperties.SetAutomationId(Entry,assembly?"assembly-editor":"rtl-editor");
        TextOptions.SetTextFormattingMode(Entry,TextFormattingMode.Display);
        _layer=new SyntaxLayer(Entry,assembly,_lines){IsHitTestVisible=false,ClipToBounds=true};
        var content=new Grid{ClipToBounds=true,Background=Slate};
        content.Children.Add(new Border{Background=Gutter,Width=55,HorizontalAlignment=HorizontalAlignment.Left,
            BorderBrush=Edge,BorderThickness=new Thickness(0,0,1,0)});
        content.Children.Add(Entry);content.Children.Add(_layer);
        var frame=new Border{BorderBrush=Edge,BorderThickness=new Thickness(2),Child=content,SnapsToDevicePixels=true};
        _issue=Button("",JumpToIssue,"FlatButton","依次跳到编辑提示");
        _issue.Foreground=Brush("Warm");_issue.Padding=new Thickness(4,0,4,0);
        _issue.HorizontalContentAlignment=HorizontalAlignment.Left;
        _issue.Visibility=Visibility.Collapsed;
        AutomationProperties.SetAutomationId(_issue,"rtl-diagnostic");
        var language=new Grid();language.Children.Add(_mode);language.Children.Add(_issue);
        var footer=Box(Split(language,_where,gap:8).Gap(6,6,12,12),0,false,"Panel",0);
        _next=Button("下一个",()=>Find(false),"BaseButton","Enter 或 F3");
        _previous=Button("上一个",()=>Find(true),"FlatButton","Shift+Enter 或 Shift+F3");
        _find=Split(_query,Horizontal(_previous,_next,Button("关闭",CloseFind,"FlatButton","Esc")),gap:6)
                .Gap(5,5,10,6);
        _find.Background=Brush("Panel");
        _find.Visibility=Visibility.Collapsed;
        _query.PreviewKeyDown+=(_,e)=>{
            if(e.Key is Key.Enter or Key.F3){Find(Keyboard.Modifiers.HasFlag(ModifierKeys.Shift));e.Handled=true;}
            if(e.Key==Key.Escape){CloseFind();e.Handled=true;}
        };
        Children.Add(Rows(frame,_find,footer));
        Entry.TextChanged+=(_,_)=>
        {
            _lines.Reset(Entry.Text);
            if(!assembly)ScheduleCheck(Entry.Text);
            UpdatePosition();
            Changed?.Invoke();
        };
        Entry.SelectionChanged+=(_,_)=>UpdatePosition();
        Entry.IsKeyboardFocusedChanged+=(_,_)=>_layer.InvalidateVisual();
        Entry.AddHandler(ScrollViewer.ScrollChangedEvent,new ScrollChangedEventHandler((_,_)=>_layer.InvalidateVisual()));
        Entry.SizeChanged+=(_,_)=>UpdatePosition();
        Entry.PreviewKeyDown+=(_,e)=>{
            if(e.Key==Key.F && Keyboard.Modifiers==ModifierKeys.Control){ShowFind();e.Handled=true;}
            else if(e.Key==Key.G && Keyboard.Modifiers==ModifierKeys.Control){ShowJump();e.Handled=true;}
            else if(e.Key==Key.F3)
            {
                if(_jump||_query.Text.Length==0)ShowFind();
                else Find(Keyboard.Modifiers.HasFlag(ModifierKeys.Shift));
                e.Handled=true;
            }
            else if(e.Key==Key.Escape && _find.IsVisible){CloseFind();e.Handled=true;}
            else if(e.Key==Key.Tab && Keyboard.Modifiers==ModifierKeys.None && Entry.SelectionLength==0 && !Entry.IsReadOnly)
            {
                int i=Entry.CaretIndex;int row=_lines.Row(i);
                int padding=4-(i-_lines.Start(row))%4;
                Entry.SelectedText=new string(' ',padding); Entry.CaretIndex=i+padding;e.Handled=true;
            }
        };
        Loaded+=(_,_)=>{UpdatePosition();_layer.InvalidateVisual();};
    }
    private async void ScheduleCheck(string text)
    {
        _check?.Cancel();
        using var cancel=new CancellationTokenSource();
        _check=cancel;
        _issues=[];_layer.Marked.Clear();_nextIssue=0;
        _issue.Visibility=Visibility.Collapsed;_mode.Visibility=Visibility.Visible;
        try
        {
            await Task.Delay(300,cancel.Token);
            var issues=await Task.Run(()=>RtlDiagnostics.Analyze(text,cancel.Token),cancel.Token);
            if(cancel.IsCancellationRequested||Entry.Text!=text)return;
            _issues=issues;
            foreach(var issue in issues)_layer.Marked.Add(issue.Line);
            _layer.InvalidateVisual();
            ShowIssue();
        }
        catch(OperationCanceledException){}
        finally {if(_check==cancel)_check=null;}
    }
    private void ShowIssue()
    {
        _issue.Visibility=Visible(_issues.Count>0);_mode.Visibility=Visible(_issues.Count==0);
        if(_issues.Count==0)return;
        var issue=_issues[_nextIssue];
        _issue.Content=Ui.Text($"第 {issue.Line} 行 · {issue.Message}  ({_nextIssue+1}/{_issues.Count})",12,"Warm",wrap:false);
        _issue.ToolTip=string.Join("\n",_issues.Select(i=>$"第 {i.Line} 行  {i.Message}"));
    }
    private void JumpToIssue()
    {
        if(_issues.Count==0)return;
        SelectLine(_issues[_nextIssue].Line);
        _nextIssue=(_nextIssue+1)%_issues.Count;
        ShowIssue();
    }

    internal void SetLanguage(string filename)
    {
        _mode.Text=Path.GetExtension(filename).Equals(".v",StringComparison.OrdinalIgnoreCase)?"Verilog":"SystemVerilog";
        _find.Visibility=Visibility.Collapsed;
    }
    private void UpdatePosition()
    {
        int index=Entry.CaretIndex;
        int row=_lines.Row(index);
        int col=index-_lines.Start(row);
        string selection=Entry.SelectionLength>0&&ActualWidth>460?$"   选中 {Entry.SelectionLength}":"";
        _where.Text=$"行 {row+1}/{_lines.Count}   列 {col+1}"+selection+(ActualWidth>385?"   UTF-8":"");
        _layer.InvalidateVisual();
    }
    public void SelectLine(int oneBased)
    {
        int row=Math.Clamp(oneBased-1,0,_lines.Count-1);
        SelectRange(_lines.Start(row),_lines.Length(row));
    }

    private void SelectRange(int start,int length)
    {
        Entry.Focus();
        Entry.Select(start,length);
        if(TextSurface(Entry) is not { } surface)return;
        var rect=Entry.GetRectFromCharacterIndex(start);
        if(rect.IsEmpty)return;
        var origin=surface.TranslatePoint(new Point(),Entry);
        if(rect.Top<origin.Y||rect.Bottom>origin.Y+surface.ActualHeight)
            Entry.ScrollToVerticalOffset(Entry.VerticalOffset+rect.Top-origin.Y);
        if(rect.Left<origin.X||rect.Left>origin.X+surface.ActualWidth)
            Entry.ScrollToHorizontalOffset(Entry.HorizontalOffset+rect.Left-origin.X);
    }
    public void ShowFind()
    {
        if(_jump)_query.Text=_lastSearch;
        _jump=false;
        _next.Content="下一个";
        _previous.Visibility=Visibility.Visible;
        _query.ToolTip="查找源文件中的文本";
        _find.Visibility=Visibility.Visible;
        if(Entry.SelectionLength is >0 and <128&&!Entry.SelectedText.Contains('\n'))_query.Text=Entry.SelectedText;
        _query.Focus();_query.SelectAll();
    }
    private void ShowJump()
    {
        if(!_jump)_lastSearch=_query.Text;
        _jump=true;
        _next.Content="定位行";
        _previous.Visibility=Visibility.Collapsed;
        _find.Visibility=Visibility.Visible;
        _query.ToolTip=$"输入行号 1 至 {_lines.Count}";
        _query.Text=(_lines.Row(Entry.CaretIndex)+1).ToString(CultureInfo.InvariantCulture);
        _query.Focus();_query.SelectAll();
    }
    private void CloseFind(){_find.Visibility=Visibility.Collapsed;Entry.Focus();UpdatePosition();}
    private void Find(bool previous)
    {
        if(_jump)
        {
            if(!int.TryParse(_query.Text,out int number)||number<1||number>_lines.Count)
            {
                _where.Text=$"有效行号 1 至 {_lines.Count}";
                _query.Focus();
                _query.SelectAll();
                return;
            }
            CloseFind();
            SelectLine(number);
            return;
        }
        var text=_query.Text;if(text.Length==0)return;
        _lastSearch=text;
        var data=Entry.Text;
        int start=Entry.SelectionStart;
        var cmp=StringComparison.OrdinalIgnoreCase;
        int index=previous
            ?(start==0?-1:data.LastIndexOf(text,start-1,cmp))
            :data.IndexOf(text,start+Entry.SelectionLength,cmp);
        if(index<0)index=previous?data.LastIndexOf(text,cmp):data.IndexOf(text,cmp);
        if(index<0){_where.Text="没有匹配的内容";return;}
        SelectRange(index,text.Length);
        UpdatePosition();
    }

    private static FrameworkElement? TextSurface(TextBox box) =>
        (box.Template?.FindName("PART_ContentHost",box) as ScrollViewer)?.Content as FrameworkElement;

    // TextBox.GetCharacterIndexFromLineIndex derives offsets from font metrics.
    // Scaling changes can make the same character appear on two logical lines.
    // Index the source once per edit and leave only glyph positions to WPF.
    private sealed class SourceLines
    {
        private readonly List<int> _starts=[0];
        private readonly HashSet<int> _inComment=[];
        private string _text="";
        public int Count=>_starts.Count;
        public int Start(int row)=>_starts[row];
        public int Row(int index)
        {
            int i=_starts.BinarySearch(Math.Max(0,index));
            return i<0 ? (~i)-1 : i;
        }
        public void Reset(string text)
        {
            _text=text;
            _starts.Clear();
            _starts.Add(0);
            _inComment.Clear();
            int offset=0;
            while(offset<text.Length)
            {
                int next=text.AsSpan(offset).IndexOfAny('\r','\n');
                if(next<0)break;
                offset+=next+1;
                if(text[offset-1]=='\r'&&offset<text.Length&&text[offset]=='\n')offset++;
                _starts.Add(offset);
            }
            if(!text.Contains("/*",StringComparison.Ordinal))return;
            bool block=false;
            for(int row=0;row<Count;row++)
            {
                if(block)_inComment.Add(row);
                var span=text.AsSpan(Start(row),Length(row));
                for(int p=0;p<span.Length;++p)
                {
                    if(block)
                    {
                        int tail=span[p..].IndexOf("*/");
                        if(tail<0)break;
                        block=false;
                        p+=tail+1;
                    }
                    else if(span[p]=='"')
                    {
                        while(++p<span.Length&&span[p]!='"')if(span[p]=='\\')++p;
                    }
                    else if(span[p]=='/'&&p+1<span.Length)
                    {
                        if(span[p+1]=='/')break;
                        if(span[p+1]=='*'){block=true;++p;}
                    }
                }
            }
        }
        public bool InComment(int row)=>_inComment.Contains(row);
        public int Length(int row)
        {
            int start=_starts[row];
            int end=row+1<Count?_starts[row+1]:_text.Length;
            while(end>start&&_text[end-1] is '\r' or '\n')end--;
            return end-start;
        }
        public string Slice(int offset,int length)=>_text.Substring(offset,length);
    }

    private sealed class SyntaxLayer(TextBox box,bool assembly,SourceLines lines):FrameworkElement
    {
        private static readonly Regex Tokens=new(
            @"(?<comment>//.*|/\*.*?(?:\*/|$))|(?<string>""(?:\\.|[^""\\])*"")|(?<reg>[\x60$][a-zA-Z_]\w*|\b(?:posedge|negedge|always_ff|always_comb|always_latch|always|assign)\b)"+
            @"|(?<keyword>\b(?:module|endmodule|input|output|inout|parameter|localparam|wire|reg|logic|begin|end|if|else|case|casez|casex|endcase|default|for|generate|endgenerate|function|endfunction|return|genvar|int|integer|signed|unsigned|typedef|enum|initial|or|and|not|xor|nor|nand|xnor|buf|automatic|static)\b)"+
            @"|(?<number>(?:\b[\d_]+)?'[sS]?[bBoOdDhH][0-9a-fA-F_XxZz?]+|'[01xXzZ]\b|\b\d[\d_]*\b)",
            RegexOptions.Compiled|RegexOptions.CultureInvariant,TimeSpan.FromMilliseconds(60));
        private static readonly Regex Asm=new(
            @"(?<comment>#.*|//.*|/\*.*?\*/)|(?<keyword>\b(?:addi|add|lw|sw|jal|slli|pad)\b)|(?<reg>\bx[0-3]\b)|(?<number>\b(?:0x[\da-f]+|\d+)\b)",
            RegexOptions.Compiled|RegexOptions.CultureInvariant|RegexOptions.IgnoreCase,TimeSpan.FromMilliseconds(60));
        private static readonly Brush TComment=Solid(0x90A799),TKeyword=Solid(0xB6B3FF),TNumber=Solid(0xFFC778),
            TReg=Solid(0x74E3C6),TLine=Solid(0x84929F),TString=Solid(0xA9D88F);
        internal HashSet<int> Marked {get;}=[];
        private static readonly Brush Warning=Solid(0xFFCF68);
        protected override void OnRender(DrawingContext c)
        {
            if(!box.IsArrangeValid || ActualWidth<=50 || ActualHeight<5)return;
            // Match the scrolling text surface, excluding padding and both scrollbars.
            // Partially visible rows must clip the same way as the native text.
            if(TextSurface(box) is not { } view)return;
            var viewport=new Rect(view.TranslatePoint(new Point(),this),view.RenderSize);
            if(viewport.Width<=0||viewport.Height<=0)return;
            var pointAtTop=view.TranslatePoint(new Point(),box);
            int hit=box.GetCharacterIndexFromPoint(pointAtTop,true);
            // Include the preceding row when a boundary hit snaps to the next line.
            int first=Math.Max(0,lines.Row(hit)-1);
            var codeClip=new RectangleGeometry(viewport);
            int active=lines.Row(box.CaretIndex);
            double scale=VisualTreeHelper.GetDpi(this).PixelsPerDip;
            var typeface=new Typeface(box.FontFamily,FontStyles.Normal,FontWeights.Normal,FontStretches.Normal);
            FormattedText Run(string text,Brush ink,double size)=>
                new(text,CultureInfo.CurrentUICulture,FlowDirection.LeftToRight,typeface,size,ink,null,TextFormattingMode.Display,scale);
            var baseline=Run("0",TLine,box.FontSize).Baseline;
            c.PushClip(new RectangleGeometry(new Rect(0,viewport.Top,ActualWidth,viewport.Height)));
            for(int line=first;line<lines.Count;++line)
            {
                int offset=lines.Start(line);
                var r=box.GetRectFromCharacterIndex(offset);
                if(r.IsEmpty)break;
                var origin=box.TranslatePoint(r.TopLeft,this);
                if(origin.Y>=viewport.Bottom-0.001)break;
                if(origin.Y+r.Height<=viewport.Top+0.001)continue;
                if(line==active)
                {
                    c.DrawRectangle(LineBar,null,new Rect(0,origin.Y,54,r.Height));
                    c.DrawRectangle(TReg,null,new Rect(0,origin.Y,3,r.Height));
                }
                if(Marked.Contains(line+1))c.DrawRectangle(Warning,null,new Rect(6,origin.Y+r.Height/2-3,6,6));
                var number=Run((line+1).ToString(),line==active?TReg:TLine,12);
                c.DrawText(number,new Point(46-number.Width,origin.Y+baseline-number.Baseline));
                int len=lines.Length(line);
                if(len==0||len>2000)continue;
                string text=lines.Slice(offset,len);
                c.PushClip(codeClip);
                try
                {
                    void Paint(int index,string token,Brush ink)
                    {
                        int start=offset+index,end=start+token.Length;
                        if((box.IsKeyboardFocused&&box.CaretIndex>=start&&box.CaretIndex<=end)||
                           (box.SelectionLength>0&&start<box.SelectionStart+box.SelectionLength&&end>box.SelectionStart))return;
                        var pos=box.GetRectFromCharacterIndex(start);
                        if(pos.IsEmpty)return;
                        var point=box.TranslatePoint(pos.TopLeft,this);
                        if(point.X>=viewport.Right)return;
                        var shape=Run(token,ink,box.FontSize);
                        if(point.X<viewport.Right && point.X+shape.Width>viewport.Left)
                        {
                            c.DrawRectangle(Slate,null,new Rect(point,new Size(shape.Width,shape.Height)));
                            c.DrawText(shape,point);
                        }
                    }
                    int from=0;
                    if(lines.InComment(line))
                    {
                        int tail=text.IndexOf("*/",StringComparison.Ordinal);
                        from=tail<0?text.Length:tail+2;
                        Paint(0,text[..from],TComment);
                    }
                    foreach(Match m in (assembly?Asm:Tokens).Matches(text,from))
                    {
                        var ink=m.Groups["comment"].Success?TComment:m.Groups["keyword"].Success?TKeyword:
                            m.Groups["reg"].Success?TReg:m.Groups["string"].Success?TString:TNumber;
                        Paint(m.Index,m.Value,ink);
                    }
                }
                catch(RegexMatchTimeoutException) { /* Plain text remains visible for pathological lines. */ }
                finally { c.Pop(); }
            }
            c.Pop();
        }
    }
}
