using System;
using System.Globalization;
using System.Linq;
using System.Numerics;
using System.Text;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;

namespace MineChip.Desktop.Views;

// Pure display primitives. The only source of on/off data is the actual
// 256-bit display bus, including when the CPU is between two food positions.
internal static class SnakeDrawing
{
    internal const int Side = 16;
    internal const int Pixels = Side * Side;

    internal static string Hex(BigInteger value)
    {
        // BigInteger's built-in X format prepends a sign nibble when bit 255 is high.
        // This vector is unsigned and has exactly four hexadecimal digits per row.
        if (value.Sign < 0 || value.GetBitLength() > Pixels)
            throw new ArgumentOutOfRangeException(nameof(value), "灯屏输出必须为 256 位无符号数。");
        return Convert.ToHexString(value.ToByteArray(isUnsigned: true, isBigEndian: true)).PadLeft(Pixels / 4, '0');
    }

    internal static readonly Typeface Mono = new(new FontFamily("Cascadia Mono, Consolas, Microsoft YaHei UI"),
        FontStyles.Normal, FontWeights.Normal, FontStretches.Normal);

    internal static SolidColorBrush Ink(uint color, byte alpha = 255)
    {
        var value = new SolidColorBrush(Color.FromArgb(alpha, (byte)(color >> 16), (byte)(color >> 8), (byte)color));
        value.Freeze();
        return value;
    }

    internal static Pen Line(uint color, double thickness, byte alpha = 255)
    {
        var pen = new Pen(Ink(color, alpha), thickness);
        pen.Freeze();
        return pen;
    }

    internal static FormattedText Label(string value, double size, Brush ink, double density)
    {
        return new FormattedText(value, CultureInfo.InvariantCulture, FlowDirection.LeftToRight, Mono, size,
            ink, density);
    }

    internal static void Print(DrawingContext dc, FormattedText text, double x, double y, bool centre = false)
    {
        dc.DrawText(text, new Point(Math.Round(x - (centre ? text.Width * .5 : 0)), Math.Round(y - text.Height * .5)));
    }
}

public sealed class SnakeWorkbenchLamps : FrameworkElement
{
    internal event Action<int>? Inspected;
    private static readonly Brush BackgroundInk = SnakeDrawing.Ink(0x0A0F12);
    private static readonly Brush Quiet = SnakeDrawing.Ink(0x81929E);
    private static readonly Brush Live = SnakeDrawing.Ink(0xA3E9CC);
    private static readonly Brush Dark = SnakeDrawing.Ink(0x17342D);
    private static readonly Brush Orange = SnakeDrawing.Ink(0xFFBB73);
    private static readonly Pen Bezel = SnakeDrawing.Line(0x34414A, 1);
    private static readonly Pen CellCursor = SnakeDrawing.Line(0xC1E5F4, 1.3);
    private static readonly Pen TopRim = SnakeDrawing.Line(0xF0F6FA, .7, 36);
    private static readonly Pen Horizontal = SnakeDrawing.Line(0x37434B, 1, 156);
    private static readonly Brush Notch = SnakeDrawing.Ink(0xE2FDFF, 10);
    private static readonly Brush Off = Fill(0x232D35, 0x1D252C);
    private static readonly Brush[] Colors =
        [Fill(0x93FFD2, 0x35CB91), Fill(0xEAFFB7, 0xADFA77), Fill(0xFFB980, 0xFF684A), Fill(0xFFE4A7, 0xFFAD51)];
    private static readonly Brush[] Halos =
        [Glow(0x58DFA9), Glow(0xC6FF87), Glow(0xFF7550), Glow(0xFFA53E)];
    private static readonly Brush Pane = SnakeDrawing.Ink(0xFFFDE7, 65);
    private static readonly Pen LitRim = SnakeDrawing.Line(0xFFFCE2, .95, 179);
    private static readonly Brush Cut = SnakeDrawing.Ink(0x0E4031, 32);
    private static readonly Brush Leaf = SnakeDrawing.Ink(0x9B512C);
    private SnakeFrame? _frame;
    private bool _mono, _lastMono;
    private DrawingGroup? _base;
    private Size _size;
    private double _cell, _x, _y, _dpi;
    private int _pointed = -1;
    // Cache one text run per row, rather than reserving 65,536 possible values.
    private readonly FormattedText?[] _rows = new FormattedText[SnakeDrawing.Side];
    private readonly int[] _lastBits = new int[SnakeDrawing.Side];

