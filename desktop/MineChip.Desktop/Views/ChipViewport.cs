using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Threading;
using PathShape = System.Windows.Shapes.Path;

namespace MineChip.Desktop.Views;

/// <summary>Native desktop viewer for the project's physical layout.json.</summary>
public sealed class ChipViewport : UserControl, IDisposable
{
    private const double DefaultYaw = 2.65, DefaultPitch = .51;
    private static readonly Brush Surface = Ink(0x171C23), Panel = Ink(0x292C30),
        Edge = Ink(0x101113), TextColor = Ink(0xFAFAF5), Muted = Ink(0xCDD2D6),
        Accent = Ink(0xFFE19B), Selected = Ink(0x78382F), Stone = Ink(0x606369),
        Overlay = Ink(0x1F2328, 243);
    private static readonly FontFamily Chinese = new("Microsoft YaHei UI, Segoe UI");
    private static readonly FontFamily Mono = new("Cascadia Mono, Consolas, Microsoft YaHei UI");
    private readonly Image _image = new() { Stretch = Stretch.Fill, IsHitTestVisible = false };
    private readonly Border _surface = new() { Background = Surface, Cursor = Cursors.Cross, Focusable = true };
    private readonly Compass _compass = new();
    private readonly ChipRaster.PreviewPlanes _planes = new();
    private readonly Marker _mark = new() { IsHitTestVisible = false };
    private readonly TextBox _query = new()
    {
        FontFamily = Mono,
        FontSize = 13,
        Foreground = TextColor,
        Padding = new Thickness(7, 4, 7, 4),
        MinHeight = 29,
        CaretBrush = Accent,
        Background = Surface,
        BorderBrush = Edge,
        HorizontalAlignment = HorizontalAlignment.Stretch,
        VerticalContentAlignment = VerticalAlignment.Center,
        MaxLength = 4096
    };
    private readonly TextBlock _lookupHint = Label("", 11.5);
    private readonly Border _finder, _inspect;
    private readonly TextBlock _state = Label("", 12), _position = Label("", 12);
    private readonly StackPanel _results = new();
    private readonly ScrollViewer _scroll = new() { VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
        HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled, Focusable = false };
    private readonly Button[] _categories = new Button[4];
    private int _category;
    private long _lastPreview;
    private readonly TextBlock _message = Label("打开已编译的工程即可查看实体版图。", 14);
    private readonly TextBlock _count = Label("", 12);
    private readonly TextBlock _details = Label("", 12);
    private readonly TextBlock _height = Label("", 12.5);
    private readonly TextBlock _dimensions = Label("", 12);
    private readonly Button[] _presets = new Button[4], _colors = new Button[2], _modes = new Button[3];
    private readonly Button[] _groups = new Button[ChipScene.GroupNames.Length];
    private readonly Button _isolate, _clear, _zoom, _glass, _focusLayer, _focusChunk;
    private readonly Grid _renderArea, _layout;
    private readonly Border _legend;
    private readonly Slider _level;
    private readonly DispatcherTimer _settle;
    private readonly ControlTemplate _buttonTemplate, _sliderTemplate;
    private ChipScene? _scene;
    private ChipFrame? _frame;
    private readonly Button _highlightToggle;
    private byte[]? _mask;
    private string _highlightName="";
    internal event Action<int,int,int>? SourceRequested;
    internal bool Highlighted=>_view.Highlight!=null;
    internal void ShowHighlights(byte[]? values,string label,bool path=false)
    {
        if(_scene==null)return;
        if(values!=null&&values.Length!=(_scene.Blocks.Count+7)/8)
            throw new InvalidOperationException("调试数据与版图方块数不符。");
        _mask=values;_highlightName=label;
        _highlightToggle.Content=label;
        _highlightToggle.Visibility=values==null?Visibility.Collapsed:Visibility.Visible;
        _view=_view with {Highlight=values,PathMode=path};
        Sync();Request();
    }
    internal void ShowPath(HashSet<(int X,int Y,int Z)> path,string label)
    {
        if(_scene==null)return;
        var mask=new byte[(_scene.Blocks.Count+7)/8];
        for(int i=0;i<_scene.Blocks.Count;i++)
        {
            var b=_scene.Blocks[i];
            if(path.Contains((b.X,b.Y,b.Z)))mask[i>>3]|=(byte)(1<<(i&7));
        }
        if(!mask.Any(x=>x!=0))throw new InvalidOperationException("没有与当前版图对应的调试接点。");
        _view=Initial(_scene.MaxY);
        ShowHighlights(mask,label,true);
    }
    private ChipView _view = Initial(0);
    private CancellationTokenSource? _load;
    private Task _painting = Task.CompletedTask;
    private Exception? _paintError;
    private int _hover = -1;
    private Point _anchor;
    private ChipView _before;
    private MouseButton? _held;
    private bool _dragged, _panning, _pending, _preview, _syncing, _disposed, _doubleClick;

    private static ChipView Initial(int level) =>
        new(DefaultYaw, DefaultPitch, 1, 0, 0, level, ChipSlice.Full, ChipScene.Group.All, true, -1, false);

    private static Brush Ink(uint rgb, byte alpha = 255)
    {
        var ink = new SolidColorBrush(Color.FromArgb(alpha, (byte)(rgb >> 16), (byte)(rgb >> 8), (byte)rgb));
        ink.Freeze();
        return ink;
    }

