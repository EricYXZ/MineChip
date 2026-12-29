using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Input;

namespace MineChip.Desktop.Views;

internal static class Ui
{
    public static T Token<T>(string name) => (T)Application.Current.FindResource(name);
    public static Brush Brush(string key) => Token<Brush>(key+"Ink");
    public static Style Style(string key) => Token<Style>(key);
    public static Visibility Visible(bool enabled)=>enabled?Visibility.Visible:Visibility.Collapsed;
    public static readonly FontFamily IconFont = new("Segoe Fluent Icons, Segoe MDL2 Assets");

    public static TextBlock Text(string text, double size=13, string ink="Main", bool mono=false,
        bool strong=false, bool wrap=true)
    {
        var block=new TextBlock { Text=text,Foreground=Brush(ink),FontSize=size,
            VerticalAlignment=VerticalAlignment.Center,
            FontWeight=strong?FontWeights.SemiBold:FontWeights.Normal,
            FontFamily=Token<FontFamily>(mono?"MonoUI":"UI"),
            TextWrapping=wrap?TextWrapping.Wrap:TextWrapping.NoWrap,TextTrimming=wrap?TextTrimming.None:TextTrimming.CharacterEllipsis };
        if(!mono&&strong&&size>=15)
        {
            block.FontFamily=Token<FontFamily>("PixelUI");
            block.FontSize=size>=19?22:17;
            block.FontWeight=FontWeights.Normal;
        }
        return block;
    }

    public static TextBlock Icon(string glyph,string ink="Sub",double size=15) =>
        new(){Text=glyph,FontFamily=IconFont,FontSize=size,Foreground=Brush(ink),VerticalAlignment=VerticalAlignment.Center};

    public static Button Button(string text, Action action, string kind="BaseButton", string? tip=null)
    {
        var button=new Button {Content=text,Style=Style(kind),ToolTip=tip};
        button.Click+=(_,_)=>action();
        return button;
    }
    public static Button IconButton(string glyph,string text,Action action,string kind="BaseButton",string? tip=null)
    {
        var b=Button(text,action,kind,tip);
        var icon=new TextBlock { Text=glyph, FontFamily=IconFont, VerticalAlignment=VerticalAlignment.Center,FontSize=15,
            Margin=new Thickness(0,0,9,0)};
        b.Content=Horizontal(icon,new TextBlock {Text=text,VerticalAlignment=VerticalAlignment.Center});
        return b;
    }
    public static Button AsyncButton(string text,Func<Task> action,string kind="BaseButton",string? tip=null)
    {
        var button=new Button { Content=text, Style=Style(kind),ToolTip=tip };
        button.Click+=async(_,_)=>{
            if(!button.IsEnabled)return;
            button.IsEnabled=false;
            try { await action(); }
            catch (OperationCanceledException){}
            catch(Exception e){Notify(button,e.Message);}
            finally {button.IsEnabled=true;}
        };
        return button;
    }
    public static void Notify(DependencyObject from,string text)
    {
        if(Window.GetWindow(from) is MainWindow owner) owner.Problem(text);
    }
    public static StackPanel Horizontal(params UIElement[] children)
    {
        var panel=new StackPanel{Orientation=Orientation.Horizontal,VerticalAlignment=VerticalAlignment.Center};
        foreach(var item in children)panel.Children.Add(item);
        return panel;
    }
    public static Grid Split(UIElement first, UIElement last,double rightWidth=0, double gap=0)
    {
        var grid=new Grid();
        grid.ColumnDefinitions.Add(new ColumnDefinition());
        grid.ColumnDefinitions.Add(new ColumnDefinition{Width=new GridLength(gap)});
        grid.ColumnDefinitions.Add(new ColumnDefinition{Width=rightWidth>0 ? new GridLength(rightWidth):GridLength.Auto});
        grid.Children.Add(first);
        Grid.SetColumn(last,2);grid.Children.Add(last);
        return grid;
    }
    public static Grid Rows(UIElement main, UIElement? header=null, UIElement? footer=null)
    {
        var view=new Grid();
        view.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});
        view.RowDefinitions.Add(new RowDefinition());
        view.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});
        if(header!=null){Grid.SetRow(header,0);view.Children.Add(header);}
        Grid.SetRow(main,1);view.Children.Add(main);
        if(footer!=null){Grid.SetRow(footer,2);view.Children.Add(footer);}
        return view;
    }
    public static Border Box(UIElement content,double padding=15,bool outlined=true,string surface="Panel",double radius=8) =>
        new() {Child=content,Padding=new Thickness(padding),BorderThickness=new Thickness(outlined?2:0),
            BorderBrush=Brush("Edge"),Background=surface=="Panel"?PixelSurfaces.Slot:Brush(surface),CornerRadius=new CornerRadius(0)};
    public static Border Rule(double vspace=12) => new(){Height=1,Background=Brush("Rule"),Margin=new Thickness(0,vspace,0,vspace)};
    public static Border Badge(string label,string ink="Accent")
    {
        var text=Text(label,11.5,ink,strong:true,wrap:false);
        var bg=Brush(ink).Clone();bg.Opacity=.11;
        return new Border{VerticalAlignment=VerticalAlignment.Center,Background=bg,Child=text,
            CornerRadius=new CornerRadius(0),Padding=new Thickness(8,4,8,4)};
    }
    public static T Gap<T>(this T view,double top=0, double bottom=0,double left=0,double right=0) where T:FrameworkElement
    {view.Margin=new Thickness(left,top,right,bottom);return view;}
    public static ScrollViewer Scroll(UIElement element,double padding=0) =>
        new(){Content=element,Padding=new Thickness(padding),VerticalScrollBarVisibility=ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility=ScrollBarVisibility.Disabled,CanContentScroll=false,Focusable=false};
    public static Grid Pair(string label,string value, string ink="Main",bool mono=true)
    {
        var a=Text(label,12.5,"Sub");
        var b=Text(value,13,ink,mono:mono,wrap:false);
        b.ToolTip=value;b.HorizontalAlignment=HorizontalAlignment.Right;
        return Split(a,b,gap:5).Gap(5,5);
    }
    public static ComboBox Pick(string[] choices,int index=0)
    {
        return new ComboBox{Style=Style("Picker"),ItemsSource=choices,SelectedIndex=index};
    }
    public static TextBox Input(string content="",string? placeholder=null)
    {
        return new TextBox{Style=Style("InputField"),Text=content,ToolTip=placeholder,FontFamily=Token<FontFamily>("MonoUI")};
    }
    public static StackPanel Column(params UIElement[] children)
    {
        var col=new StackPanel();
        foreach(var item in children)col.Children.Add(item);
        return col;
    }

    public static Grid Bar(string title,string subtitle,params UIElement[] buttons)
    {
        var label=Column(Text(title,20,strong:true,wrap:false),Text(subtitle,12,"Sub",wrap:false).Gap(5));
        var row=Horizontal(buttons);
        return Split(label,row,gap:10).Gap(19,17,21,21);
    }

    public static Border Empty(string title, string note, params Button[] buttons)
    {
        var stack=Column(Icon("\uE7C3","Accent",26),Text(title,19,strong:true).Gap(12,6),
            Text(note,13,"Sub").Gap(0,15),Horizontal(buttons));
        var box=Box(stack,26);
        box.MaxWidth=510;box.VerticalAlignment=VerticalAlignment.Center;box.Margin=new Thickness(18);
        return box;
    }
}
