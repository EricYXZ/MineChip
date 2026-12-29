using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace MineChip.Desktop.Views;

/// <summary>Original tiles. Integer-scale sampling keeps the faces crisp at every window size.</summary>
public static class PixelSurfaces
{
    public static Brush Header { get; } = BlockArt.Tile(0x25262a, 21, 5, true);
    public static Brush Shelf { get; } = BlockArt.Tile(0x424247, 24, 6, true);
    public static Brush Rock { get; } = BlockArt.Tile(0x1c1c20, 47, 5, true);
    public static Brush Stone { get; } = BlockArt.Tile(0xc6c6c6, 22, 6, false);
    public static Brush Slot { get; } = BlockArt.Tile(0x28282c, 62, 4, false);
    public static Brush Button { get; } = BlockArt.Tile(0x626265, 52, 7, false);
    public static Brush Active { get; } = BlockArt.Tile(0x466933, 51, 8, false);
    public static Brush Action { get; } = BlockArt.Tile(0x34792c, 50, 9, false);
}

internal static partial class BlockArt
{
    internal static Brush Tile(uint color,int seed,int scatter,bool bricks)
    {
        var b=new GridInk(48,48);
        var r=new Random(seed);
        for(int v=0;v<48;v+=8)
            for(int u=(bricks&&v%16==0?-8:0);u<48;u+=16)
            {
                var baseColor=Shade(color,r.Next(-scatter/2,scatter/2+1));
                b.Box(u,v,16,8,baseColor);
                for(int i=0;i<33;i++)
                    b.Box(u+r.Next(16),v+r.Next(8),r.Next(1,4),r.Next(1,3),Shade(baseColor,r.Next(-scatter,scatter+1)));
                if(!bricks)continue;
                b.Box(u,v,16,1,Shade(baseColor,9));b.Box(u,v,1,7,Shade(baseColor,6));
                b.Box(u,v+7,16,1,Shade(baseColor,-12));b.Box(u+15,v,1,7,Shade(baseColor,-10));
            }
        var brush=new ImageBrush(b.Finish()){ViewportUnits=BrushMappingMode.Absolute,
            Viewport=new Rect(0,0,144,144),TileMode=TileMode.Tile,Stretch=Stretch.Fill};
        RenderOptions.SetBitmapScalingMode(brush,BitmapScalingMode.NearestNeighbor);
        brush.Freeze();return brush;
    }

    internal static BitmapSource TopFace(ChipScene.Material material)
    {
        var b=new GridInk(16,16);
        uint color=material.Tint;
        var rng=new Random((int)color);
        b.Box(0,0,16,16,color);
        for(int j=0;j<44;j++)
            b.Box(rng.Next(16),rng.Next(16),rng.Next(1,4),rng.Next(1,3),Shade(color,rng.Next(-12,13)));
        b.Box(0,0,16,1,Shade(color,30));b.Box(0,1,1,15,Shade(color,18));
        b.Box(1,15,15,1,Shade(color,-40));b.Box(15,1,1,14,Shade(color,-22));
        switch(material.Shape)
        {
            case ChipScene.Shape.Comparator:
            case ChipScene.Shape.Repeater:
                b.Box(1,1,14,14,0xe3ded1);
                int lamps=material.Shape==ChipScene.Shape.Repeater?2:3;
                for(int i=0;i<lamps;i++){
                    int u=i==0?1:i==1?12:7;
                    b.Box(u,1,3,3,M);b.Box(u+1,1,2,2,F);
                }
                break;
            case ChipScene.Shape.Torch:
            case ChipScene.Shape.WallTorch:
                b.Box(0,0,16,16,0x4e352b);b.Edge(1,1,14,14,material.Lit?F:M);
                b.Box(4,4,8,8,material.Lit?R:B);
                b.Box(6,6,4,4,material.Lit?Y:M);
                break;
            case ChipScene.Shape.Lamp:
                Lamp(b,0,0,material.Lit);
                break;
            case ChipScene.Shape.Lever:
                b.Edge(2,2,12,12,0x424244);b.Box(3,3,10,10,0x514237);
                break;
        }
        return b.Finish();
    }