    // Only local, constant templates are parsed. Project data is always plain
    // text, including signal names and properties displayed in the status line.
    private const string ButtonChrome = """
        <ControlTemplate xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
                         xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" TargetType="Button">
          <Border x:Name="Box" Background="{TemplateBinding Background}"
                  BorderThickness="1" BorderBrush="#090A0B" SnapsToDevicePixels="True">
            <Border x:Name="Light" BorderThickness="2,2,0,0" BorderBrush="#66FFFFFF">
              <Border x:Name="Shade" BorderThickness="0,0,2,2" BorderBrush="#74000000"
                      Padding="{TemplateBinding Padding}">
                <ContentPresenter VerticalAlignment="Center"
                                  HorizontalAlignment="{TemplateBinding HorizontalContentAlignment}"/>
              </Border>
            </Border>
          </Border>
          <ControlTemplate.Triggers>
            <Trigger Property="IsMouseOver" Value="True">
              <Setter TargetName="Box" Property="BorderBrush" Value="#FFF5D5"/>
              <Setter TargetName="Light" Property="BorderBrush" Value="#9AFFFFFF"/>
            </Trigger>
            <Trigger Property="IsPressed" Value="True">
              <Setter TargetName="Light" Property="BorderBrush" Value="#84000000"/>
              <Setter TargetName="Shade" Property="BorderBrush" Value="#5CFFFFFF"/>
            </Trigger>
            <Trigger Property="IsKeyboardFocused" Value="True">
              <Setter TargetName="Box" Property="BorderBrush" Value="#FFE19B"/>
            </Trigger>
            <Trigger Property="IsEnabled" Value="False">
              <Setter TargetName="Box" Property="Opacity" Value="0.42"/>
            </Trigger>
          </ControlTemplate.Triggers>
        </ControlTemplate>
        """;
    private const string SliderChrome = """
        <ControlTemplate xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
                         xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml" TargetType="Slider">
          <ControlTemplate.Resources>
            <Style x:Key="Rail" TargetType="RepeatButton">
              <Setter Property="Focusable" Value="False"/>
              <Setter Property="Template"><Setter.Value>
                <ControlTemplate TargetType="RepeatButton">
                  <Grid Background="Transparent">
                    <Border Height="7" Background="{TemplateBinding Background}" BorderBrush="#111214"
                            BorderThickness="0,2,0,1" VerticalAlignment="Center"/>
                  </Grid>
                </ControlTemplate>
              </Setter.Value></Setter>
            </Style>
          </ControlTemplate.Resources>
          <Grid Background="Transparent">
            <Track x:Name="PART_Track" VerticalAlignment="Center" Height="22">
              <Track.DecreaseRepeatButton>
                <RepeatButton Style="{StaticResource Rail}" Background="#D94D3B" Command="Slider.DecreaseLarge"/>
              </Track.DecreaseRepeatButton>
              <Track.IncreaseRepeatButton>
                <RepeatButton Style="{StaticResource Rail}" Background="#575E67" Command="Slider.IncreaseLarge"/>
              </Track.IncreaseRepeatButton>
              <Track.Thumb>
                <Thumb Width="16" Height="20">
                  <Thumb.Template>
                    <ControlTemplate TargetType="Thumb">
                      <Border x:Name="Knob" Background="#A5A5A5" BorderBrush="#101010"
                              BorderThickness="1" Height="19">
                        <Border BorderBrush="#E4E4E4" BorderThickness="2,2,0,0">
                          <Border BorderBrush="#575757" BorderThickness="0,0,2,2"/>
                        </Border>
                      </Border>
                      <ControlTemplate.Triggers>
                        <Trigger Property="IsMouseOver" Value="True">
                          <Setter TargetName="Knob" Property="Background" Value="#FCE9AD"/>
                        </Trigger>
                      </ControlTemplate.Triggers>
                    </ControlTemplate>
                  </Thumb.Template>
                </Thumb>
              </Track.Thumb>
            </Track>
          </Grid>
        </ControlTemplate>
        """;