    private static LinearGradientBrush Fill(uint top, uint bottom)
    {
        var b = new LinearGradientBrush(SnakeDrawing.Ink(top).Color, SnakeDrawing.Ink(bottom).Color, 90);
        b.Freeze();
        return b;
    }
    private static RadialGradientBrush Glow(uint rgb)
    {
        var glow = new RadialGradientBrush(SnakeDrawing.Ink(rgb, 106).Color, SnakeDrawing.Ink(rgb, 0).Color);
        glow.Freeze();
        return glow;
    }

    internal void Show(SnakeFrame frame, bool mono)
    {
        _frame = frame;
        _mono = mono;
        InvalidateVisual();
    }

    private void RedrawBoard(double dpi)
    {
        _size = RenderSize;
        _dpi = dpi;
        _lastMono = _mono;
        Array.Clear(_rows);
        double w = _size.Width, h = _size.Height;
        _cell = Math.Floor(Math.Min(w - 84, h - 34) / SnakeDrawing.Side);
        double side = _cell * SnakeDrawing.Side;
        _x = Math.Round((w - side) * .5 - 6);
        _y = Math.Round((h - side) * .5 + 9);
        var g = new DrawingGroup();
        using (var dc = g.Open())
        {
            dc.DrawRectangle(Brushes.Transparent, null, new Rect(_size));
            dc.DrawRoundedRectangle(BackgroundInk, Bezel, new Rect(_x - 5.5, _y - 5.5, side + 11, side + 11), 7, 7);
            double font = Math.Clamp(_cell * .48, 9.5, 12);
            double headerY = _y - 17;
            void Title(string value, double x, double y) =>
                SnakeDrawing.Print(dc, SnakeDrawing.Label(value, font, Quiet, dpi), x, y, true);
            Title("Y", _x - 22, headerY);
            Title("HEX", _x + side + 26, headerY);
            for (int x = 0; x < SnakeDrawing.Side; x++)
                if (_cell >= 14 || x % 2 == 0)
                    Title(x.ToString(CultureInfo.InvariantCulture), _x + (x + .5) * _cell, headerY);
            for (int y = 0; y < SnakeDrawing.Side; y++)
            {
                double mid = _y + (y + .5) * _cell;
                Title(y.ToString("D2"), _x - 22, mid);
                if (y > 0 && y % 4 == 0)
                {
                    dc.DrawLine(Horizontal, new Point(_x - 29, mid - .5 * _cell), new Point(_x - 10, mid - .5 * _cell));
                    dc.DrawLine(Horizontal, new Point(_x + side + 10, mid - .5 * _cell), new Point(_x + side + 41, mid - .5 * _cell));
                }
                for (int x = 0; x < SnakeDrawing.Side; x++) DrawOff(dc, Cell(y * SnakeDrawing.Side + x));
            }
        }
        g.Freeze();
        _base = g;
    }

    private Rect Cell(int index)
    {
        int col = index % SnakeDrawing.Side, row = index / SnakeDrawing.Side;
        double pad = Math.Clamp(Math.Round(_cell * .069), 1, 3);
        double x = Math.Round(_x + _cell * col);
        double y = Math.Round(_y + _cell * row);
        return new Rect(x + pad, y + pad, Math.Round(_x + _cell * (col + 1)) - x - pad * 2,
                        Math.Round(_y + _cell * (row + 1)) - y - pad * 2);
    }

