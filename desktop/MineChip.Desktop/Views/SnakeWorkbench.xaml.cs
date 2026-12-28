using System;
using System.Collections.Generic;
using System.Globalization;
using System.Numerics;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;

namespace MineChip.Desktop.Views;

/// <summary>
/// The desktop drives the direction and reset inputs. Every visible game value
/// comes from the machine, never a second implementation of the game rules.
/// </summary>
public sealed partial class SnakeWorkbench : UserControl, IDisposable
{
    public event Action? FirmwareRequested;

    private static readonly Brush Mint = SnakeDrawing.Ink(0x71E7B6), Light = SnakeDrawing.Ink(0xDCE6EB),
        Dim = SnakeDrawing.Ink(0xA8B5BF), GreenPlate = SnakeDrawing.Ink(0x223F39),
        Track = SnakeDrawing.Ink(0x333F49), Amber = SnakeDrawing.Ink(0xFFBB73),
        Error = SnakeDrawing.Ink(0xFFA490), DarkRed = SnakeDrawing.Ink(0x4A2B2A);
    private static readonly Geometry PlayShape = Icon("M1,1 L11,7 L1,13 Z");
    private static readonly Geometry PauseShape = Icon("M1,1 H5 V13 H1 Z M9,1 H13 V13 H9 Z");
    private static readonly int[] Milliseconds = [460, 290, 165];
    private readonly ISnakeMachine _machine;
    private readonly DispatcherTimer _clock;
    private readonly Queue<SnakeDirection> _turns = new(2);
    private readonly Button[] _arrows;
    private readonly Button[] _speeds;
    private SnakeFrame _frame;
    private Window? _owner;
    private string? _fault;
    private bool _stepping, _disposed, _paused, _mono;
    private bool _wrap, _seed, _nextWrap, _nextSeed;
    private int _speed = 1, _inspect = -1;
    private bool Finished => _frame.Won || _frame.Dead;
    private bool Pending => _wrap != _nextWrap || _seed != _nextSeed;

    public SnakeWorkbench(ISnakeMachine machine)
    {
        _machine = machine ?? throw new ArgumentNullException(nameof(machine));
        _frame = machine.Current;
        _clock = new DispatcherTimer(DispatcherPriority.Background, Dispatcher);
        _clock.Tick += Tick;
        _clock.Interval = TimeSpan.FromMilliseconds(Milliseconds[_speed]);
        InitializeComponent();
        _arrows = [Right, Down, Left, Up];
        _speeds = [Slow, Normal, Fast];
        Display.Inspected += Inspect;
        _paused = _frame.Move > 0;
        SetChoices();
        Present();
    }

    private static Geometry Icon(string path)
    {
        var shape = Geometry.Parse(path);
        shape.Freeze();
        return shape;
    }

    private static string Arrow(SnakeDirection direction) => direction switch
    {
        SnakeDirection.Up => "↑",
        SnakeDirection.Down => "↓",
        SnakeDirection.Right => "→",
        SnakeDirection.Left => "←",
        _ => "?"
    };

    private static bool Opposite(SnakeDirection a, SnakeDirection b) =>
        a switch
        {
            SnakeDirection.Right => b == SnakeDirection.Left,
            SnakeDirection.Left => b == SnakeDirection.Right,
            SnakeDirection.Up => b == SnakeDirection.Down,
            SnakeDirection.Down => b == SnakeDirection.Up,
            _ => false
        };

    private SnakeDirection LastTurn()
    {
        SnakeDirection last = _frame.Direction;
        foreach (var turn in _turns) last = turn;
        return last;
    }

    private void QueueInput(SnakeDirection input)
    {
        if (_disposed || Finished || _fault != null) return;
        SnakeDirection last = LastTurn();
        if (Opposite(last, input)) return;
        if (input != last && _turns.Count < 2) _turns.Enqueue(input);
        // A direction starts a fresh game. While explicitly paused, let the
        // player queue a turn and inspect it with the single-step control.
        if (!_clock.IsEnabled && !_paused) Start();
        else Status();
    }

    private void Start()
    {
        if (_disposed || _fault != null || Finished || !IsLoaded || !IsVisible || !IsEnabled) return;
        if (_owner != null && (!_owner.IsActive || _owner.WindowState == WindowState.Minimized)) return;
        _paused = false;
        _clock.Start();
        Status();
    }

    /// <summary>Stop the UI clock. Resuming always needs explicit user input.</summary>
    public void Pause()
    {
        if (_disposed || !_clock.IsEnabled) return;
        _clock.Stop();
        _paused = true;
        Status();
    }

    private void Toggle()
    {
        if (_disposed) return;
        if (Finished || _fault != null) Restart();
        else if (_clock.IsEnabled) Pause();
        else Start();
    }

