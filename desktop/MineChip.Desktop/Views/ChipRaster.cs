using System;
using System.Collections.Generic;
using System.IO;
using System.Text.Json;
using System.Threading;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace MineChip.Desktop.Views;

// The desktop reads the native coordinate table directly. Keep the block array
// compact: a full Vex board shares a few material strings and ~13k owner names.
internal sealed class ChipScene
{
    internal enum Group : byte { All, Wire, Gate, State, Clock, Memory, Port }
    internal enum Shape : byte
    {
        Cube, Glass, Slab, Torch, WallTorch, Repeater, Comparator, Wire,
        Lever, Observer, Lamp, Bulb, Wall, Composter, Trapdoor, RedstoneBlock
    }
    internal readonly record struct Block(int X, int Y, int Z, int Owner,
                                            ushort State, byte Role, Group Function);
    internal readonly record struct Material(string State, string Name, Shape Shape, byte Facing,
                                               uint Tint, bool Lit, byte Variant);

    internal static readonly string[] GroupNames = ["全部", "布线", "门电路", "寄存器", "时钟", "存储", "端口"];
    internal static readonly uint[] GroupColors =
        [0xD6DFE8, 0x54C3D6, 0xFF9D64, 0xBF98FF, 0xFF676F, 0xF0C466, 0x8CE5AC];

    internal readonly List<Block> Blocks = new();
    internal readonly List<Material> Materials = new();
    internal readonly List<string> Owners = [""];
    internal readonly List<string> Roles = [""];
    internal readonly Dictionary<(int, int, int), string> Pins = new();
    internal readonly HashSet<string> Nets = new(StringComparer.Ordinal);
    internal readonly HashSet<(int X, int Z)> Chunks = new();
    internal readonly HashSet<int> Layers = new();
    internal readonly int[] Counts = new int[GroupNames.Length];
    internal int MinX = int.MaxValue, MinY = int.MaxValue, MinZ = int.MaxValue;
    internal int MaxX = int.MinValue, MaxY = int.MinValue, MaxZ = int.MinValue;
    internal int SpanX => MaxX - MinX + 1;
    internal int SpanY => MaxY - MinY + 1;
    internal int SpanZ => MaxZ - MinZ + 1;

    private sealed class Strings(List<string> items, int limit)
    {
        private readonly Dictionary<ulong, int> _lookup = new();

        internal int Index(ref Utf8JsonReader reader)
        {
            if (reader.ValueSpan.Length > 4096) throw new InvalidDataException("版图中的名称超长。");
            // Verify the exact string on a hash hit, including escaped JSON.
            ulong hash = 14695981039346656037UL;
            foreach (byte b in reader.ValueSpan)
                hash = unchecked((hash ^ b) * 1099511628211UL);
            while (_lookup.TryGetValue(hash, out int id))
            {
                if (reader.ValueTextEquals(items[id])) return id;
                hash = unchecked(hash + 1);
            }
            int next = items.Count;
            if (next >= limit) throw new InvalidDataException("版图中的命名类型过多。");
            _lookup.Add(hash, next);
            items.Add(reader.GetString()!);
            return next;
        }
    }

    private enum Field { Other, Blocks, Inputs, Outputs, Oscillator, Levers, Nets }

    // A chunk can end in the middle of a coordinate tuple. Reader state carries
    // the JSON nesting while this object carries only the current tuple.
    private sealed class Decoder
    {
        internal readonly ChipScene Scene = new();
        private readonly Strings _owners, _roles, _states;
        private readonly List<string> _stateNames = new();
        private Field _field;
        private bool _hasTable;
        private string _name = "";
        private int _x, _y, _z, _owner, _state, _role, _column, _pinIndex;

        internal Decoder(long length)
        {
            _owners = new Strings(Scene.Owners, 1_000_000);
            _roles = new Strings(Scene.Roles, 256);
            _states = new Strings(_stateNames, 65536);
            Scene.Blocks.Capacity = (int)Math.Min(600_000, length / 80);
        }