    // A side-on valley is drawn at a fixed world scale. Trees and ore veins
    // stay at the edges of the crafting surface, including on a narrow screen.
    internal static BitmapSource Valley(int width,int height)
    {
        var b=new GridInk(width,height);
        var r=new Random(1904);
        int ground=height-13, horizon=(int)(height*.55), sun=width-23;
        for(int i=0;i<16;i++) {
            uint tint=i switch {
                <3=>0x3e6498,<6=>0x527bb0,<9=>0x648bbc,<12=>0x779bc5,_=>0x97b4d1
            };
            b.Box(0,i*horizon/16,width,horizon/16+1,Shade(tint,3*(i%3)));
        }
        void Cloud(int x,int y,int length)
        {
            b.Box(x,y,length,3,0x88a9cb);
            b.Box(x+3,y-2,length-9,4,0xb4c9db);
            b.Box(x+length/3,y-3,length/2,2,0xc4d3de);
            b.Box(x-7,y+1,10,2,0xa8c2d6);
        }
        b.Box(sun-7,5,14,14,0x6d91ba);
        b.Box(sun-6,6,12,12,0xabc3d3);
        b.Box(sun-5,7,10,10,0xffebac);
        b.Box(sun-4,8,8,8,0xfff9d7);
        for(int i=4;i<width-44;i+=r.Next(51,85))Cloud(i,r.Next(5,12),r.Next(18,37));
        Cloud(width-37,23,15);Cloud(-5,27,26);
        // Distant stepped ridges.
        b.Box(0,horizon,width,height,0x496982);
        for(int level=0;level<3;level++)
        {
            int h=horizon-20+level*18;
            for(int x=0;x<width;x+=4) {
                int ideal=horizon-18+level*18+(int)(9*Math.Sin(.09*x+level*5));
                h+=Math.Clamp(ideal-h,-4,4)+r.Next(-2,3);
                uint rock=level==0?0x66859fu:level==1?0x436986u:0x315767u;
                b.Box(x,h,4,height-h,Shade(rock,r.Next(-3,4)));
                if(level==0 && h<horizon-22)b.Box(x,h,4,3,0x9eb3c1);
                if(level>0 && r.Next(4)==0){
                    b.Box(x+1,h-4,2,5,rock);b.Box(x,h-2,4,3,rock);
                }
            }
        }
        void Pine(int x,int y,int h,int shade)
        {
            b.Box(x-2,y-h,4,h,Shade(0x503e2b,shade));
            b.Box(x-1,y-h,1,h,Shade(0x795b3b,shade));
            b.Box(x-2,y-h+8,4,3,Shade(0x392f20,shade));
            for(int i=0;i<5;i++){
                int half=13-i*2,cy=y-h+12-i*6;
                uint pine=Shade(0x2a603a,shade+i*4);
                b.Box(x-half,cy,2*half,7,pine);
                b.Box(x-half+2,cy-2,2*half-4,3,Shade(pine,11));
                for(int n=0;n<half*2;n++){
                    int xx=x+r.Next(-half,half-1),yy=cy+r.Next(7);
                    b.Box(xx,yy,2,1,Shade(pine,r.Next(-12,13)));
                }
                b.Box(x-half,cy+5,2*half,2,Shade(pine,-11));
            }
            b.Box(x-2,y-h-16,4,7,Shade(0x477448,shade));
        }
        for(int x=-8;x<width+20;x+=r.Next(17,31))Pine(x,ground-13,r.Next(16,29),-13);
        for(int i=0;i<width;i+=8){
            int y=ground-8-r.Next(0,3)*3;
            b.Box(i,y,8,25,0x4b6534);b.Box(i,y,8,2,0x60833f);
        }
        Pine(15,ground,44,4);Pine(width-14,ground,51,1);
        for(int x=0;x<width;x+=12){
            b.Box(x,ground,12,14,0x684b33);
            for(int i=0;i<32;i++)
                b.Box(x+r.Next(11),ground+r.Next(3,14),r.Next(1,3),r.Next(1,3),Shade(0x74533b,r.Next(-22,20)));
            b.Box(x,ground,12,3,0x558c32);
            for(int i=0;i<12;i++){
                b.Box(x+i,ground,1,r.Next(1,3),Shade(0x77a746,r.Next(-15,18)));
                b.Box(x+i,ground+2,1,r.Next(1,4),Shade(0x54772b,r.Next(-13,14)));
            }
            if(r.Next(3)==0){
                b.Line(x+4,ground-1,x+2,ground-4,1,0x55782a);
                b.Box(x+5,ground-5,1,5,0x7da03e);b.Line(x+6,ground-2,x+8,ground-4,1,0x668738);
            }
        }
        foreach(int edge in new[]{6,width-8}){
            b.Box(edge-1,ground-9,3,9,0x49301b);
            Torch(b,edge,ground-10,true);
            b.Dot(edge-3,ground-13,F);b.Dot(edge+2,ground-16,Y);
        }
        return b.Finish();
    }
}

internal sealed class ValleyScene:FrameworkElement
{
    private BitmapSource? _image;
    public ValleyScene()
    {
        IsHitTestVisible=false;ClipToBounds=true;SnapsToDevicePixels=true;
        RenderOptions.SetBitmapScalingMode(this,BitmapScalingMode.NearestNeighbor);
    }
    protected override void OnRender(DrawingContext drawing)
    {
        const int step=4;
        int w=Math.Max(1,(int)Math.Ceiling(ActualWidth/step)),h=Math.Max(1,(int)Math.Ceiling(ActualHeight/step));
        if(_image==null||_image.PixelWidth!=w||_image.PixelHeight!=h)
            _image=BlockArt.Valley(w,h);
        drawing.DrawImage(_image,new Rect(0,0,w*step,h*step));
    }
}