    private void Tick(object? sender, EventArgs e)
    {
        if (_disposed || !_clock.IsEnabled) return;
        if (!IsLoaded || !IsVisible || !IsEnabled ||
            (_owner != null && (!_owner.IsActive || _owner.WindowState == WindowState.Minimized)))
        {
            Pause();
            return;
        }
        Cycle();
    }

    private void Cycle()
    {
        if (_disposed || _stepping || Finished || _fault != null) return;
        _stepping = true;
        try
        {
            SnakeDirection input = _turns.Count > 0 ? _turns.Dequeue() : _frame.Direction;
            if (Opposite(input, _frame.Direction)) input = _frame.Direction;
            _frame = _machine.Advance(input);
            if (Finished)
            {
                _clock.Stop();
                _turns.Clear();
            }
            Present();
        }
        catch (Exception ex)
        {
            StopWithError(ex);
        }
        finally
        {
            _stepping = false;
        }
    }

    private void SingleStep()
    {
        if (_disposed || Finished || _fault != null) return;
        _clock.Stop();
        _paused = true;
        Cycle();
    }

    private void Restart()
    {
        if (_disposed || _stepping) return;
        _clock.Stop();
        _turns.Clear();
        try
        {
            _frame = _machine.Restart(_nextWrap, _nextSeed);
            _wrap = _nextWrap;
            _seed = _nextSeed;
            _fault = null;
            _paused = false;
            SetChoices();
            Present();
        }
        catch (Exception ex)
        {
            StopWithError(ex);
        }
    }

    private void StopWithError(Exception ex)
    {
        _clock.Stop();
        _turns.Clear();
        _fault = ex.Message;
        Status();
    }

    private static void SelectedButton(Button b, bool selected)
    {
        b.Background = selected ? GreenPlate : Brushes.Transparent;
        b.Foreground = selected ? Mint : Dim;
        b.FontWeight = selected ? FontWeights.SemiBold : FontWeights.Normal;
    }

    private void SetChoices()
    {
        SelectedButton(ColorMode, !_mono);
        SelectedButton(MonoMode, _mono);
        for (int i = 0; i < _speeds.Length; i++) SelectedButton(_speeds[i], i == _speed);
        SelectedButton(Walls, !_nextWrap);
        SelectedButton(Wrap, _nextWrap);
        SelectedButton(SeedA, !_nextSeed);
        SelectedButton(SeedB, _nextSeed);
    }

    private void Status()
    {
        string title, label, message;
        Brush color, background;
        bool running = _clock.IsEnabled;
        if (_fault != null)
        {
            (title, label, message, color, background) = ("运行中断", "重试", _fault, Error, DarkRed);
        }
        else if (_frame.Won)
        {
            (title, label, message, color, background) = ("达成目标", "再来一局",
                $"本局得分 {_frame.Score}，蛇长 {_frame.Length}，行进 {_frame.Move} 步。", Mint, GreenPlate);
        }
        else if (_frame.Dead)
        {
            (title, label, message, color, background) = ("碰撞结束", "再来一局",
                $"本局得分 {_frame.Score}，按 R 重开。", Error, DarkRed);
        }
        else if (running)
        {
            (title, label, message, color, background) = ("进行中", "暂停",
                "方向键 / WASD 转向   ·   空格暂停", Mint, GreenPlate);
        }
        else if (_paused)
        {
            (title, label, message, color, background) = ("已暂停", "继续",
                "按空格继续，或用方向键和 N 单步移动。", Amber, Track);
        }
        else
        {
            (title, label, message, color, background) = ("准备就绪", "开始游戏",
                "按方向键或 WASD 开始，空格暂停。", Light, Track);
        }
        if (Pending && _fault == null) message = "边界和果实设置会在下次重开时生效。";
        else if (_turns.Count > 0 && !Finished && _fault == null)
        {
            string pending = "";
            foreach (var turn in _turns) pending += Arrow(turn) + "  ";
            message = "待输入   " + pending + (_paused ? " ·   N 单步，空格继续" : "");
        }
        RoundState.Background = background;
        PhaseLabel.Foreground = color;
        PhaseLabel.Text = title;
        SignalLine.Text = message;
        SignalLine.ToolTip = message;
        SignalLine.Foreground = _fault != null ? Error : Dim;
        PlayIcon.Data = running ? PauseShape : PlayShape;
        PlayLabel.Text = label;
        AutomationProperties.SetName(PlayButton, label);
        StepButton.IsEnabled = Pad.IsEnabled = !Finished && _fault == null;
        CurrentDirection.Text = Arrow(_frame.Direction);
        var selected = LastTurn();
        for (int i = 0; i < _arrows.Length; i++)
        {
            bool selectedKey = i == (int)selected;
            _arrows[i].Background = selectedKey ? GreenPlate : SnakeKey;
            _arrows[i].Foreground = selectedKey ? Mint : Light;
            _arrows[i].BorderBrush = selectedKey ? KeyOutline : Track;
        }
    }
    private static readonly Brush SnakeKey = SnakeDrawing.Ink(0x252F37), KeyOutline = SnakeDrawing.Ink(0x38735F);