    private void DrawOff(DrawingContext dc, Rect r)
    {
        double radius = Math.Clamp(_cell * .107, 1, 5);
        dc.DrawRoundedRectangle(Off, null, r, radius, radius);
        dc.DrawLine(TopRim, new Point(r.X + radius, r.Y + .5), new Point(r.Right - radius, r.Y + .5));
        if (_cell < 19) return;
        double size = Math.Clamp(Math.Round(r.Width * .1), 2, 4);
        dc.DrawRoundedRectangle(Notch, null,
            new Rect(r.X + (r.Width - size) / 2, r.Y + (r.Height - size) / 2, size, size), .5, .5);
    }

    private void DrawOn(DrawingContext dc, Rect r, int tint, SnakeDirection direction)
    {
        double radius = Math.Clamp(_cell * .115, 1, 5);
        double mx = r.X + r.Width * .5, my = r.Y + r.Height * .5;
        dc.DrawEllipse(Halos[tint], null, new Point(mx, my), _cell * 1.07, _cell * 1.07);
        dc.DrawRoundedRectangle(Colors[tint], LitRim, r, radius, radius);
        double side = Math.Min(r.Width, r.Height);
        double inset = side * .115;
        dc.DrawRoundedRectangle(Pane, null, new Rect(r.X + inset, r.Y + inset, r.Width - 2 * inset, r.Height * .104), 1, 1);
        if (tint == 1)
        {
            // A visual orientation hint, always derived from the reported direction.
            double x = direction switch { SnakeDirection.Left => -1, SnakeDirection.Right => 1, _ => 0 };
            double y = direction switch { SnakeDirection.Up => -1, SnakeDirection.Down => 1, _ => 0 };
            double eye = Math.Max(1.5, side * .157);
            for (int i = -1; i <= 1; i += 2)
            {
                double px = mx + x * side * .174 + i * y * side * .215;
                double py = my + y * side * .174 + i * x * side * .215;
                dc.DrawRoundedRectangle(Dark, null, new Rect(px - eye * .5, py - eye * .5, eye, eye), .6, .6);
            }
        }
        else if (tint == 2)
        {
            double s = side * .165;
            dc.DrawEllipse(Leaf, null, new Point(mx + s * .7, my - s * 1.6), s * .72, s * .48);
            dc.DrawEllipse(Pane, null, new Point(mx - side * .19, my - side * .01), s * .68, s * .72);
        }
        else
        {
            double gap = Math.Max(.75, side * .058);
            dc.DrawRectangle(Cut, null, new Rect(mx - gap * .5, r.Y + inset, gap, r.Height - 2 * inset));
            dc.DrawRectangle(Cut, null, new Rect(r.X + inset, my - gap * .5, r.Width - 2 * inset, gap));
        }
    }

    protected override void OnRender(DrawingContext dc)
    {
        if (_frame is not { } f || ActualWidth < 196 || ActualHeight < 170) return;
        double dpi = VisualTreeHelper.GetDpi(this).PixelsPerDip;
        if (_base == null || _size != RenderSize || _lastMono != _mono || _dpi != dpi) RedrawBoard(dpi);
        dc.DrawDrawing(_base);
        for (int row = 0; row < SnakeDrawing.Side; row++)
        {
            int bits = (int)((f.Lamps >> (row * SnakeDrawing.Side)) & ushort.MaxValue);
            if (_rows[row] == null || bits != _lastBits[row])
            {
                _lastBits[row] = bits;
                _rows[row] = SnakeDrawing.Label(bits.ToString("X4", CultureInfo.InvariantCulture),
                    Math.Clamp(_cell * .48, 9.5, 12), bits == 0 ? Quiet : _mono ? Orange : Live, dpi);
            }
            SnakeDrawing.Print(dc, _rows[row]!, _x + SnakeDrawing.Side * _cell + 26,
                _y + (row + .5) * _cell, true);
            if (bits == 0) continue;
            for (int x = 0; x < SnakeDrawing.Side; x++)
            {
                if ((bits & (1 << x)) == 0) continue;
                int index = row * SnakeDrawing.Side + x;
                int tint = _mono ? 3 : index == f.Head ? 1 : index == f.Food ? 2 : 0;
                DrawOn(dc, Cell(index), tint, f.Direction);
            }
        }
        if (_pointed >= 0) dc.DrawRoundedRectangle(null, CellCursor, Cell(_pointed), 3, 3);
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        base.OnMouseMove(e);
        if (_cell <= 0) return;
        var p = e.GetPosition(this);
        int x = (int)Math.Floor((p.X - _x) / _cell);
        int y = (int)Math.Floor((p.Y - _y) / _cell);
        int id = x is >= 0 and < SnakeDrawing.Side && y is >= 0 and < SnakeDrawing.Side ? y * SnakeDrawing.Side + x : -1;
        if (_pointed == id) return;
        _pointed = id;
        Inspected?.Invoke(id);
        InvalidateVisual();
    }
    protected override void OnMouseLeave(MouseEventArgs e)
    {
        base.OnMouseLeave(e);
        if (_pointed < 0) return;
        _pointed = -1;
        Inspected?.Invoke(-1);
        InvalidateVisual();
    }
}