        internal void Decode(ref Utf8JsonReader r)
        {
            while (r.Read())
            {
                int depth = r.CurrentDepth;
                var kind = r.TokenType;
                if (depth == 1 && kind == JsonTokenType.PropertyName)
                {
                    _field = r.ValueTextEquals("blocks"u8) ? Field.Blocks :
                             r.ValueTextEquals("inputs"u8) ? Field.Inputs :
                             r.ValueTextEquals("outputs"u8) ? Field.Outputs :
                             r.ValueTextEquals("nets"u8) ? Field.Nets :
                             r.ValueTextEquals("oscillator"u8) ? Field.Oscillator :
                             r.ValueTextEquals("levers"u8) ? Field.Levers : Field.Other;
                    if (_field == Field.Blocks)
                    {
                        if (_hasTable) throw new InvalidDataException("版图中包含重复的方块表。");
                        _hasTable = true;
                    }
                    _name = "";
                    _pinIndex = 0;
                    continue;
                }
                if (_field == Field.Other) continue;
                if (_field == Field.Nets)
                {
                    if (depth == 3 && kind == JsonTokenType.PropertyName)
                        _name = r.ValueTextEquals("name"u8) ? "name" : "";
                    else if (depth == 3 && kind == JsonTokenType.String && _name == "name" &&
                             r.ValueSpan.Length <= 4096 && Scene.Nets.Count < 1_000_000)
                        Scene.Nets.Add(r.GetString()!);
                    continue;
                }
                bool block = _field == Field.Blocks;
                if (depth == 1 && block && kind != JsonTokenType.StartArray && kind != JsonTokenType.EndArray)
                    throw new InvalidDataException("方块坐标表格式错误。");
                if (depth == 2)
                {
                    if (kind == JsonTokenType.StartArray)
                    {
                        _column = _owner = _role = 0;
                        _state = -1;
                    }
                    else if (kind == JsonTokenType.EndArray)
                    {
                        if (block) AddBlock();
                        else if (_column == 3) AddPin();
                    }
                    else if (block) throw new InvalidDataException("方块坐标行不完整。");
                    else if (kind == JsonTokenType.PropertyName)
                        _name = r.GetString()!;
                    continue;
                }
                if (depth != 3) continue;
                if (!block && _field == Field.Oscillator && _name != "run") continue;
                if (!block && kind != JsonTokenType.Number) { _column = 4; continue; }
                if (_column < 3)
                {
                    if (kind != JsonTokenType.Number || !r.TryGetInt32(out int n)
                        || n is < -30_000_000 or > 30_000_000)
                        throw new InvalidDataException("方块坐标无效。");
                    if (_column == 0) _x = n;
                    else if (_column == 1) _y = n;
                    else _z = n;
                }
                else if (block && kind == JsonTokenType.String)
                {
                    if (_column == 3)
                    {
                        _state = _states.Index(ref r);
                        if (_state == Scene.Materials.Count)
                            Scene.Materials.Add(ParseMaterial(_stateNames[_state]));
                    }
                    else if (_column == 4 && !r.ValueSpan.IsEmpty) _owner = _owners.Index(ref r);
                    else if (_column == 5) _role = _roles.Index(ref r);
                }
                _column++;
            }
        }

        private void AddPin()
        {
            string label = _field switch
            {
                Field.Oscillator => "RUN",
                Field.Outputs => "输出 " + (_name.Length > 0 ? _name : $"d[{_pinIndex}]"),
                _ => "输入 " + (_name.Length > 0 ? _name : $"a[{_pinIndex}]")
            };
            Scene.Pins[(_x, _y, _z)] = label;
            _pinIndex++;
        }

        private void AddBlock()
        {
            if (_state < 0 || _column < 4)
                throw new InvalidDataException("方块行需要坐标和材质。");
            var s = Scene;
            if (s.Blocks.Count >= 4_000_000)
                throw new InvalidDataException("单个视图最多载入四百万个方块。");
            Group group = Assign(s.Roles[_role], s.Owners[_owner], s.Materials[_state]);
            s.Blocks.Add(new(_x, _y, _z, _owner, (ushort)_state, (byte)_role, group));
            s.Counts[(int)group]++;
            // Bounded suggestion lists. Exact queries still scan all blocks.
            if (s.Chunks.Count < 65536) s.Chunks.Add((_x >> 4, _z >> 4));
            if (s.Layers.Count < 65536) s.Layers.Add(_y);
            s.MinX = Math.Min(s.MinX, _x); s.MaxX = Math.Max(s.MaxX, _x);
            s.MinY = Math.Min(s.MinY, _y); s.MaxY = Math.Max(s.MaxY, _y);
            s.MinZ = Math.Min(s.MinZ, _z); s.MaxZ = Math.Max(s.MaxZ, _z);
        }
    }