    public ChipViewport()
    {
        _buttonTemplate = (ControlTemplate)XamlReader.Parse(ButtonChrome);
        _sliderTemplate = (ControlTemplate)XamlReader.Parse(SliderChrome);
        _settle = new DispatcherTimer(DispatcherPriority.Background, Dispatcher) { Interval = TimeSpan.FromMilliseconds(135) };
        _settle.Tick += FinishMovement;
        Background = Panel;
        FontFamily = Chinese;
        Foreground = TextColor;
        HorizontalContentAlignment = HorizontalAlignment.Stretch;
        VerticalContentAlignment = VerticalAlignment.Stretch;
        ClipToBounds = true;
        SnapsToDevicePixels = true;
        UseLayoutRounding = true;
        TextOptions.SetTextFormattingMode(this, TextFormattingMode.Display);
        _layout = new Grid { Background = Panel, ClipToBounds = true };
        _layout.RowDefinitions.Add(new() { Height = new GridLength(43) });
        _layout.RowDefinitions.Add(new() { Height = new GridLength(1, GridUnitType.Star) });
        _layout.RowDefinitions.Add(new() { Height = new GridLength(40) });
        _layout.RowDefinitions.Add(new() { Height = new GridLength(31) });
        Content = _layout;
        var toolbar = new DockPanel { Margin = new Thickness(7, 0, 7, 0), LastChildFill = false };
        var row = Row();
        toolbar.Children.Add(row);
        string[] views = ["等轴", "俯视", "正视", "侧视"];
        string[] icons = [
            "M2,5 L9,1 L16,5 L9,9 Z M2,5 L2,13 L9,17 L16,13 L16,5 M9,9 L9,17",
            "M2,2 H16 V16 H2 Z M2,7 H16 M7,2 V16",
            "M2,5 H16 V16 H2 Z M2,5 L5,2 H15 L16,5 M9,5 V16",
            "M5,2 H16 V16 H5 Z M5,2 L2,5 V15 L5,16 M5,9 H16"
        ];
        for (int i = 0; i < views.Length; i++)
        {
            int index = i;
            var button = Tool(views[i], views[i] + "视图", () => Preset(index), icons[i]);
            _presets[i] = button;
            row.Children.Add(button);
        }
        row.Children.Add(Divider());
        _colors[0] = Tool("功能", "按电路功能配色", () => SetMaterials(false));
        _colors[1] = Tool("材质", "按原版方块和物态显示", () => SetMaterials(true));
        row.Children.Add(_colors[1]);
        row.Children.Add(_colors[0]);
        row.Children.Add(Divider());
        _glass = Tool("玻璃", "显示或隐藏玻璃支撑  (G)", ToggleGlass);
        row.Children.Add(_glass);
        _highlightToggle=Tool("电平","切换电平或路径高亮。按住 Ctrl 单击器件查找关联 RTL 端点。",()=>{
            _view=_view with {Highlight=_view.Highlight==null?_mask:null};
            Sync();Request();
        });
        _highlightToggle.Visibility=Visibility.Collapsed;
        row.Children.Add(_highlightToggle);
        var zoom = Row();
        DockPanel.SetDock(zoom, Dock.Right);
        toolbar.Children.Add(zoom);
        zoom.Children.Add(Tool("定位", "定位引脚、布线标签、区块、层或坐标  (Ctrl+F)", OpenSearch,
            "M4,2 H10 V4 H12 V10 H10 V12 H4 V10 H2 V4 H4 Z M11,11 L16,16 M13,11 L17,15"));
        zoom.Children.Add(Divider());
        zoom.Children.Add(Tool("", "缩小  (−)", () => Zoom(.8), "M3,9 H15"));
        _zoom = Tool("100%", "还原比例并居中", Fit);
        _zoom.FontFamily = Mono;
        _zoom.MinWidth = 52;
        zoom.Children.Add(_zoom);
        zoom.Children.Add(Tool("", "放大  (+)", () => Zoom(1.25), "M3,9 H15 M9,3 V15"));
        zoom.Children.Add(Divider());
        zoom.Children.Add(Tool("复位", "还原相机、显示全部方块  (Home)", Reset,
            "M2,7 V2 H7 M11,2 H16 V7 M16,11 V16 H11 M7,16 H2 V11"));
        AddRow(0, toolbar, true);

        _renderArea = new Grid { ClipToBounds = true, Background = Surface };
        _surface.Child = _image;
        _renderArea.Children.Add(_surface);
        _renderArea.Children.Add(_mark);
        Grid.SetRow(_renderArea, 1);
        _layout.Children.Add(_renderArea);
        var filters = new StackPanel();
        for (int i = 0; i < _groups.Length; i++)
        {
            int index = i;
            string name = i == 0 ? "全部" : ChipScene.GroupNames[i];
            var button = Tool("", name, () => Filter((ChipScene.Group)index));
            button.Tag = "filter";
            var header = Row();
            header.Children.Add(new Border
            {
                Width = 11,
                Height = 11,
                BorderBrush = Edge,
                BorderThickness = new Thickness(1),
                Background = Ink(ChipScene.GroupColors[i]),
                Margin = new Thickness(0, 0, 8, 0)
            });
            header.Children.Add(new TextBlock
            {
                Text = name,
                FontFamily = Chinese,
                FontSize = 11.8,
                VerticalAlignment = VerticalAlignment.Center
            });
            button.Content = header;
            button.Height = 25;
            button.Padding = new Thickness(6, 0, 6, 0);
            button.HorizontalContentAlignment = HorizontalAlignment.Left;
            _groups[i] = button;
            filters.Children.Add(button);
        }
        _legend = Badge(filters, HorizontalAlignment.Left, VerticalAlignment.Top);
        _legend.Padding = new Thickness(4);
        _legend.MinWidth = 86;
        _renderArea.Children.Add(_legend);
        _count.FontFamily = Mono;
        _count.Foreground = TextColor;
        var info = Badge(_count, HorizontalAlignment.Right, VerticalAlignment.Top);
        info.IsHitTestVisible = false;
        _renderArea.Children.Add(info);
        _compass.IsHitTestVisible = false;
        _compass.Margin = new Thickness(12, 0, 0, 9);
        _renderArea.Children.Add(_compass);
        _message.TextAlignment = TextAlignment.Center;
        _message.TextWrapping = TextWrapping.Wrap;
        _message.MaxWidth = 420;
        _message.IsHitTestVisible = false;
        _message.Background = Overlay;
        _message.HorizontalAlignment = HorizontalAlignment.Center;
        _message.Padding = new Thickness(14, 9, 14, 9);
        _renderArea.Children.Add(_message);
        _state.FontFamily = Mono;
        _state.Foreground = Accent;
        _state.TextWrapping = TextWrapping.Wrap;
        _state.MaxHeight = 52;
        _position.Foreground = TextColor;
        _position.Margin = new Thickness(0, 3, 0, 0);
        var picked = new StackPanel { MaxWidth = 370 };
        picked.Children.Add(_state);
        picked.Children.Add(_position);
        _inspect = Badge(picked, HorizontalAlignment.Right, VerticalAlignment.Bottom);
        _inspect.Visibility = Visibility.Collapsed;
        _inspect.IsHitTestVisible = false;
        _renderArea.Children.Add(_inspect);
        var search = new StackPanel { Width = 380 };
        var tabs = Row();
        string[] titles = ["引脚", "线网与标签", "区块", "Y 层"];
        for (int i = 0; i < titles.Length; i++)
        {
            int index = i;
            _categories[i] = Tool(titles[i], "浏览" + titles[i], () => SetCategory(index));
            _categories[i].Width = 93;
            tabs.Children.Add(_categories[i]);
        }
        tabs.Margin = new Thickness(0, 3, 0, 6);
        search.Children.Add(tabs);
        var find = new DockPanel();
        var seek = Tool("定位", "定位到选中方块  (Enter)", Find);
        var close = Tool("", "关闭搜索  (Esc)", CloseSearch, "M4,4 L14,14 M4,14 L14,4");
        DockPanel.SetDock(close, Dock.Right);
        DockPanel.SetDock(seek, Dock.Right);
        find.Children.Add(close);
        find.Children.Add(seek);
        _query.Margin = new Thickness(0, 0, 6, 0);
        AutomationProperties.SetName(_query, "引脚、线网标签、区块、层或 X Y Z 坐标");
        _query.TextChanged += (_, _) => UpdateResults();
        _query.KeyDown += (_, e) =>
        {
            if (e.Key == Key.Enter) { Find(); e.Handled = true; }
            else if (e.Key == Key.Escape) { CloseSearch(); e.Handled = true; }
        };
        find.Children.Add(_query);
        search.Children.Add(find);
        _lookupHint.Margin = new Thickness(2, 5, 0, 5);
        _lookupHint.TextWrapping = TextWrapping.Wrap;
        search.Children.Add(_lookupHint);
        _scroll.Content = _results;
        search.Children.Add(_scroll);
        _finder = Badge(search, HorizontalAlignment.Center, VerticalAlignment.Top);
        _finder.Background = Panel;
        _finder.Visibility = Visibility.Collapsed;
        _renderArea.Children.Add(_finder);
        _surface.SizeChanged += (_, _) =>
        {
            double width = _surface.ActualWidth;
            foreach (var button in _presets)
                if (button.Content is StackPanel panel)
                    panel.Children[0].Visibility = width >= 746 ? Visibility.Visible : Visibility.Collapsed;
            _scroll.MaxHeight = Math.Clamp(_surface.ActualHeight - 134, 26, 225);
            _compass.Visibility = _surface.ActualHeight >= 286 ? Visibility.Visible : Visibility.Collapsed;
            _legend.Visibility = _surface.ActualHeight >= 196 ? Visibility.Visible : Visibility.Collapsed;
            if (_scene != null) Request(_frame is not null);
        };
        _surface.MouseDown += PointerDown;
        _surface.MouseMove += PointerMove;
        _surface.MouseUp += PointerUp;
        _surface.MouseWheel += (_, e) =>
        {
            if (_scene == null) return;
            Zoom(Math.Pow(1.21, e.Delta / 120.0), e.GetPosition(_surface));
            e.Handled = true;
        };
        _surface.LostMouseCapture += (_, _) => { _held = null; _surface.Cursor = Cursors.Cross; };
        _surface.MouseLeave += (_, _) => { _hover = -1; Describe(); };
        KeyDown += OnKey;
        Unloaded += (_, _) => _settle.Stop();
        Loaded += (_, _) => { if (_scene != null && (_frame == null || _preview)) Request(); };

        var strip = new DockPanel { Margin = new Thickness(9, 0, 10, 0) };
        var modes = Row();
        string[] cuts = ["全层", "剖切", "单层"];
        string[] desc = ["显示所有高度", "隐藏指定高度以上的方块", "只保留指定高度的一层"];
        for (int i = 0; i < cuts.Length; i++)
        {
            int index = i;
            _modes[i] = Tool(cuts[i], desc[i], () => Slice((ChipSlice)index));
            modes.Children.Add(_modes[i]);
        }
        modes.Children.Add(Divider());
        modes.Children.Add(Tool("", "降低一格  (Page Down)", () => Step(-1), "M11,3 L5,9 L11,15"));
        strip.Children.Add(modes);
        var right = Row();
        DockPanel.SetDock(right, Dock.Right);
        strip.Children.Add(right);
        right.Children.Add(Tool("", "升高一格  (Page Up)", () => Step(1), "M7,3 L13,9 L7,15"));
        _height.Width = 61;
        _height.FontFamily = Mono;
        _height.TextAlignment = TextAlignment.Center;
        _height.Foreground = TextColor;
        right.Children.Add(_height);
        _level = new Slider
        {
            Template = _sliderTemplate,
            VerticalAlignment = VerticalAlignment.Center,
            HorizontalAlignment = HorizontalAlignment.Stretch,
            IsSnapToTickEnabled = true,
            TickFrequency = 1,
            IsMoveToPointEnabled = true,
            SmallChange = 1,
            LargeChange = 4,
            Cursor = Cursors.Hand,
            Margin = new Thickness(6, 0, 6, 0),
            ToolTip = "Y 高度，拖动时自动切换到剖切视图"
        };
        AutomationProperties.SetName(_level, "版图 Y 高度");
        _level.ValueChanged += (_, _) => { if (!_syncing) SetLevel((int)Math.Round(_level.Value), true); };
        strip.Children.Add(_level);
        AddRow(2, strip, false);

        var footer = new DockPanel { Margin = new Thickness(12, 0, 10, 0) };
        _dimensions.FontFamily = Mono;
        _dimensions.HorizontalAlignment = HorizontalAlignment.Right;
        DockPanel.SetDock(_dimensions, Dock.Right);
        footer.Children.Add(_dimensions);
        _isolate = Tool("仅同组", "只显示相同布线标签的方块", Isolate);
        _focusLayer = Tool("本层", "只看选中方块所在的 Y 层", FocusLayer);
        _focusChunk = Tool("本区块", "只看选中方块所在的 16 × 16 区块", FocusChunk);
        _clear = Tool("", "清除选择  (Esc)", Dismiss, "M4,4 L14,14 M4,14 L14,4");
        foreach (var button in new[] { _clear, _isolate, _focusChunk, _focusLayer })
        {
            button.Height = 25;
            DockPanel.SetDock(button, Dock.Right);
            footer.Children.Add(button);
        }
        _details.TextTrimming = TextTrimming.CharacterEllipsis;
        _details.Margin = new Thickness(0, 0, 14, 0);
        footer.Children.Add(_details);
        AddRow(3, footer, false);
        Enable(false);
        Sync();
    }