public sealed class SnakeWorkbenchBus : FrameworkElement
{
    private static readonly Brush Muted = SnakeDrawing.Ink(0x9DAAB5), Bright = SnakeDrawing.Ink(0xE6EDF2),
        Read = SnakeDrawing.Ink(0x7FE6BC), Write = SnakeDrawing.Ink(0xFFBB73);
    private static readonly Pen Rule = SnakeDrawing.Line(0x2A333B, 1);
    private SnakeFrame? _frame;
    private readonly StringBuilder _hint = new();
    private string _lamps = "";

    internal static string Pc(int address) => address < 0 ? "—" : "0x" + address.ToString("X2");
    private static string Register(int address) => address switch
    {
        0x100 => "蛇头",
        0x104 => "方向增量",
        0x108 => "新蛇头",
        0x10c => "开局",
        _ => "—"
    };

    internal void Show(SnakeFrame frame)
    {
        _frame = frame;
        _lamps = SnakeDrawing.Hex(frame.Lamps);
        _hint.Clear();
        _hint.AppendLine($"灯屏输出 0x{_lamps}");
        foreach (var tx in frame.Transactions)
        {
            _hint.Append($"#{tx.Edge}  ");
            if (tx.Pc >= 0) _hint.Append($"PC {Pc(tx.Pc)}  ");
            _hint.AppendLine($"{(tx.Write ? "写" : "读")}  {Register(tx.Address)}  0x{tx.Address:X3}  0x{tx.Data:X8}");
        }
        ToolTip = _hint.ToString().TrimEnd();
        InvalidateVisual();
    }