    internal static ChipScene Load(string path, CancellationToken token)
    {
        using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read,
                                          65536, FileOptions.SequentialScan);
        var decoder = new Decoder(stream.Length);
        var state = new JsonReaderState();
        byte[] buffer = new byte[131072];
        int previous = 0;
        while (true)
        {
            token.ThrowIfCancellationRequested();
            int n = stream.Read(buffer, previous, buffer.Length - previous);
            var span = buffer.AsSpan(0, previous + n);
            if (stream.Position == n && span.StartsWith("\uFEFF"u8)) span = span[3..];
            var reader = new Utf8JsonReader(span, n == 0, state);
            decoder.Decode(ref reader);
            state = reader.CurrentState;
            if (n == 0) break;
            var extra = span[(int)reader.BytesConsumed..];
            previous = extra.Length;
            if (previous == buffer.Length)
                throw new InvalidDataException("版图内的单个字段过长。");
            extra.CopyTo(buffer);
        }
        var scene = decoder.Scene;
        if (scene.Blocks.Count == 0) throw new InvalidDataException("版图中没有可显示的方块。");
        scene.SetDustContacts(token);
        return scene;
    }

    // Older powder layouts omit directional block properties. Draw contact
    // only to a touching dust cell or a facing component in the same plane.
    // This is a display variant. The source state, owner and role stay intact.
    private void SetDustContacts(CancellationToken token)
    {
        if (!Materials.Exists(m => m.Shape == Shape.Wire && !m.State.Contains('['))) return;
        var contacts = new Dictionary<(int, int, int), ushort>();
        for (int i = 0; i < Blocks.Count; i++)
        {
            if ((i & 2047) == 0) token.ThrowIfCancellationRequested();
            var b = Blocks[i];
            if (Materials[b.State].Shape is not (Shape.Wire or Shape.Repeater or Shape.Comparator or
                Shape.Lever or Shape.Torch or Shape.WallTorch or Shape.RedstoneBlock)) continue;
            // Keep auxiliary indexing bounded even on large imported worlds.
            if (contacts.Count >= 262144) return;
            contacts[(b.X, b.Y, b.Z)] = b.State;
        }
        var variants = new Dictionary<(ushort, byte), ushort>();
        (int X, int Z)[] offsets = [(0, -1), (1, 0), (0, 1), (-1, 0)];
        for (int i = 0; i < Blocks.Count; i++)
        {
            if ((i & 2047) == 0) token.ThrowIfCancellationRequested();
            var b = Blocks[i];
            var m = Materials[b.State];
            if (m.Shape != Shape.Wire || m.State.Contains('[')) continue;
            byte mask = 0;
            for (int j = 0; j < offsets.Length; j++)
            {
                var (dx, dz) = offsets[j];
                if (!contacts.TryGetValue((b.X + dx, b.Y, b.Z + dz), out ushort other)) continue;
                var n = Materials[other];
                if (n.Shape is Shape.Repeater or Shape.Comparator && (n.Facing & 1) != (j & 1)) continue;
                if (n.Shape == Shape.Wire && n.State.Contains('[') && (n.Variant & (1 << (j ^ 2))) == 0) continue;
                mask |= (byte)(1 << j);
            }
            if (mask == 0) continue;
            if (!variants.TryGetValue((b.State, mask), out ushort id))
            {
                if (Materials.Count >= 65536) continue;
                id = (ushort)Materials.Count;
                Materials.Add(m with { Variant = mask });
                variants.Add((b.State, mask), id);
            }
            Blocks[i] = b with { State = id };
        }
    }

    private static Group Assign(string role, string owner, Material mat)
    {
        if (owner.StartsWith("ROM.", StringComparison.OrdinalIgnoreCase) ||
            owner.StartsWith("RAM.", StringComparison.OrdinalIgnoreCase) ||
            owner.StartsWith("SRAM.", StringComparison.OrdinalIgnoreCase) ||
            mat.Shape == Shape.Composter) return Group.Memory;
        if (role is "clock" or "oscillator" || owner.StartsWith("CLK.", StringComparison.Ordinal))
            return Group.Clock;
        if (role is "register" or "return" || owner.StartsWith("FF.", StringComparison.Ordinal))
            return Group.State;
        if (role is "pad_in" or "pad_out" or "input" or "output" or "pad_trim" ||
            mat.Shape is Shape.Lever or Shape.Lamp) return Group.Port;
        if (role is "gate" or "cell") return Group.Gate;
        if (role == "")
        {
            if (mat.Shape is Shape.Observer or Shape.Bulb) return Group.State;
            if (mat.Shape is Shape.Torch or Shape.WallTorch or Shape.Comparator) return Group.Gate;
            if (mat.Shape == Shape.Wire) return Group.Wire;
            if (mat.Name.StartsWith("red_", StringComparison.Ordinal)) return Group.Clock;
            if (mat.Name.StartsWith("magenta_", StringComparison.Ordinal)) return Group.State;
            if (mat.Name.StartsWith("lime_", StringComparison.Ordinal)) return Group.Port;
        }
        return Group.Wire;
    }

    private static Material ParseMaterial(string state)
    {
        string name = state.Split('[', 2)[0];
        if (name.StartsWith("minecraft:", StringComparison.Ordinal)) name = name[10..];
        Shape shape = name switch
        {
            "redstone_torch" => Shape.Torch,
            "redstone_wall_torch" => Shape.WallTorch,
            "redstone_lamp" => Shape.Lamp,
            "redstone_block" => Shape.RedstoneBlock,
            "redstone_wire" => Shape.Wire,
            "repeater" => Shape.Repeater,
            "comparator" => Shape.Comparator,
            "observer" => Shape.Observer,
            "lever" => Shape.Lever,
            "composter" => Shape.Composter,
            _ when name.Contains("glass") => Shape.Glass,
            _ when name.EndsWith("copper_bulb", StringComparison.Ordinal) => Shape.Bulb,
            _ when name.EndsWith("_wall", StringComparison.Ordinal) => Shape.Wall,
            _ when name.EndsWith("_slab", StringComparison.Ordinal) => Shape.Slab,
            _ when name.EndsWith("_trapdoor", StringComparison.Ordinal) => Shape.Trapdoor,
            _ => Shape.Cube
        };
        byte facing = state.Contains("facing=up") ? (byte)4 :
                      state.Contains("facing=down") ? (byte)5 :
                      state.Contains("facing=south") ? (byte)2 :
                      state.Contains("facing=east") ? (byte)1 :
                      state.Contains("facing=west") ? (byte)3 : (byte)0;
        bool lit = shape switch
        {
            Shape.Torch or Shape.WallTorch => !state.Contains("lit=false"),
            Shape.Lamp or Shape.Bulb => state.Contains("lit=true"),
            Shape.Wire => state.Contains("power=") && !state.Contains("power=0"),
            _ => state.Contains("powered=true")
        };
        int variant = shape switch
        {
            Shape.Repeater => state.Contains("delay=4") ? 4 : state.Contains("delay=3") ? 3 :
                              state.Contains("delay=2") ? 2 : 1,
            Shape.Comparator => state.Contains("mode=subtract") ? 1 : 0,
            Shape.Lever => state.Contains("face=floor") ? 1 : state.Contains("face=ceiling") ? 2 : 0,
            Shape.Slab => state.Contains("type=top") ? 1 : state.Contains("type=double") ? 2 : 0,
            Shape.Trapdoor => state.Contains("open=true") ? 2 : state.Contains("half=top") ? 1 : 0,
            Shape.Composter when state.IndexOf("level=", StringComparison.Ordinal) is int index &&
                index >= 0 && index + 6 < state.Length => Math.Clamp(state[index + 6] - '0', 0, 8),
            _ => 0
        };
        if (shape is Shape.Wall or Shape.Wire)
        {
            string[] sides = ["north", "east", "south", "west"];
            for (int i = 0; i < 4; i++)
                if (state.Contains(sides[i] + "=") && !state.Contains(sides[i] + "=none"))
                    variant |= 1 << i;
            if (shape == Shape.Wall && !state.Contains("up=false")) variant |= 16;
        }
        uint tint = shape switch
        {
            Shape.Torch or Shape.WallTorch => lit ? 0xff3b26u : 0x812421u,
            Shape.Repeater or Shape.Comparator => 0xe9e4da,
            Shape.Observer => 0x8493a0,
            Shape.Lamp => lit ? 0xffdf7du : 0xc4864bu,
            Shape.Lever => 0xb8b5a9,
            Shape.Wire => lit ? 0xff3325u : 0xb41e24u,
            Shape.Bulb => lit ? 0xffc762u : 0xc77747u,
            Shape.Wall => 0x666776,
            Shape.Trapdoor => 0xd4d1cb,
            Shape.Composter => 0xb38b53,
            Shape.RedstoneBlock => 0xe4392d,
            _ when name == "smooth_quartz" => 0xede7e2,
            _ when name == "polished_deepslate" => 0x606170,
            _ when name == "glass" => 0xb5e5ee,
            _ => name.Split('_')[0] switch
            {
                "cyan" => 0x269aa9,
                "blue" => 0x4d68cb,
                "light" => name.StartsWith("light_blue", StringComparison.Ordinal) ? 0x70ccf3u : 0xa6b6c3u,
                "lime" => 0x90d364,
                "green" => 0x6f9b4e,
                "yellow" => 0xffcd48,
                "orange" => 0xed8d42,
                "red" => 0xe94d52,
                "magenta" => 0xd36ace,
                "pink" => 0xf492c2,
                "black" => 0x353e4c,
                "white" => 0xe0e3db,
                "gray" => 0x6b7788,
                "purple" => 0x8856bb,
                _ => 0x8b99a5
            }
        };
        return new(state, name, shape, facing, tint, lit, (byte)variant);
    }
}