    private static TextBlock Label(string text, double size) => new()
    {
        Text = text,
        FontSize = size,
        FontFamily = Chinese,
        Foreground = Muted,
        VerticalAlignment = VerticalAlignment.Center
    };
    private static StackPanel Row() => new()
    {
        Orientation = Orientation.Horizontal,
        VerticalAlignment = VerticalAlignment.Center
    };
    private static Border Divider() => new()
    {
        Background = Edge,
        Height = 16,
        Width = 1,
        Margin = new Thickness(5, 0, 5, 0)
    };
    private static Border Badge(UIElement content, HorizontalAlignment h, VerticalAlignment v) => new()
    {
        Child = content,
        HorizontalAlignment = h,
        VerticalAlignment = v,
        Background = Overlay,
        BorderBrush = Edge,
        BorderThickness = new Thickness(2),
        Padding = new Thickness(9, 5, 9, 5),
        Margin = new Thickness(9)
    };
    private void AddRow(int index, UIElement child, bool bottom)
    {
        var panel = new Border
        {
            Background = Panel,
            BorderBrush = Edge,
            BorderThickness = bottom ? new Thickness(0, 0, 0, 1) : new Thickness(0, 1, 0, 0),
            Child = child
        };
        Grid.SetRow(panel, index);
        _layout.Children.Add(panel);
    }

    private Button Tool(string name, string hint, Action action, string? icon = null)
    {
        var b = new Button
        {
            Style = null,
            Content = name,
            ToolTip = hint,
            FontFamily = Chinese,
            FontSize = 12,
            Foreground = TextColor,
            Background = Stone,
            Cursor = Cursors.Hand,
            Template = _buttonTemplate,
            Padding = new Thickness(5, 0, 5, 0),
            Margin = new Thickness(1, 0, 1, 0),
            Height = 28,
            HorizontalContentAlignment = HorizontalAlignment.Center,
            VerticalContentAlignment = VerticalAlignment.Center
        };
        AutomationProperties.SetName(b, hint);
        if (icon != null)
        {
            var item = Row();
            var path = new PathShape
            {
                Data = Geometry.Parse(icon),
                Stretch = Stretch.Uniform,
                Width = 14,
                Height = 14,
                StrokeThickness = 1.65,
                StrokeLineJoin = PenLineJoin.Miter,
                StrokeStartLineCap = PenLineCap.Square,
                StrokeEndLineCap = PenLineCap.Square,
                Margin = new Thickness(0, 0, name.Length > 0 ? 5 : 0, 0)
            };
            path.SetBinding(System.Windows.Shapes.Shape.StrokeProperty, new System.Windows.Data.Binding("Foreground") { Source = b });
            item.Children.Add(path);
            if (name.Length > 0)
                item.Children.Add(new TextBlock { Text = name, VerticalAlignment = VerticalAlignment.Center });
            b.Content = item;
        }
        b.Click += (_, _) => action();
        return b;
    }

    private static void Active(Button button, bool on)
    {
        button.Foreground = on ? Accent : TextColor;
        button.Background = on ? Selected : button.Tag as string == "filter" ? Panel : Stone;
    }

    private void Enable(bool enabled)
    {
        foreach (UIElement c in _layout.Children) if (c != _renderArea) c.IsEnabled = enabled;
        _legend.IsEnabled = enabled;
        _count.Visibility = enabled ? Visibility.Visible : Visibility.Hidden;
        _surface.IsEnabled = enabled;
    }

    /// <summary>Read the coordinate table and render the first frame off the UI thread.</summary>
    public async Task LoadAsync(string layoutPath, CancellationToken token = default)
    {
        Dispatcher.VerifyAccess();
        ObjectDisposedException.ThrowIf(_disposed, this);
        ArgumentException.ThrowIfNullOrWhiteSpace(layoutPath);
        _settle.Stop();
        _load?.Cancel();
        _load?.Dispose();
        var source = CancellationTokenSource.CreateLinkedTokenSource(token);
        _load = source;
        _scene = null;
        _frame = null;
        _image.Source = null;
        _mark.Set(null);
        _inspect.Visibility = Visibility.Collapsed;
        _results.Children.Clear();
        _finder.Visibility = Visibility.Collapsed;
        _query.Clear();
        _hover = -1;
        _view = Initial(0);
        _mask=null;_highlightToggle.Visibility=Visibility.Collapsed;
        _paintError = null;
        _count.Text = _dimensions.Text = _details.Text = "";
        Enable(false);
        Message("正在读取方块和引脚…");
        CancellationToken request = source.Token;
        try
        {
            var data = await Task.Run(() => ChipScene.Load(layoutPath, request), request);
            request.ThrowIfCancellationRequested();
            if (_disposed || source != _load) return;
            _scene = data;
            _view = Initial(data.MaxY);
            _syncing = true;
            _level.Minimum = data.MinY;
            _level.Maximum = data.MaxY;
            _level.Value = data.MaxY;
            _level.IsEnabled = data.MinY != data.MaxY;
            _syncing = false;
            _level.ToolTip = $"Y = {data.MinY} … {data.MaxY}，拖动时自动剖切";
            for (int i = 0; i < _groups.Length; i++)
            {
                int count = i == 0 ? data.Blocks.Count : data.Counts[i];
                _groups[i].ToolTip = $"{ChipScene.GroupNames[i]} · {count:N0} 个方块";
                _groups[i].IsEnabled = count > 0;
                _groups[i].Visibility = count > 0 ? Visibility.Visible : Visibility.Collapsed;
            }
            _glass.IsEnabled = data.Materials.Any(m => m.Shape == ChipScene.Shape.Glass);
            _categories[0].IsEnabled = data.Pins.Count != 0;
            _categories[1].IsEnabled = data.Owners.Count > 1;
            Enable(true);
            Sync();
            Message("正在生成等轴视图…");
            await Render(false);
            request.ThrowIfCancellationRequested();
            if (_paintError is not null) throw new InvalidOperationException("无法生成版图。", _paintError);
            // A caller may re-use its navigation token for a later operation.
            // A successful load should remain interactive after that token is cancelled.
            if (token.CanBeCanceled && source == _load)
            {
                _load = new CancellationTokenSource();
                source.Dispose();
            }
        }
        catch (OperationCanceledException)
        {
            if (!_disposed && source == _load)
            {
                _scene = null;
                _frame = null;
                _image.Source = null;
                Enable(false);
                Message("载入已取消。");
            }
            throw;
        }
        catch (Exception ex)
        {
            if (!_disposed && source == _load)
            {
                _scene = null;
                _frame = null;
                _image.Source = null;
                Enable(false);
                Message("无法显示版图\n" + ex.Message);
            }
            throw;
        }
    }