    private void Present()
    {
        Score.Text = _frame.Score.ToString("D2", CultureInfo.InvariantCulture);
        Length.Text = _frame.Length.ToString("D2", CultureInfo.InvariantCulture);
        Goal.Text = "/ " + _machine.Goal.ToString(CultureInfo.InvariantCulture);
        Move.Text = _frame.Move.ToString("N0", CultureInfo.CurrentCulture);
        Edges.Text = _frame.Edges.ToString("N0", CultureInfo.CurrentCulture);
        Pc.Text = SnakeWorkbenchBus.Pc(_frame.Pc);
        Word.Text = _frame.Pc < 0 ? "—" : $"0x{_frame.Instruction:X8}";
        Firmware.Text = "VexRiscv  ·  " + _machine.FirmwareName;
        Firmware.ToolTip = Firmware.Text;
        int segments = _machine.Goal is > 0 and <= SnakeDrawing.Pixels ? _machine.Goal : 0;
        if (Progress.Children.Count != segments)
        {
            Progress.Children.Clear();
            for (int i = 0; i < segments; i++)
                Progress.Children.Add(new Border { CornerRadius = new CornerRadius(2), Margin = new Thickness(1, 0, 1, 0) });
        }
        for (int i = 0; i < segments; i++)
            ((Border)Progress.Children[i]).Background = i < _frame.Length ? Mint : Track;
        Display.Show(_frame, _mono);
        Bus.Show(_frame);
        Inspect(_inspect);
        Status();
    }

    private void Inspect(int id)
    {
        _inspect = id;
        bool show = id is >= 0 and < SnakeDrawing.Pixels;
        bool result = Finished && !show;
        ColorLegend.Visibility = show || _mono || result ? Visibility.Collapsed : Visibility.Visible;
        LampInfo.Visibility = show || _mono && !result ? Visibility.Visible : Visibility.Collapsed;
        ResultBanner.Visibility = result ? Visibility.Visible : Visibility.Collapsed;
        if (result)
        {
            ResultBanner.Background = _frame.Won ? GreenPlate : DarkRed;
            ResultText.Foreground = _frame.Won ? Mint : Error;
            ResultText.Text = (_frame.Won ? "挑战成功" : "本局结束") + $"    ·    {_frame.Score} 分    ·    {_frame.Move} 步";
        }
        if (show)
        {
            int value = (int)((_frame.Lamps >> id) & BigInteger.One);
            LampInfo.Text = $"X {id % SnakeDrawing.Side}   ·   Y {id / SnakeDrawing.Side}     led[{id}] = {value}";
            LampInfo.FontFamily = (FontFamily)FindResource("Digits");
            LampInfo.Foreground = value != 0 ? (_mono ? Amber : Mint) : Dim;
        }
        else if (_mono)
        {
            LampInfo.Text = "单色显示   ·   256 位灯屏输出";
            LampInfo.FontFamily = FontFamily;
            LampInfo.Foreground = Amber;
        }
    }

    private void PlayClick(object sender, RoutedEventArgs e) { Focus(); Toggle(); }
    private void RestartClick(object sender, RoutedEventArgs e) { Focus(); Restart(); }
    private void StepClick(object sender, RoutedEventArgs e) { Focus(); SingleStep(); }
    private void ProgramClick(object sender, RoutedEventArgs e)
    {
        Pause();
        FirmwareRequested?.Invoke();
    }
    private void ScreenClick(object sender, MouseButtonEventArgs e) => Focus();
    private void ColorClick(object sender, RoutedEventArgs e)
    {
        Focus();
        _mono = sender == MonoMode;
        SetChoices();
        Display.Show(_frame, _mono);
        Inspect(_inspect);
    }
    private void DirectionClick(object sender, RoutedEventArgs e)
    {
        Focus();
        QueueInput(Enum.Parse<SnakeDirection>((string)((Button)sender).Tag));
    }
    private void SpeedClick(object sender, RoutedEventArgs e)
    {
        Focus();
        _speed = int.Parse((string)((Button)sender).Tag, CultureInfo.InvariantCulture);
        _clock.Interval = TimeSpan.FromMilliseconds(Milliseconds[_speed]);
        SetChoices();
    }
    private void ConfigClick(object sender, RoutedEventArgs e)
    {
        Focus();
        if (sender == Wrap || sender == Walls) _nextWrap = sender == Wrap;
        if (sender == SeedA || sender == SeedB) _nextSeed = sender == SeedB;
        if (Pending && !_clock.IsEnabled && !_paused && _frame.Move == 0) Restart();
        else { SetChoices(); Status(); }
    }