internal enum ChipSlice { Full, Cut, Layer }
internal readonly record struct ChipRegion(int MinX, int MinY, int MinZ, int MaxX, int MaxY, int MaxZ)
{
    internal static ChipRegion At(ChipScene.Block b) => new(b.X, b.Y, b.Z, b.X, b.Y, b.Z);
    internal ChipRegion Include(ChipScene.Block b) =>
        new(Math.Min(MinX, b.X), Math.Min(MinY, b.Y), Math.Min(MinZ, b.Z),
            Math.Max(MaxX, b.X), Math.Max(MaxY, b.Y), Math.Max(MaxZ, b.Z));
}
internal readonly record struct ChipView(double Yaw, double Pitch, double Zoom, double PanX, double PanY,
                                          int Level, ChipSlice Slice, ChipScene.Group Filter,
                                          bool Materials, int Selected, bool OnlyOwner, int Focus = -1,
                                          bool Glass = true, ChipRegion? Region = null, (int X, int Z)? Chunk = null,
                                          byte[]? Highlight = null, bool PathMode = false);

internal sealed record ChipFrame(BitmapSource Bitmap, int[] Hits, int Visible, int Width, int Height,
                                 double Unit, double TargetX, double TargetY,
                                 double TargetHalfWidth = 0, double TargetHalfHeight = 0)
{
    internal int Pick(double u, double v)
    {
        int x = (int)(u * Width), y = (int)(v * Height);
        for (int radius = 0; radius <= 3; radius++)
        {
            for (int j = Math.Max(0, y - radius); j <= Math.Min(Height - 1, y + radius); j++)
                for (int i = Math.Max(0, x - radius); i <= Math.Min(Width - 1, x + radius); i++)
                {
                    int id = Hits[j * Width + i];
                    if (id != 0) return id - 1;
                }
        }
        return -1;
    }
}