    private void Message(string? text)
    {
        _message.Text = text ?? "";
        _message.Visibility = string.IsNullOrEmpty(text) ? Visibility.Collapsed : Visibility.Visible;
    }

    private void Request(bool moving = false)
    {
        if (_disposed || _scene == null) return;
        _settle.Stop();
        if (moving) _settle.Start();
        _ = Render(moving);
    }

    private void FinishMovement(object? sender, EventArgs e)
    {
        _settle.Stop();
        Request();
    }

    // Coalesce pointer and resize events. Even a long drag has at most one
    // background frame in progress and a single pending camera position.
    private Task Render(bool moving)
    {
        _pending = true;
        _preview = moving;
        if (_painting.IsCompleted) _painting = Pump();
        return _painting;
    }

    private async Task Pump()
    {
        await Task.Yield();
        while (_pending && !_disposed && _scene is { } scene && _load is { } load)
        {
            if (_preview)
            {
                double remaining = 40 - Stopwatch.GetElapsedTime(_lastPreview).TotalMilliseconds;
                if (remaining > 0) await Task.Delay((int)Math.Ceiling(remaining));
                if (_disposed || load != _load) continue;
                _lastPreview = Stopwatch.GetTimestamp();
            }
            _pending = false;
            int width = (int)Math.Round(_surface.ActualWidth);
            int height = (int)Math.Round(_surface.ActualHeight);
            if (width < 4 || height < 4) return;
            var view = _view;
            bool quick = _preview;
            var token = load.Token;
            try
            {
                var frame = await Task.Run(() => ChipRaster.Render(scene, view, width, height, quick, token, _planes), token);
                if (_disposed || load != _load || token.IsCancellationRequested) continue;
                _paintError = null;
                _frame = frame;
                _image.Source = frame.Bitmap;
                _mark.Set(frame);
                string prefix = view.Chunk is { } c ? $"区块 {c.X}, {c.Z}   " : "";
                _count.Text = prefix + (frame.Visible == scene.Blocks.Count ? $"{frame.Visible:N0} 方块" :
                    $"{frame.Visible:N0} / {scene.Blocks.Count:N0} 方块");
                _compass.Set(view.Yaw, view.Pitch);
                Message(frame.Visible == 0 ? "当前高度或筛选条件下没有方块。" : null);
            }
            catch (OperationCanceledException) when (token.IsCancellationRequested) { }
            catch (Exception ex)
            {
                if (load != _load || _disposed) continue;
                _paintError = ex;
                Message("版图渲染失败\n" + ex.Message);
            }
        }
    }

    private void Sync()
    {
        for (int i = 0; i < _groups.Length; i++) Active(_groups[i], (int)_view.Filter == i);
        for (int i = 0; i < _modes.Length; i++) Active(_modes[i], (int)_view.Slice == i);
        for (int i = 0; i < _colors.Length; i++) Active(_colors[i], (i == 1) == _view.Materials);
        Active(_glass, _view.Glass && _glass.IsEnabled);
        Active(_highlightToggle,_view.Highlight!=null);
        for (int i = 0; i < _presets.Length; i++)
        {
            var p = Angles(i);
            Active(_presets[i], Math.Abs(_view.Yaw - p.yaw) < .001 && Math.Abs(_view.Pitch - p.pitch) < .001);
        }
        _syncing = true;
        _level.Value = _view.Level;
        _syncing = false;
        _height.Text = _scene != null ? $"Y {_view.Level}" : "Y —";
        _zoom.Content = $"{_view.Zoom * 100:0}%";
        bool chosen = _view.Selected >= 0 && _scene != null;
        _clear.Visibility = chosen || _view.Chunk.HasValue ? Visibility.Visible : Visibility.Collapsed;
        _focusLayer.Visibility = chosen ? Visibility.Visible : Visibility.Collapsed;
        _focusChunk.Visibility = chosen || _view.Chunk.HasValue ? Visibility.Visible : Visibility.Collapsed;
        _focusChunk.Content = _view.Chunk.HasValue ? "全部区块" : "本区块";
        _focusChunk.ToolTip = _view.Chunk.HasValue ? "恢复完整区块范围" : "仅显示当前 16 × 16 区块";
        _inspect.Visibility = chosen ? Visibility.Visible : Visibility.Collapsed;
        _isolate.Visibility = chosen && _scene!.Blocks[_view.Selected].Owner != 0 ?
            Visibility.Visible : Visibility.Collapsed;
        _isolate.Content = _view.OnlyOwner ? "全部标签" : "同标签";
        Active(_isolate, _view.OnlyOwner);
        _dimensions.Text = chosen || _scene == null ? "" : $"{_scene.SpanX} × {_scene.SpanY} × {_scene.SpanZ}";
        _dimensions.ToolTip = "X × Y × Z 外接尺寸，单位为方块";
        Describe();
    }

    private void Describe()
    {
        if (_scene is not { } data) return;
        int id = _view.Selected >= 0 ? _view.Selected : _hover;
        if (id < 0 || id >= data.Blocks.Count)
        {
            _details.Text = "左键旋转  ·  右键平移  ·  滚轮缩放  ·  双击聚焦  ·  Ctrl+单击查 RTL";
            _details.Foreground = Muted;
            _details.ToolTip = null;
            return;
        }
        var block = data.Blocks[id];
        var mat = data.Materials[block.State];
        string owner = data.Owners[block.Owner], role = data.Roles[block.Role];
        string coords = $"({block.X}, {block.Y}, {block.Z})";
        string group = ChipScene.GroupNames[(int)block.Function];
        bool pin = data.Pins.TryGetValue((block.X, block.Y, block.Z), out string? name);
        string tag = pin ? name! : owner.Length > 0 ? owner : group;
        _details.Foreground = _view.Selected >= 0 ? Accent : TextColor;
        string chunk = $"区块 {block.X >> 4}, {block.Z >> 4}";
        _details.Text = _view.Selected < 0 ? $"{coords}   ·   {tag}   ·   {mat.Name}" :
            $"{tag}   ·   {group}" + (pin && owner.Length > 0 ? $"   ·   {owner}" : "") +
            (role.Length > 0 ? $"   ·   {role}" : "");
        if (_view.Selected >= 0)
        {
            bool on=_view.Highlight!=null&&(_view.Highlight[id>>3]&(1<<(id&7)))!=0;
            _state.Text = mat.State+(on?"  ·  "+(_view.PathMode?_highlightName:"高电平"):"");
            _position.Text = $"X {block.X}   Y {block.Y}   Z {block.Z}      {chunk}";
        }
        _details.ToolTip = $"{coords}     {chunk}     {group}  {role}\n{mat.State}" +
            (owner.Length > 0 ? $"\n布线标签   {owner}" : "") + (pin ? $"\n引脚   {name}" : "");
    }

