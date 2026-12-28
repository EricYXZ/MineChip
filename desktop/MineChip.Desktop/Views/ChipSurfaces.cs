using System;
using System.Collections.Generic;
using Shape = MineChip.Desktop.Views.ChipScene.Shape;

namespace MineChip.Desktop.Views;

// Original 16-texel surfaces. A stamp is shared by all blocks with the same
// geometry, orientation and state. Color is applied when the stamp is drawn.
internal static partial class ChipRaster
{
    private const byte Wood = 1, Red = 2, Quartz = 3, Dark = 4, Hot = 5,
        GlassPane = 6, Glint = 7, Copper = 8, Earth = 9, Socket = 10, Stem = 11;

    private static Box[] Geometry(ChipScene.Material m, bool coarse)
    {
        if (coarse)
        {
            return m.Shape switch
            {
                Shape.Wire or Shape.Trapdoor => [new(0, -.38, 0, 1, .25, 1)],
                Shape.Repeater or Shape.Comparator => [new(0, -.26, 0, 1, .48, 1)],
                Shape.Torch or Shape.WallTorch or Shape.Lever => [new(0, -.09, 0, .65, .82, .65)],
                Shape.Wall => [new(0, 0, 0, .67, 1, .67)],
                _ => [new(0, 0, 0, 1.01, 1.01, 1.01)]
            };
        }

        // At facing=north, the rear of a repeater points towards -Z. Wall
        // controls attach on the opposite face. Observers can face vertically.
        Box Turn(double x, double y, double z, double w, double h, double d, byte ink = 0) => m.Facing switch
        {
            1 => new(-z, y, x, d, h, w, ink),
            2 => new(-x, y, -z, w, h, d, ink),
            3 => new(z, y, -x, d, h, w, ink),
            4 => new(x, -z, y, w, d, h, ink),
            5 => new(x, z, -y, w, d, h, ink),
            _ => new(x, y, z, w, h, d, ink)
        };
        int value = m.Variant;
        switch (m.Shape)
        {
            case Shape.Wire:
            case Shape.Wall:
            {
                bool wall = m.Shape == Shape.Wall;
                double width = wall ? .375 : .23, height = wall ? .875 : .046875;
                double y = -.5 + height * .5;
                var parts = new List<Box>(5);
                if (wall && (value & 16) != 0) parts.Add(new(0, 0, 0, .5, 1, .5));
                if (!wall || value == 0) parts.Add(new(0, y, 0, .42, height, .42));
                if ((value & 1) != 0) parts.Add(new(0, y, -.18, width, height, .64));
                if ((value & 2) != 0) parts.Add(new(.18, y, 0, .64, height, width));
                if ((value & 4) != 0) parts.Add(new(0, y, .18, width, height, .64));
                if ((value & 8) != 0) parts.Add(new(-.18, y, 0, .64, height, width));
                return parts.ToArray();
            }
            case Shape.Slab:
                return [value == 2 ? new(0, 0, 0, 1, 1, 1) : new(0, value == 1 ? .25 : -.25, 0, 1, .5, 1)];
            case Shape.Trapdoor:
                return [value == 2 ? Turn(0, 0, .40625, 1, 1, .1875) :
                    new(0, value == 1 ? .40625 : -.40625, 0, 1, .1875, 1)];
            case Shape.Torch:
                return [new(0, -.26, 0, .167, .48, .167, Wood),
                    new(0, .06, 0, .329, .22, .329), new(0, .18, 0, .19, .08, .19, Hot)];
            case Shape.WallTorch:
                return [Turn(0, -.12, .36, .18, .28, .28, Wood),
                    Turn(0, .035, .235, .18, .32, .19, Wood),
                    Turn(0, .243, .16, .326, .225, .326),
                    Turn(0, .375, .16, .19, .07, .19, Hot)];
            case Shape.Lever:
            {
                double end = m.Lit ? -.155 : .155;
                if (value == 0)
                    return [Turn(0, 0, .38, .47, .65, .24), Turn(0, 0, .205, .2, .18, .19, Dark),
                        Turn(0, end * .5, .055, .15, .16, .23, Wood),
                        Turn(0, end, -.145, .15, .16, .24, Wood)];
                int up = value == 1 ? 1 : -1;
                return [Turn(0, -.375 * up, 0, .47, .25, .65), Turn(0, -.2 * up, 0, .18, .19, .2, Dark),
                    Turn(0, -.06 * up, end * .5, .15, .23, .16, Wood),
                    Turn(0, .14 * up, end, .15, .24, .16, Wood)];
            }
            case Shape.Repeater:
            case Shape.Comparator:
            {
                var parts = new List<Box>(9) { new(0, -.4375, 0, 1, .125, 1) };
                void Pin(double x, double z, double h)
                {
                    parts.Add(Turn(x, -.375 + h / 2, z, .127, h, .127, Stem));
                    parts.Add(Turn(x, -.335 + h, z, .21, .115, .21, Red));
                }
                if (m.Shape == Shape.Repeater)
                {
                    parts.Add(Turn(0, -.366, 0, .164, .024, .805, Socket));
                    Pin(0, .3125, .19);
                    Pin(0, .0625 - value * .125, .19);
                }
                else
                {
                    parts.Add(Turn(0, -.366, -.07, .55, .024, .15, Socket));
                    parts.Add(Turn(0, -.366, .08, .14, .024, .34, Socket));
                    Pin(-.25, -.25, .19);
                    Pin(.25, -.25, .19);
                    Pin(0, .25, value == 1 ? .19 : .075);
                }
                return parts.ToArray();
            }
            case Shape.Observer:
                return [new(0, 0, 0, .99, .99, .99),
                    Turn(0, .497, 0, .145, .012, .56, Quartz),
                    Turn(0, .497, -.15, .38, .012, .12, Quartz),
                    Turn(0, 0, .498, .25, .25, .012, Red),
                    Turn(-.19, .10, -.498, .135, .16, .012, Dark),
                    Turn(.19, .10, -.498, .135, .16, .012, Dark),
                    Turn(0, -.165, -.498, .36, .09, .012, Dark)];
            case Shape.Composter:
                return [new(0, -.407, 0, 1, .185, 1),
                    new(0, 0, -.43, 1, 1, .14), new(0, 0, .43, 1, 1, .14),
                    new(-.43, 0, 0, .14, 1, .73), new(.43, 0, 0, .14, 1, .73),
                    new(0, -.38 + value * .095, 0, .73, .04, .73, Earth)];
            default:
                return [new(0, 0, 0, 1, 1, 1)];
        }
    }