// Orthographic, software depth buffer. Projecting one sprite per distinct block
// model makes rendering proportional to the occupied pixels rather than to
// millions of individual WPF geometry objects. No event loop runs while idle.
internal static partial class ChipRaster
{
    // Preview planes are reused between drag frames. The returned picking
    // map is separate so pointer events never race the next frame.
    internal sealed class PreviewPlanes
    {
        internal uint[] Colors { get; private set; } = [];
        internal float[] Depths { get; private set; } = [];
        internal void Reserve(int count)
        {
            if (Colors.Length >= count) return;
            int size = (count + 65535) & ~65535;
            Colors = new uint[size];
            Depths = new float[size];
        }
    }

    private readonly record struct Pixel(short X, short Y, float Depth, byte Light, byte Ink);
    private readonly record struct Box(double X, double Y, double Z, double W, double H, double D,
                                        byte Ink = 0);
    private readonly record struct Axes(double Cos, double Sin, double Elevation, double Horizontal)
    {
        // The world is right-handed with +Y up and +Z south. A camera
        // north of the board, facing south, sees positive X on its left.
        public double U(double x, double z) => -Cos * x - Sin * z;
        public double V(double x, double y, double z) =>
            (Sin * x - Cos * z) * Elevation - Horizontal * y;
        public double Depth(double x, double y, double z) =>
            (Sin * x - Cos * z) * Horizontal + Elevation * y;
    }

    private static bool Interval(double point, double dir, double centre, double extent,
                                 ref double enter, ref double exit, int axis, ref int face)
    {
        double x = centre - point;
        if (Math.Abs(dir) < 1e-8) return Math.Abs(x) <= extent * .5;
        double middle = x / dir;
        double r = extent * .5 / Math.Abs(dir);
        enter = Math.Max(enter, middle - r);
        if (middle + r < exit) { exit = middle + r; face = axis; }
        return enter <= exit;
    }

    // A stamp contains the nearest face of the component at each pixel. Four
    // subpixel phases keep long rows aligned even when the view is oblique.
    private static Pixel[][] Stamp(ChipScene.Material material, Axes a, bool textures,
                                    double scale, int phases, CancellationToken token)
    {
        var frames = new Pixel[phases][];
        int side = (int)Math.Ceiling(scale * .93) + 1;
        var boxes = Geometry(material, scale < 5);
        double dx = a.Sin * a.Horizontal, dy = a.Elevation, dz = -a.Cos * a.Horizontal;
        var pixels = new List<Pixel>(Math.Min(65000, (int)(3 * scale * scale) + 10));
        for (int q = 0; q < phases; q++)
        {
            token.ThrowIfCancellationRequested();
            pixels.Clear();
            for (int oy = -side; oy <= side; oy++)
                for (int ox = -side; ox <= side; ox++)
                {
                    double u = (ox - .5 * (q & 1)) / scale, v = (oy - .5 * (q >> 1)) / scale;
                    double x = -u * a.Cos + v * a.Sin * a.Elevation;
                    double y = -v * a.Horizontal;
                    double z = -u * a.Sin - v * a.Cos * a.Elevation;
                    double best = -100;
                    byte light = 0, ink = 0;
                    foreach (var b in boxes)
                    {
                        double enter = -100, exit = 100;
                        int face = -1;
                        if (!Interval(x, dx, b.X, b.W, ref enter, ref exit, 0, ref face) ||
                            !Interval(y, dy, b.Y, b.H, ref enter, ref exit, 1, ref face) ||
                            !Interval(z, dz, b.Z, b.D, ref enter, ref exit, 2, ref face) || exit <= best) continue;
                        best = exit;
                        ink = b.Ink;
                        int shade = face switch { 1 => dy > 0 ? 255 : 135, 0 => 182, _ => 216 };
                        if (scale >= 6)
                        {
                            double ex = face == 0 ? 10 : b.W * .5 - Math.Abs(x + exit * dx - b.X);
                            double ey = face == 1 ? 10 : b.H * .5 - Math.Abs(y + exit * dy - b.Y);
                            double ez = face == 2 ? 10 : b.D * .5 - Math.Abs(z + exit * dz - b.Z);
                            double rim = Math.Min(ex, Math.Min(ey, ez)) * scale;
                            if (rim < Math.Min(scale * .0625, 1.5))
                                shade = shade * (b.Ink is Red or Hot ? 238 : 197) / 256;
                            if (textures && scale >= 9)
                                Texture(material.Shape, face, x + exit * dx, y + exit * dy, z + exit * dz,
                                        ref ink, ref shade);
                        }
                        light = (byte)shade;
                    }
                    if (light != 0) pixels.Add(new((short)ox, (short)oy, (float)best, light, ink));
                }
            if (pixels.Count == 0) pixels.Add(new(0, 0, 0, 207, 0));
            frames[q] = pixels.ToArray();
        }
        return frames;
    }