    private static (double yaw, double pitch) Angles(int index) => index switch
    {
        1 => (Math.PI, Math.PI / 2),
        2 => (0, 0),
        3 => (Math.PI / 2, 0),
        _ => (DefaultYaw, DefaultPitch)
    };
    private void Preset(int index)
    {
        var (yaw, pitch) = Angles(index);
        _view = _view with { Yaw = yaw, Pitch = pitch };
        Fit();
    }
    private void Fit()
    {
        _view = _view with { Zoom = 1, PanX = 0, PanY = 0, Focus = -1 };
        _hover = -1;
        Sync();
        Request();
    }
    private void Reset()
    {
        _finder.Visibility = Visibility.Collapsed;
        _view = Initial(_scene?.MaxY ?? 0) with {Highlight=_view.Highlight,PathMode=_view.PathMode};
        Fit();
    }
    private void SetMaterials(bool materials)
    {
        _view = _view with { Materials = materials };
        Sync();
        Request();
    }
    private void ToggleGlass()
    {
        if (_scene is null || !_glass.IsEnabled) return;
        _view = _view with { Glass = !_view.Glass };
        if (_view.Selected >= 0 && _scene.Materials[_scene.Blocks[_view.Selected].State].Shape == ChipScene.Shape.Glass)
            ClearSelection();
        else { _hover = -1; Sync(); Request(); }
    }
    private void Filter(ChipScene.Group group)
    {
        _view = _view with { Filter = group == _view.Filter ? ChipScene.Group.All : group };
        ClearSelection();
    }
    private void Slice(ChipSlice mode)
    {
        int level = mode == ChipSlice.Full ? _scene?.MaxY ?? 0 :
            _view.Selected >= 0 && _scene != null ? _scene.Blocks[_view.Selected].Y : _view.Level;
        _view = _view with { Slice = mode, Level = level };
        ClearSelection();
    }
    private void Step(int sign) => SetLevel(_view.Level + sign, false);
    private void SetLevel(int y, bool moving)
    {
        if (_scene == null) return;
        if (_view.OnlyOwner) RestoreOwner();
        _view = _view with
        {
            Level = Math.Clamp(y, _scene.MinY, _scene.MaxY),
            Slice = _view.Slice == ChipSlice.Full ? ChipSlice.Cut : _view.Slice,
            Selected = -1,
            OnlyOwner = false
        };
        _hover = -1;
        Sync();
        Request(moving);
    }
    private void ClearSelection()
    {
        _hover = -1;
        if (_view.OnlyOwner) RestoreOwner();
        _view = _view with { Selected = -1, OnlyOwner = false };
        Sync();
        Request();
    }
    private void Dismiss()
    {
        if (_view.Selected == -1 && _view.Chunk.HasValue) FocusChunk();
        else ClearSelection();
    }
    private void RestoreOwner()
    {
        _view = _view with { OnlyOwner = false, Region = null, Focus = -1, Zoom = 1, PanX = 0, PanY = 0 };
    }
    private void Isolate()
    {
        if (_view.Selected < 0 || _scene == null || _scene.Blocks[_view.Selected].Owner == 0) return;
        if (_view.OnlyOwner) RestoreOwner();
        else
        {
            int owner = _scene.Blocks[_view.Selected].Owner;
            LocateGroup(owner, null, _view.Selected);
        }
        Sync();
        Request();
    }

    private void FocusLayer()
    {
        if (_scene == null || _view.Selected < 0) return;
        int level = _scene.Blocks[_view.Selected].Y;
        _view = Initial(level) with { Materials = _view.Materials, Slice = ChipSlice.Layer,
            Selected = _view.Selected, Yaw = Math.PI, Pitch = Math.PI / 2 };
        Fit();
    }

    private void FocusChunk()
    {
        if (_scene == null) return;
        if (_view.Chunk.HasValue)
        {
            _view = _view with { Chunk = null, Region = null };
            Fit();
            return;
        }
        if (_view.Selected < 0) return;
        var block = _scene.Blocks[_view.Selected];
        LocateGroup(0, (block.X >> 4, block.Z >> 4), _view.Selected);
        Sync();
        Request();
    }

    private void Zoom(double factor, Point? pivot = null)
    {
        if (_scene == null || _frame == null) return;
        double maximum = Math.Max(1, 68 * _view.Zoom / _frame.Unit);
        double zoom = Math.Clamp(_view.Zoom * factor, .12, maximum);
        double k = zoom / _view.Zoom;
        double x = pivot.HasValue ? pivot.Value.X / Math.Max(1, _surface.ActualWidth) - .5 : 0;
        double y = pivot.HasValue ? pivot.Value.Y / Math.Max(1, _surface.ActualHeight) - .5 : 0;
        _view = _view with { Zoom = zoom, PanX = x + (_view.PanX - x) * k, PanY = y + (_view.PanY - y) * k };
        _hover = -1;
        Sync();
        Request(true);
    }
    private void PointerDown(object sender, MouseButtonEventArgs e)
    {
        if (_scene == null || _held != null || e.ChangedButton is not (MouseButton.Left or MouseButton.Right or MouseButton.Middle))
            return;
        if (_finder.IsVisible) CloseSearch();
        _surface.Focus();
        _anchor = e.GetPosition(_surface);
        _before = _view;
        _held = e.ChangedButton;
        _panning = e.ChangedButton != MouseButton.Left || Keyboard.Modifiers.HasFlag(ModifierKeys.Shift);
        _dragged = false;
        _doubleClick = e.ClickCount == 2;
        _surface.CaptureMouse();
        _surface.Cursor = _panning ? Cursors.SizeAll : Cursors.Hand;
        e.Handled = true;
    }
    private int Pick(Point p)
    {
        if (_surface.ActualWidth <= 0 || _surface.ActualHeight <= 0 || _frame == null) return -1;
        return _frame.Pick(p.X / _surface.ActualWidth, p.Y / _surface.ActualHeight);
    }
    private void PointerMove(object sender, MouseEventArgs e)
    {
        if (_scene == null) return;
        var point = e.GetPosition(_surface);
        if (_held == null)
        {
            if (_view.Selected >= 0) return;
            int focus = Pick(point);
            if (_hover != focus) { _hover = focus; Describe(); }
            return;
        }
        var delta = point - _anchor;
        if (!_dragged && delta.LengthSquared < 12) return;
        _dragged = true;
        _hover = -1;
        if (_panning)
            _view = _before with
            {
                PanX = _before.PanX + delta.X / Math.Max(1, _surface.ActualWidth),
                PanY = _before.PanY + delta.Y / Math.Max(1, _surface.ActualHeight)
            };
        else
            _view = _before with
            {
                Yaw = (_before.Yaw + delta.X * .009) % (Math.PI * 2),
                Pitch = Math.Clamp(_before.Pitch + delta.Y * .008, -Math.PI / 2, Math.PI / 2)
            };
        Request(true);
    }
    private void PointerUp(object sender, MouseButtonEventArgs e)
    {
        if (_held != e.ChangedButton || _scene == null) return;
        if (!_dragged && _held == MouseButton.Left)
        {
            int selected = Pick(e.GetPosition(_surface));
            if(selected>=0&&Keyboard.Modifiers.HasFlag(ModifierKeys.Control))
            {
                var cell=_scene.Blocks[selected];
                SourceRequested?.Invoke(cell.X,cell.Y,cell.Z);
            }
            if (selected < 0 && _view.OnlyOwner) RestoreOwner();
            _view = _view with { Selected = selected, OnlyOwner = selected >= 0 && _view.OnlyOwner };
            if (_doubleClick && selected >= 0 && _frame is { } frame)
                _view = _view with { Focus = selected, Zoom = _view.Zoom * Math.Max(1, 34 / frame.Unit),
                                    PanX = 0, PanY = 0 };
            _hover = -1;
        }
        _held = null;
        _surface.ReleaseMouseCapture();
        _surface.Cursor = Cursors.Cross;
        Sync();
        Request();
        e.Handled = true;
    }