    private void KeyInput(object sender, KeyEventArgs e)
    {
        if (_disposed || e.Handled || Keyboard.Modifiers != ModifierKeys.None) return;
        if (e.Key is not (Key.Left or Key.Right or Key.Up or Key.Down or Key.W or Key.A or Key.S or Key.D
                       or Key.Space or Key.N or Key.R or Key.Escape)) return;
        e.Handled = true;
        if (e.IsRepeat) return;
        switch (e.Key)
        {
            case Key.W: case Key.Up: QueueInput(SnakeDirection.Up); break;
            case Key.A: case Key.Left: QueueInput(SnakeDirection.Left); break;
            case Key.S: case Key.Down: QueueInput(SnakeDirection.Down); break;
            case Key.D: case Key.Right: QueueInput(SnakeDirection.Right); break;
            case Key.Space: Toggle(); break;
            case Key.N: SingleStep(); break;
            case Key.R: Restart(); break;
            case Key.Escape: Pause(); break;
        }
    }

    private void Mounted(object sender, RoutedEventArgs e)
    {
        if (_disposed) return;
        Unhook();
        _owner = Window.GetWindow(this);
        if (_owner != null)
        {
            _owner.Deactivated += LoseWindow;
            _owner.StateChanged += WindowStateChanged;
        }
        if (IsVisible) Focus();
    }
    private void Unmounted(object sender, RoutedEventArgs e)
    {
        Pause();
        Unhook();
    }
    private void LoseWindow(object? sender, EventArgs e) => Pause();
    private void WindowStateChanged(object? sender, EventArgs e)
    {
        if (_owner?.WindowState == WindowState.Minimized) Pause();
    }
    private void Unhook()
    {
        if (_owner == null) return;
        _owner.Deactivated -= LoseWindow;
        _owner.StateChanged -= WindowStateChanged;
        _owner = null;
    }
    private void KeyboardLeft(object sender, KeyboardFocusChangedEventArgs e)
    {
        if (e.NewFocus is DependencyObject child && (child == this || IsAncestorOf(child))) return;
        Pause();
    }
    private void VisibilityChanged(object sender, DependencyPropertyChangedEventArgs e)
    {
        if (_disposed) return;
        if (!IsVisible || !IsEnabled) Pause();
        else if (IsLoaded) Focus();
    }
    private void ViewportChanged(object sender, SizeChangedEventArgs e)
    {
        double w = e.NewSize.Width, h = e.NewSize.Height;
        bool slim = w < 920, shorter = h < 692;
        Surface.Margin = new Thickness(slim ? 11 : 18, shorter ? 10 : 16, slim ? 11 : 18, shorter ? 10 : 16);
        Gutter.Width = new GridLength(slim ? 12 : 18);
        // The playfield is always square. Give a short display less horizontal
        // space and leave enough width for keyboard and bus information.
        double available = Math.Max(1, Math.Min(1420, w - (slim ? 22 : 36)) - Gutter.Width.Value);
        double target = Math.Min(available * .565, Math.Max(available * .44, h - 50));
        double consoleWidth = slim ? 386 : 440;
        double left = Math.Min(target, Math.Max(286, available - consoleWidth));
        ScreenWidth.Width = new GridLength(left);
        Resolution.Visibility = left < 299 ? Visibility.Collapsed : Visibility.Visible;
        GamePanel.Padding = new Thickness(slim ? 12 : 19, shorter ? 11 : 15, slim ? 12 : 19, shorter ? 9 : 14);
        CpuPanel.Padding = new Thickness(slim ? 12 : 19, shorter ? 9 : 13, slim ? 12 : 19, shorter ? 10 : 14);
        GamePanel.Margin = new Thickness(0, 0, 0, shorter ? 10 : 14);
        BrandBar.Margin = new Thickness(0, 0, 0, shorter ? 8 : 15);
        Pad.Margin = new Thickness(0, 0, slim ? 10 : 24, 0);
        Rule.Margin = shorter ? new Thickness(0, 9, 0, 7) : new Thickness(0, 14, 0, 11);
        GameTitle.FontSize = shorter ? 23 : 27;
        SignalLine.FontSize = slim ? 11.5 : 12;
    }

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        _clock.Stop();
        _clock.Tick -= Tick;
        Unhook();
        _turns.Clear();
        Display.Inspected -= Inspect;
        FirmwareRequested = null;
    }
}