    private static uint Tint(ChipScene.Block b, ChipScene.Material m, bool materials)
    {
        if (materials) return m.Tint;
        uint color = ChipScene.GroupColors[(int)b.Function];
        if (b.Function == ChipScene.Group.Wire)
        {
            if (m.Name.StartsWith("blue_", StringComparison.Ordinal)) return 0x568CE3;
            if (m.Shape is ChipScene.Shape.Repeater or ChipScene.Shape.Comparator)
                return m.Facing is 0 or 2 ? 0x72AEF2u : 0x6CD1CFu;
        }
        if (m.Shape == ChipScene.Shape.Lamp) return m.Lit ? 0xffcc6bu : 0xa96b36u;
        if (m.Shape == ChipScene.Shape.Bulb && m.Lit) return 0xffcc6b;
        return color;
    }

    private static uint Shade(uint c, int light)
    {
        uint l = (uint)light;
        return (((c & 0xFF00FFu) * l >> 8) & 0xFF00FFu) | (((c & 0x00FF00u) * l >> 8) & 0x00FF00u);
    }

    internal static ChipFrame Render(ChipScene scene, ChipView view, int width, int height,
                                     bool preview, CancellationToken token, PreviewPlanes? planes = null)
    {
        token.ThrowIfCancellationRequested();
        double ratio = Math.Min(1, Math.Sqrt(1_350_000.0 / ((long)width * height)));
        if (preview) ratio *= .61;
        int w = Math.Max(1, (int)Math.Round(width * ratio));
        int h = Math.Max(1, (int)Math.Round(height * ratio));
        int aa = preview ? 1 : 2;
        int sw = w * aa, sh = h * aa;
        var camera = new Axes(Math.Cos(view.Yaw), Math.Sin(view.Yaw),
                              Math.Sin(view.Pitch), Math.Cos(view.Pitch));
        var region = view.Region ?? new ChipRegion(scene.MinX, scene.MinY, scene.MinZ, scene.MaxX, scene.MaxY, scene.MaxZ);
        int spanX = region.MaxX - region.MinX + 1, spanZ = region.MaxZ - region.MinZ + 1;
        int spanY = view.Slice == ChipSlice.Layer ? 1 : region.MaxY - region.MinY + 1;
        double boxW = spanX * Math.Abs(camera.Cos) + spanZ * Math.Abs(camera.Sin);
        double boxD = spanZ * Math.Abs(camera.Cos) + spanX * Math.Abs(camera.Sin);
        double boxH = spanY * camera.Horizontal + boxD * Math.Abs(camera.Elevation);
        double midX = (region.MinX + region.MaxX) * .5;
        double midY = view.Slice == ChipSlice.Layer ? view.Level : (region.MinY + region.MaxY) * .5;
        double midZ = (region.MinZ + region.MaxZ) * .5;
        double centerU = 0, centerV = 0;
        // A bounding cuboid can have four or more empty corners, especially on
        // pad breakouts. For small designs fit the occupied voxels themselves.
        // Keep this fit fixed across group changes and vertical cuts.
        if (scene.Blocks.Count <= 50000 && view.Region == null && view.Slice != ChipSlice.Layer)
        {
            double left = double.MaxValue, right = double.MinValue;
            double top = double.MaxValue, bottom = double.MinValue;
            foreach (var block in scene.Blocks)
            {
                double u = camera.U(block.X - midX, block.Z - midZ);
                double v = camera.V(block.X - midX, block.Y - midY, block.Z - midZ);
                left = Math.Min(left, u); right = Math.Max(right, u);
                top = Math.Min(top, v); bottom = Math.Max(bottom, v);
            }
            double footprint = Math.Abs(camera.Cos) + Math.Abs(camera.Sin);
            boxW = right - left + footprint;
            boxH = bottom - top + footprint * Math.Abs(camera.Elevation) + camera.Horizontal;
            centerU = (left + right) * .5;
            centerV = (top + bottom) * .5;
        }
        double scale = Math.Min(Math.Min(sw * .90 / boxW, sh * .90 / boxH) * view.Zoom, aa * ratio * 68);
        double u0 = (.5 + view.PanX) * sw, v0 = (.5 + view.PanY) * sh;
        if (view.Focus >= 0 && view.Focus < scene.Blocks.Count)
        {
            var pivot = scene.Blocks[view.Focus];
            centerU = camera.U(pivot.X - midX, pivot.Z - midZ);
            centerV = camera.V(pivot.X - midX, pivot.Y - midY, pivot.Z - midZ);
        }
        u0 -= scale * centerU;
        v0 -= scale * centerV;
        double depthRange = boxD * camera.Horizontal + spanY * Math.Abs(camera.Elevation);
        int samples = sw * sh;
        if (!preview) planes = null;
        planes?.Reserve(samples);
        var rgb = planes?.Colors ?? GC.AllocateUninitializedArray<uint>(samples);
        var depth = planes?.Depths ?? GC.AllocateUninitializedArray<float>(samples);
        Array.Fill(depth, float.NegativeInfinity, 0, samples);
        var pick = new int[samples];
        Background(rgb, sw, sh, camera, u0, v0, scale, midX, midZ,
                   view.Slice == ChipSlice.Layer ? 0 : region.MinY - midY);
        int phases = scale >= 1.5 && scale <= 15 && !preview ? 4 : 1;
        var icons = new Dictionary<(ChipScene.Shape, byte, byte, bool), Pixel[][]>();
        var stamps = new Pixel[scene.Materials.Count][][];
        int limit = (int)Math.Ceiling(scale) + 2;
        int selected = view.Selected;
        int owner = selected >= 0 && selected < scene.Blocks.Count ? scene.Blocks[selected].Owner : 0;
        double dux = -scale * camera.Cos, duz = -scale * camera.Sin;
        double dvx = scale * camera.Sin * camera.Elevation, dvy = -scale * camera.Horizontal,
               dvz = -scale * camera.Cos * camera.Elevation;
        int visible = 0;
        for (int i = 0; i < scene.Blocks.Count; i++)
        {
            if ((i & 2047) == 0) token.ThrowIfCancellationRequested();
            var b = scene.Blocks[i];
            if (view.Chunk is { } chunk && (b.X >> 4 != chunk.X || b.Z >> 4 != chunk.Z)) continue;
            if (view.Filter != ChipScene.Group.All && view.Filter != b.Function) continue;
            if (view.Slice == ChipSlice.Cut && b.Y > view.Level ||
                view.Slice == ChipSlice.Layer && b.Y != view.Level) continue;
            bool same = owner != 0 && owner == b.Owner;
            if (view.OnlyOwner && !same) continue;
            var material = scene.Materials[b.State];
            if (!view.Glass && material.Shape == ChipScene.Shape.Glass) continue;
            visible++;
            double x = b.X - midX, y = b.Y - midY, z = b.Z - midZ;
            double screenX = u0 + x * dux + z * duz, screenY = v0 + x * dvx + y * dvy + z * dvz;
            if (screenX < -limit || screenY < -limit ||
                screenX >= sw + limit || screenY >= sh + limit) continue;
            int sx, sy, phase;
            if (phases == 4)
            {
                int px = (int)Math.Round(screenX * 2), py = (int)Math.Round(screenY * 2);
                sx = px >> 1; sy = py >> 1;
                phase = (px & 1) | ((py & 1) << 1);
            }
            else { sx = (int)Math.Round(screenX); sy = (int)Math.Round(screenY); phase = 0; }
            float d = (float)camera.Depth(x, y, z);
            int brightness = (int)(234 + 42 * d / depthRange);
            uint color = Tint(b, material, view.Materials);
            if (selected == i) brightness = 255;
            else if (same && !view.OnlyOwner) brightness = Math.Min(255, brightness + 20);
            else if (selected >= 0 && !view.OnlyOwner) brightness = brightness * 145 / 256;
            bool highlighted=view.Highlight!=null&&(view.Highlight[i>>3]&(1<<(i&7)))!=0;
            if(view.Highlight!=null)
            {
                if(highlighted)
                {
                    color=view.PathMode?0x59E4F6u:material.Shape is ChipScene.Shape.Lamp or ChipScene.Shape.Bulb?0xFFF39Cu:0xFF9B3Eu;
                    brightness=255;
                }
                else if(selected!=i)brightness=brightness*(view.PathMode?66:106)/255;
            }
            if (stamps[b.State] is not { } stamp)
            {
                var key = (material.Shape, material.Facing, material.Variant,
                           material.Shape == ChipScene.Shape.Lever && material.Lit);
                if (!icons.TryGetValue(key, out stamp))
                {
                    stamp = Stamp(material, camera, view.Materials && !preview, scale, phases, token);
                    icons.Add(key, stamp);
                }
                stamps[b.State] = stamp;
            }
            foreach (var p in stamp[phase])
            {
                int a = sx + p.X, c = sy + p.Y;
                if ((uint)a >= (uint)sw || (uint)c >= (uint)sh) continue;
                // Two out of four subsamples pass through a stained pane.
                // No depth sorting, extra scene buffer or holes in its frame.
                if (p.Ink == GlassPane && ((a ^ c) & 1) != 0 && selected != i) continue;
                int index = c * sw + a;
                float distance = d + p.Depth + (highlighted&&view.PathMode?(float)(depthRange*3):0);
                if (depth[index] >= distance) continue;
                depth[index] = distance;
                pick[index] = i + 1;
                uint ink = highlighted || p.Ink == 0 ? color : Pigment(p.Ink, color, material.Lit);
                rgb[index] = Shade(ink, p.Light * brightness / 256);
            }
        }
        token.ThrowIfCancellationRequested();
        var pixels = aa == 1 ? rgb : new uint[w * h];
        var hits = aa == 1 ? pick : new int[w * h];
        if (aa == 2)
        {
            for (int y = 0; y < h; y++)
            {
                if ((y & 63) == 0) token.ThrowIfCancellationRequested();
                for (int x = 0; x < w; x++)
                {
                    int k = y * w + x, j = (y * sw + x) * 2;
                    uint a = rgb[j], b = rgb[j + 1], c = rgb[j + sw], d = rgb[j + sw + 1];
                    uint rb = (((a & 0xff00ff) + (b & 0xff00ff) + (c & 0xff00ff) + (d & 0xff00ff)) >> 2) & 0xff00ff;
                    uint g = (((a & 0xff00) + (b & 0xff00) + (c & 0xff00) + (d & 0xff00)) >> 2) & 0xff00;
                    pixels[k] = rb | g;
                    int hit = pick[j];
                    if (hit == 0) hit = pick[j + 1];
                    if (hit == 0) hit = pick[j + sw];
                    if (hit == 0) hit = pick[j + sw + 1];
                    hits[k] = hit;
                }
            }
        }
        var bmp = BitmapSource.Create(w, h, 96, 96, PixelFormats.Bgr32, null, pixels, w * 4);
        bmp.Freeze();
        double targetX = -1, targetY = -1, halfWidth = 0, halfHeight = 0;
        if (selected >= 0 && selected < scene.Blocks.Count)
        {
            var block = scene.Blocks[selected];
            // Frame a repeater's low plate or a wall lever's actual mount,
            // instead of centering a full cube around an almost empty voxel.
            double left = double.MaxValue, right = double.MinValue;
            double top = double.MaxValue, bottom = double.MinValue;
            foreach (var box in Geometry(scene.Materials[block.State], false))
            {
                double u = camera.U(box.X, box.Z);
                double v = camera.V(box.X, box.Y, box.Z);
                double uw = (Math.Abs(camera.Cos) * box.W + Math.Abs(camera.Sin) * box.D) * .5;
                double vh = ((Math.Abs(camera.Sin) * box.W + Math.Abs(camera.Cos) * box.D) *
                             Math.Abs(camera.Elevation) + camera.Horizontal * box.H) * .5;
                left = Math.Min(left, u - uw); right = Math.Max(right, u + uw);
                top = Math.Min(top, v - vh); bottom = Math.Max(bottom, v + vh);
            }
            targetX = (u0 + scale * (camera.U(block.X - midX, block.Z - midZ) + (left + right) * .5)) / sw;
            targetY = (v0 + scale * (camera.V(block.X - midX, block.Y - midY, block.Z - midZ) + (top + bottom) * .5)) / sh;
            halfWidth = (right - left) * scale * .5 / (aa * ratio);
            halfHeight = (bottom - top) * scale * .5 / (aa * ratio);
        }
        return new ChipFrame(bmp, hits, visible, w, h, scale / (aa * ratio), targetX, targetY, halfWidth, halfHeight);
    }