    private void OpenSearch()
    {
        if (_scene == null) return;
        _finder.Visibility = Visibility.Visible;
        SetCategory(_scene.Pins.Count > 0 ? 0 : _scene.Owners.Count > 1 ? 1 : 2);
    }
    private void CloseSearch()
    {
        _finder.Visibility = Visibility.Collapsed;
        _surface.Focus();
    }
    private void SetCategory(int index)
    {
        _category = index;
        for (int i = 0; i < _categories.Length; i++) Active(_categories[i], i == index);
        if (_query.Text.Length == 0) UpdateResults();
        else _query.Clear();
        _query.Focus();
    }

    private IEnumerable<(string Key, string Label, string Query)> Suggestions(ChipScene data)
    {
        switch (_category)
        {
            case 0:
                foreach (var ((x, y, z), name) in data.Pins)
                    yield return (name, $"{name}      ({x}, {y}, {z})", $"{x} {y} {z}");
                break;
            case 1:
                foreach (var owner in data.Owners.Skip(1))
                {
                    string kind = data.Nets.Contains(owner) ? "线网" : "标签";
                    yield return (owner, $"{kind}    {owner}", $"标签 {owner}");
                }
                break;
            case 2:
                foreach (var (x, z) in data.Chunks.Order())
                    yield return ($"{x},{z}", $"区块 {x}, {z}     X {16 * x} … {16 * x + 15}    Z {16 * z} … {16 * z + 15}",
                                  $"区块 {x} {z}");
                break;
            case 3:
                foreach (int y in data.Layers.OrderDescending())
                    yield return ($"{y}", $"Y = {y}", $"Y={y}");
                break;
        }
    }

    private void UpdateResults()
    {
        if (_scene is not { } data || _finder.Visibility != Visibility.Visible) return;
        _results.Children.Clear();
        _scroll.ScrollToTop();
        _lookupHint.Foreground = Muted;
        _lookupHint.Text = _category switch
        {
            0 => "输入引脚名，或键入方块坐标 X Y Z",
            1 => "按方块表中的布线标签筛选，带线网记录的条目标为“线网”",
            2 => "输入区块坐标 X Z，每个区块占 16 × 16 格",
            _ => "输入 Y 高度，切换到这一层的俯视图"
        };
        string text = _query.Text.Trim();
        if (_category == 2) text = string.Join(",", Numbers(text));
        foreach (var (key, label, query) in Suggestions(data))
        {
            if (!key.Contains(text, StringComparison.OrdinalIgnoreCase)) continue;
            if (_results.Children.Count == 48)
            {
                _lookupHint.Text = "已列出前 48 项。请继续输入以缩小范围。";
                break;
            }
            var choice = Tool("", label, () => Find(query));
            choice.Content = new TextBlock { Text = label, FontFamily = Mono,
                TextTrimming = TextTrimming.CharacterEllipsis, VerticalAlignment = VerticalAlignment.Center };
            choice.HorizontalContentAlignment = HorizontalAlignment.Stretch;
            choice.Background = Panel;
            choice.Height = 26;
            choice.Tag = query;
            _results.Children.Add(choice);
        }
        if (_results.Children.Count == 0) _lookupHint.Text = "按 Enter 定位准确名称或 X Y Z 方块坐标。";
    }
    private void Find() => Find(null);
    private void Find(string? choice)
    {
        string query = choice ?? _query.Text.Trim();
        if (choice == null && query.Length > 0)
        {
            if (_category == 1 && _scene?.Owners.Contains(query) == true) query = "标签 " + query;
            else if (_category == 2 && Numbers(query).Length == 2) query = "区块 " + query;
            else if (_category == 3 && int.TryParse(query, out _)) query = "Y=" + query;
        }
        if (Locate(query) || (choice == null && _results.Children.Count == 1 &&
            _results.Children[0] is Button { Tag: string only } && Locate(only))) CloseSearch();
        else
        {
            _lookupHint.Text = "没有找到该目标。请选择列表中的项目或检查坐标。";
            _lookupHint.Foreground = Accent;
            _query.Focus();
            _query.SelectAll();
        }
    }
    private static string[] Numbers(string text) =>
        text.Replace('−', '-').Trim('(', ')', '[', ']').Split(new[] { ',', '，', ' ', '\t', '×' },
            StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries);

    // Fit to the actual extent of this tag or chunk. Negative block coordinates
    // use an arithmetic right shift, just like the world chunk grid.
    private bool LocateGroup(int owner, (int X, int Z)? chunk, int selected = -1)
    {
        if (_scene is not { } scene || owner <= 0 && !chunk.HasValue) return false;
        ChipRegion? bounds = null;
        for (int i = 0; i < scene.Blocks.Count; i++)
        {
            var b = scene.Blocks[i];
            if (chunk is { } c ? b.X >> 4 != c.X || b.Z >> 4 != c.Z : owner != b.Owner) continue;
            bounds = bounds?.Include(b) ?? ChipRegion.At(b);
            if (selected < 0 && owner > 0) selected = i;
        }
        if (!bounds.HasValue) return false;
        _view = Initial(scene.MaxY) with { Materials = _view.Materials, Region = bounds,
            Chunk = chunk, Selected = selected, OnlyOwner = owner > 0 };
        return true;
    }