    protected override void OnRender(DrawingContext dc)
    {
        if (_frame is not { } f || ActualWidth < 220 || ActualHeight < 35) return;
        dc.DrawRectangle(Brushes.Transparent, null, new Rect(RenderSize));
        double w = ActualWidth, h = ActualHeight;
        double dpi = VisualTreeHelper.GetDpi(this).PixelsPerDip;
        bool wide = w >= 435;
        double font = wide ? 12.5 : 11.5;
        bool hasPc = f.Transactions.Any(tx => tx.Pc >= 0);
        bool hasName = wide || !hasPc;
        double[] x = !hasPc ? [0, 0, w * .18, w * .34, w * .52, w - (wide ? 85 : 78)] :
            wide ? [0, w * .145, w * .276, w * .405, w * .565, w - 85] : [0, w * .168, w * .32, w * .456, 0, w - 78];
        void Print(int column, double y, string label, Brush ink, bool title = false)
        {
            var t = SnakeDrawing.Label(label, title ? 11.4 : font, ink, dpi);
            int next = !hasPc && column == 0 ? 2 : !hasName && column == 3 ? 5 : column + 1;
            double available = column == 5 ? w - x[5] : x[next] - x[column] - 5;
            t.MaxTextWidth = Math.Max(5, available);
            t.MaxLineCount = 1;
            t.Trimming = TextTrimming.CharacterEllipsis;
            SnakeDrawing.Print(dc, t, x[column], y);
        }
        // Keep the ROM/PPU address map visibly separate from observed bus
        // activity. In particular, the ready screen does not invent any reads.
        bool footer = h >= 148 && w >= 332;
        bool coordinates = h >= 188 && w >= 346;
        if (footer)
        {
            double split = h - (coordinates ? 80 : 52);
            dc.DrawLine(Rule, new Point(0, split), new Point(w, split));
            if (coordinates)
            {
                static string TextXY(int index) => index is >= 0 and < SnakeDrawing.Pixels ? $"({index % SnakeDrawing.Side}, {index / SnakeDrawing.Side})" : "—";
                SnakeDrawing.Print(dc, SnakeDrawing.Label("蛇头  " + TextXY(f.Head), 12, Read, dpi), 0, split + 16);
                SnakeDrawing.Print(dc, SnakeDrawing.Label("果实  " + TextXY(f.Food), 12, Write, dpi), w * .47, split + 16);
            }
            for (int part = 0; part < 2; part++)
            {
                var hex = SnakeDrawing.Label("0x" + _lamps.Substring(part * 32, 32), font, Bright, dpi);
                double y = h - 12 - (1 - part) * 21;
                string range = part == 0 ? "灯 255..128" : "灯 127..0";
                SnakeDrawing.Print(dc, SnakeDrawing.Label(range, 11.5, Muted, dpi), 0, y);
                SnakeDrawing.Print(dc, hex, w - hex.Width - 1, y);
            }
            h = split - 7;
        }
        if (f.Transactions.Count == 0)
        {
            SnakeDrawing.Print(dc, SnakeDrawing.Label("MMIO 地址表", 12, Muted, dpi), 0, 11);
            var status = SnakeDrawing.Label("等待总线应答", 11.5, Muted, dpi);
            SnakeDrawing.Print(dc, status, w - status.Width - 1, 11);
            double step = Math.Min(31, (h - 20) * .5);
            for (int i = 0; i < 4; i++)
            {
                int addr = 0x100 + 4 * i;
                double u = (i % 2) * w * .5, v = 23 + step * (.5 + i / 2);
                SnakeDrawing.Print(dc, SnakeDrawing.Label(i < 2 ? "读" : "写", font, i < 2 ? Read : Write, dpi), u, v);
                SnakeDrawing.Print(dc, SnakeDrawing.Label($"0x{addr:X3}", font, Bright, dpi), u + 25, v);
                SnakeDrawing.Print(dc, SnakeDrawing.Label(Register(addr), font, Muted, dpi), u + 80, v);
            }
            return;
        }
        string[] titles = ["上升沿", "PC", "操作", "地址", "寄存器", "数据"];
        for (int i = 0; i < titles.Length; i++)
            if ((hasPc || i != 1) && (hasName || i != 4)) Print(i, 10, titles[i], Muted, true);
        int capacity = Math.Clamp((int)((h - 21) / 21), 1, 8);
        int first = Math.Max(0, f.Transactions.Count - capacity);
        int count = f.Transactions.Count - first;
        double pitch = Math.Min(31, (h - 20) / count);
        for (int i = 0; i < count; i++)
        {
            var tx = f.Transactions[first + i];
            double y = 22 + pitch * (i + .5);
            var accent = tx.Write ? Write : Read;
            Print(0, y, tx.Edge.ToString(CultureInfo.InvariantCulture), Muted);
            if (hasPc) Print(1, y, Pc(tx.Pc), Bright);
            Print(2, y, tx.Write ? "写入" : "读取", accent);
            Print(3, y, $"0x{tx.Address:X3}", Bright);
            if (hasName) Print(4, y, Register(tx.Address), Muted);
            Print(5, y, $"0x{tx.Data:X8}", accent);
        }
    }
}