    private static void Background(uint[] pixels, int w, int h, Axes camera, double u0, double v0,
                                   double scale, double midX, double midZ, double bottom)
    {
        Array.Fill(pixels, 0x171c23u, 0, w * h);
        // Place a sparse construction grid just below the lowest visible level.
        // Keep grid spacing readable with every zoom, even for large designs.
        bool frontal = Math.Abs(camera.Elevation) < .12;
        double spacing = 1;
        while (spacing * scale < 46) spacing *= 2;
        double extent = Math.Max(w, h) * 2 / scale;
        double y = bottom - .5;
        double baseU = u0, baseV = frontal ? v0 : v0 - y * camera.Horizontal * scale;
        double centreU = (w * .5 - baseU) / scale;
        double centreV = (h * .5 - baseV) / scale / (frontal ? 1 : camera.Elevation);
        double centreX = -camera.Cos * centreU + camera.Sin * centreV;
        double centreZ = -camera.Sin * centreU - camera.Cos * centreV;
        if (frontal) { centreX = centreU; centreZ = centreV; }
        int count = (int)Math.Min(180, Math.Ceiling(extent / spacing / (frontal ? 1 : Math.Abs(camera.Elevation))));
        double unitU = frontal ? 1 : -camera.Cos, unitV = frontal ? 0 : camera.Sin * camera.Elevation;
        double stepU = frontal ? 0 : -camera.Sin, stepV = frontal ? 1 : -camera.Cos * camera.Elevation;
        double ox = frontal ? 0 : midX + .5, oz = frontal ? 0 : midZ + .5;
        for (int j = -count; j <= count; j++)
        {
            double x = (j + Math.Round((centreX + ox) / spacing)) * spacing - ox;
            double z = (j + Math.Round((centreZ + oz) / spacing)) * spacing - oz;
            Line(pixels, w, h, baseU + x * unitU * scale, baseV + x * unitV * scale, stepU, stepV,
                 (x + ox) % Math.Max(16, spacing * 4) == 0 ? 0x405061u : 0x2b3743u);
            Line(pixels, w, h, baseU + z * stepU * scale, baseV + z * stepV * scale, unitU, unitV,
                 (z + oz) % Math.Max(16, spacing * 4) == 0 ? 0x405061u : 0x2b3743u);
        }
    }

    private static void Line(uint[] pixels, int w, int h, double x, double y, double dx, double dy, uint c)
    {
        if (Math.Abs(dx) > Math.Abs(dy))
        {
            double slope = dy / dx;
            double top = y - x * slope;
            for (int u = 0; u < w; u++)
            {
                int v = (int)Math.Round(top + u * slope);
                if ((uint)v < (uint)h) pixels[v * w + u] = c;
            }
        }
        else if (Math.Abs(dy) > 1e-7)
        {
            double slope = dx / dy;
            double left = x - y * slope;
            for (int v = 0; v < h; v++)
            {
                int u = (int)Math.Round(left + v * slope);
                if ((uint)u < (uint)w) pixels[v * w + u] = c;
            }
        }
    }
}