    /// <summary>
    /// Locate a physical pin, routing owner, chunk, Y layer or signed world X,Y,Z.
    /// Missing targets do not alter the current selection or camera.
    /// </summary>
    public bool Locate(string query)
    {
        Dispatcher.VerifyAccess();
        if (_disposed || _scene is not { } scene || string.IsNullOrWhiteSpace(query)) return false;
        query = query.Trim();
        if (query.StartsWith("区块 ", StringComparison.Ordinal))
        {
            var pair = Numbers(query[3..]);
            if (pair.Length != 2 || !int.TryParse(pair[0], out int cx) ||
                !int.TryParse(pair[1], out int cz) || !LocateGroup(0, (cx, cz))) return false;
        }
        else if (query.StartsWith("Y=", StringComparison.OrdinalIgnoreCase))
        {
            if (!int.TryParse(query[2..], out int level) ||
                !scene.Layers.Contains(level) && !scene.Blocks.Exists(b => b.Y == level)) return false;
            _view = Initial(level) with { Materials = _view.Materials, Slice = ChipSlice.Layer,
                Yaw = Math.PI, Pitch = Math.PI / 2 };
        }
        else if (query.StartsWith("标签 ", StringComparison.Ordinal))
        {
            if (!LocateGroup(scene.Owners.IndexOf(query[3..]), null)) return false;
        }
        else
        {
            (int X, int Y, int Z)? coordinate = null;
            var numbers = Numbers(query);
            if (numbers.Length == 3 && int.TryParse(numbers[0], out int x) &&
                int.TryParse(numbers[1], out int y) && int.TryParse(numbers[2], out int z))
                coordinate = (x, y, z);
            else
            {
                string suffix = " " + query;
                foreach (var (pos, name) in scene.Pins)
                {
                    if (name != query && !name.EndsWith(suffix, StringComparison.Ordinal)) continue;
                    coordinate = pos;
                    break;
                }
            }
            if (coordinate is { } point)
            {
                int id = scene.Blocks.FindIndex(b => (b.X, b.Y, b.Z) == point);
                if (id < 0) return false;
                LocateBlock(scene, id, scene.Pins.ContainsKey(point));
            }
            else if (!LocateGroup(scene.Owners.IndexOf(query), null)) return false;
        }
        _hover = -1;
        _finder.Visibility = Visibility.Collapsed;
        Sync();
        Request();
        return true;
    }

    private void LocateBlock(ChipScene scene, int id, bool pin)
    {
        // Present an edge pin from outside the die. An internal block is
        // exposed by cutting above its Y coordinate and looking down.
        var b = scene.Blocks[id];
        bool front = pin && (b.Z == scene.MinZ || b.Z == scene.MaxZ);
        bool side = pin && !front && (b.X == scene.MinX || b.X == scene.MaxX);
        double yaw = front ? (b.Z == scene.MinZ ? 0 : Math.PI) :
                     side ? (b.X == scene.MaxX ? Math.PI / 2 : -Math.PI / 2) : Math.PI;
        double pitch = front || side ? 0 : Math.PI / 2;
        double width = Math.Max(600, _surface.ActualWidth), height = Math.Max(260, _surface.ActualHeight);
        double unit = Math.Min(width * .90 / (side ? scene.SpanZ : scene.SpanX),
                             height * .90 / (front || side ? scene.SpanY : scene.SpanZ));
        _view = Initial(scene.MaxY) with
        {
            Selected = id, Focus = id, Materials = _view.Materials,
            Yaw = yaw, Pitch = pitch,
            Slice = front || side ? ChipSlice.Full : ChipSlice.Cut,
            Level = front || side ? scene.MaxY : b.Y,
            Zoom = Math.Max(1, 29 / unit)
        };
    }

    private void OnKey(object sender, KeyEventArgs e)
    {
        if (_scene == null || _query.IsKeyboardFocusWithin) return;
        switch (e.Key)
        {
            case Key.F when Keyboard.Modifiers.HasFlag(ModifierKeys.Control): OpenSearch(); break;
            case Key.G when Keyboard.Modifiers == ModifierKeys.None: ToggleGlass(); break;
            case Key.Home: Reset(); break;
            case Key.Escape: if (_finder.IsVisible) CloseSearch(); else Dismiss(); break;
            case Key.PageDown: Step(-1); break;
            case Key.PageUp: Step(1); break;
            case Key.Add: case Key.OemPlus: Zoom(1.25); break;
            case Key.Subtract: case Key.OemMinus: Zoom(.8); break;
            default: return;
        }
        e.Handled = true;
    }

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        _settle.Stop();
        _settle.Tick -= FinishMovement;
        _load?.Cancel();
        _load?.Dispose();
        _load = null;
        if (_surface.IsMouseCaptured) _surface.ReleaseMouseCapture();
        _image.Source = null;
        _scene = null;
        _frame = null;
        _pending = false;
    }

    private sealed class Marker : FrameworkElement
    {
        private double _x = -1, _y = -1, _halfWidth, _halfHeight;
        private static readonly Pen Dark = new(Ink(0x0B0E10), 4);
        private static readonly Pen Bright = new(Ink(0xFFE29D), 1.75);
        internal void Set(ChipFrame? frame)
        {
            _x = frame?.TargetX ?? -1;
            _y = frame?.TargetY ?? -1;
            _halfWidth = Math.Max(8, (frame?.TargetHalfWidth ?? 0) + 3);
            _halfHeight = Math.Max(8, (frame?.TargetHalfHeight ?? 0) + 3);
            InvalidateVisual();
        }
        protected override void OnRender(DrawingContext dc)
        {
            if (_x < 0 || _x > 1 || _y < 0 || _y > 1) return;
            var centre = new Point(_x * ActualWidth, _y * ActualHeight);
            void Outline(Pen stroke)
            {
                double length = Math.Clamp(Math.Min(_halfWidth, _halfHeight) * .56, 5, 12);
                for (int i = -1; i <= 1; i += 2)
                    for (int j = -1; j <= 1; j += 2)
                    {
                        var corner = centre + new Vector(i * _halfWidth, j * _halfHeight);
                        dc.DrawLine(stroke, corner, corner - new Vector(i * length, 0));
                        dc.DrawLine(stroke, corner, corner - new Vector(0, j * length));
                    }
            }
            Outline(Dark);
            Outline(Bright);
        }
    }

    private sealed class Compass : FrameworkElement
    {
        private static readonly Brush X = Ink(0xFF8882), Y = Ink(0x7CE2AC), Z = Ink(0x78B8F4);
        private static readonly Typeface Type = new(Mono, FontStyles.Normal, FontWeights.SemiBold, FontStretches.Normal);
        private double _yaw = DefaultYaw, _pitch = DefaultPitch;
        internal Compass()
        {
            Width = 66; Height = 66;
            HorizontalAlignment = HorizontalAlignment.Left;
            VerticalAlignment = VerticalAlignment.Bottom;
        }
        internal void Set(double yaw, double pitch)
        {
            if (_yaw == yaw && _pitch == pitch) return;
            _yaw = yaw; _pitch = pitch;
            InvalidateVisual();
        }
        protected override void OnRender(DrawingContext dc)
        {
            var origin = new Point(33, 33);
            dc.DrawRectangle(Overlay, new Pen(Edge, 2), new Rect(1, 1, 64, 64));
            void Axis(string text, Brush color, double u, double v)
            {
                if (u * u + v * v < .045) return;
                var offset = new Vector(u, v);
                dc.DrawLine(new Pen(color, 1.4), origin, origin + offset * 17.5);
                var name = new FormattedText(text, CultureInfo.InvariantCulture, FlowDirection.LeftToRight,
                    Type, 11, color, VisualTreeHelper.GetDpi(this).PixelsPerDip);
                dc.DrawText(name, origin + offset * 24 - new Vector(name.Width * .5, name.Height * .5));
            }
            Axis("X", X, -Math.Cos(_yaw), Math.Sin(_yaw) * Math.Sin(_pitch));
            Axis("Y", Y, 0, -Math.Cos(_pitch));
            Axis("Z", Z, -Math.Sin(_yaw), -Math.Cos(_yaw) * Math.Sin(_pitch));
            dc.DrawRectangle(TextColor, null, new Rect(31, 31, 4, 4));
        }
    }
}