    private static void Texture(Shape shape, int face, double x, double y, double z, ref byte ink, ref int shade)
    {
        int u = Math.Clamp((int)(((face == 0 ? z : x) + .5) * 16), 0, 15);
        int v = Math.Clamp((int)(((face == 1 ? z : -y) + .5) * 16), 0, 15);
        int a = Math.Min(u, 15 - u), b = Math.Min(v, 15 - v);
        int noise = ((u * 19 + v * 41 + u * v * 7) ^ (u << 2) ^ (v * 11)) & 15;
        if (ink is Red or Hot) { shade = Math.Min(255, shade + 38); return; }
        if (ink is Wood or Stem) { if ((u & 1) == 0) shade = shade * 4 / 5; return; }
        if (ink != 0) return;
        switch (shape)
        {
            case Shape.RedstoneBlock:
                if (a == 0 || b == 0 || a + b <= 3) shade = shade * 3 / 5;
                else if (a is 1 or 2 || b is 1 or 2) shade = Math.Min(255, shade + 42);
                else shade = shade * (181 + noise * 4) / 255;
                break;
            case Shape.Wire:
                shade = shade * (188 + noise * 4) / 255;
                break;
            case Shape.Glass:
                if (a == 0 || b == 0) shade = Math.Min(255, shade + 34);
                else if ((u + v is 6 or 7 or 19) && a > 1 && b > 1) ink = Glint;
                else ink = GlassPane;
                break;
            case Shape.Bulb:
            case Shape.Lamp:
                if (a == 0 || b == 0 || a + b < 4 || a == 7 || b == 7)
                    ink = shape == Shape.Bulb ? Copper : Dark;
                else if (a == 1 || b == 1 || a == 6 || b == 6) shade = shade * 2 / 3;
                else if (a is 3 or 4 && b is 3 or 4) shade = 255;
                else shade = shade * (221 + noise * 2) / 255;
                break;
            case Shape.Torch:
            case Shape.WallTorch:
                if (face == 1 || (a >= 7 && noise > 6)) ink = Hot;
                else shade = Math.Min(255, shade + 52);
                break;
            case Shape.Composter:
            case Shape.Wall:
                if ((v & 3) == 0 || ((u + ((v & 4) != 0 ? 4 : 0)) & 7) == 0) shade = shade * 3 / 5;
                else shade = shade * (222 + noise * 2) / 255;
                break;
            case Shape.Repeater:
            case Shape.Comparator:
            case Shape.Observer:
            case Shape.Cube:
            case Shape.Slab:
            case Shape.Lever:
                shade = shade * (noise < 3 ? 224 : noise < 9 ? 244 : 255) / 255;
                break;
        }
    }

    private static uint Pigment(byte ink, uint color, bool lit) => ink switch
    {
        Wood => 0xb8864au, Stem => 0x8e6037u, Red => lit ? 0xff4a2eu : 0xce2b29u,
        Quartz => 0xe4e0d7u, Dark => 0x472e27u, Hot => lit ? 0xffd25bu : 0x7c241cu,
        Glint => 0xc8f4ffu, Copper => 0x854322u, Earth => 0x513420u,
        Socket => lit ? 0xff4c34u : 0x842321u, _ => color
    };
}
