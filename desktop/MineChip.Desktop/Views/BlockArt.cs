using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace MineChip.Desktop.Views;

/// <summary>Original item silhouettes and material faces on a discrete pixel grid.</summary>
public sealed class BlockStamp : Image
{
    private string _kind="chip";
    public string Kind { get=>_kind; set{ _kind=value; Source=BlockArt.Art(value); } }
    public BlockStamp()
    {
        Stretch=Stretch.Uniform;SnapsToDevicePixels=true;
        RenderOptions.SetBitmapScalingMode(this,BitmapScalingMode.NearestNeighbor);
        RenderOptions.SetEdgeMode(this,EdgeMode.Aliased);
    }
}

internal static partial class BlockArt
{
    private const uint K=0x141313, W=0xf9f6ec, G=0xb6b6b2, S=0x676668, D=0x332e31,
        R=0xc9251c, F=0xff5035, M=0x740e10, Y=0xffce68, A=0x68c341, T=0xa96b32, B=0x603516;
    private static readonly Dictionary<string,BitmapSource> Cache=[];
    public static BlockStamp Icon(string name,double px=24) => new(){Kind=name,Width=px,Height=px,VerticalAlignment=VerticalAlignment.Center};
    public static BitmapSource Art(string name)
    {
        if(Cache.TryGetValue(name,out var pic))return pic;
        var bmp=name switch {
            "bench" => Bench(false), "bench-on" => Bench(true),
            "wordmark" => Wordmark(), "slate" => Slate(), _ => Item(name)
        };
        return Cache[name]=bmp;
    }
    public static Brush Rock()
    {
        var image=new ImageBrush(Art("slate")){ViewportUnits=BrushMappingMode.Absolute,
            Viewport=new Rect(0,0,320,320),TileMode=TileMode.Tile,Stretch=Stretch.Fill};
        RenderOptions.SetBitmapScalingMode(image,BitmapScalingMode.NearestNeighbor);
        image.Freeze();return image;
    }

    private sealed class GridInk(int w,int h)
    {
        readonly uint[] _p=new uint[w*h];
        public void Dot(int x,int y,uint c)
        {
            if(x>=0&&y>=0&&x<w&&y<h)_p[y*w+x]=c|0xff000000;
        }
        public void Box(int x,int y,int dx,int dy,uint c)
        {
            for(int i=0;i<dy;i++)for(int j=0;j<dx;j++)Dot(x+j,y+i,c);
        }
        public void Edge(int x,int y,int dx,int dy,uint c)
        {
            Box(x,y,dx,1,c);Box(x,y+dy-1,dx,1,c);Box(x,y,1,dy,c);Box(x+dx-1,y,1,dy,c);
        }
        public void Line(int x,int y,int u,int v,int size,uint c)
        {
            int d=Math.Max(1,Math.Max(Math.Abs(u-x),Math.Abs(v-y)));
            for(int i=0;i<=d;i++)Box(x+(u-x)*i/d,y+(v-y)*i/d,size,size,c);
        }
        public void Trace(int x,int y,int u,int v,uint c=R)
        {
            Line(x-1,y-1,u-1,v-1,3,K);Line(x,y,u,v,1,c);
        }
        public void Outline(uint color=K)
        {
            var copy=(uint[])_p.Clone();
            for(int y=1;y<h-1;y++)for(int x=1;x<w-1;x++)
                if(copy[y*w+x]!=0)
                    foreach(var index in new[]{y*w+x+1,y*w+x-1,(y+1)*w+x,(y-1)*w+x})
                        if(_p[index]==0)_p[index]=color|0xff000000;
        }
        public void Stamp(int x,int y,string shape,params uint[] colors)
        {
            int u=0,v=0;
            foreach(var ch in shape){
                if(ch=='/'){u=0;v++;continue;}
                if(ch is >='0' and <='9')Dot(x+u,y+v,colors[ch-'0']);
                u++;
            }
        }
        public BitmapSource Finish()
        {
            var bmp=BitmapSource.Create(w,h,96,96,PixelFormats.Bgra32,null,_p,w*4);
            bmp.Freeze();return bmp;
        }
    }

    private static uint Shade(uint value,int add)
    {
        int V(int s)=>Math.Clamp((int)(value>>s&255)+add,0,255);
        return (uint)((V(16)<<16)|(V(8)<<8)|V(0));
    }
    private static BitmapSource Slate()
    {
        var b=new GridInk(64,64);
        var rng=new Random(2604);
        for(int row=0;row<8;row++)
        {
            int skew=(row%2)*8;
            for(int x=-skew;x<64;x+=16)
            {
                int y=row*8;
                uint baseStone=Shade(0x1b1b1e,rng.Next(-3,4));
                b.Box(x,y,16,8,baseStone);
                for(int j=0;j<8;j++)for(int i=0;i<16;i++)
                {
                    var shade=rng.Next(-3,4)+(j==0||i==0?3:0)-(i==15||j==7?5:0);
                    b.Dot(x+i,y+j,Shade(baseStone,shade));
                }
                for(int j=0;j<6;j++)b.Box(x+rng.Next(1,12),y+rng.Next(1,7),rng.Next(2,5),1,Shade(baseStone,rng.Next(-4,5)));
            }
        }
        return b.Finish();
    }

    private static BitmapSource Wordmark()
    {
        // 7 high, drawn from scratch so the logotype doesn't rely on font fallback.
        string[] letters=[
            "10001/11011/11111/10101/10001/10001/10001",
            "111/010/010/010/010/010/111",
            "10001/11001/11101/10101/10111/10011/10001",
            "11111/10000/10000/11110/10000/10000/11111",
            "01111/11000/10000/10000/10000/11000/01111",
            "10001/10001/10001/11111/10001/10001/10001",
            "111/010/010/010/010/010/111",
            "11110/10001/10001/11110/10000/10000/10000"
        ];
        var b=new GridInk(44,9);
        int x=0;
        for(int n=0;n<letters.Length;n++){
            var rows=letters[n].Split('/');
            for(int y=0;y<rows.Length;y++)for(int i=0;i<rows[y].Length;i++)
                if(rows[y][i]=='1'){
                    b.Box(x+i,y+1,1,2,n<4?0x67615fu:0x752015u);
                    b.Dot(x+i,y,n<4?(y<3?W:0xdad6ceu):(y<3?0xff8053u:0xff5538u));
                }
            x+=rows[0].Length+(n==3?2:1);
        }
        return b.Finish();
    }

    private static void Cube(GridInk b,int x,int y,int half,int height,uint top,uint left,uint right,int seed)
    {
        var rng=new Random(seed);
        int mid=half/2;
        for(int d=-half;d<half;d++){
            int offset=(d<0? -d-1 : d)/2;
            int tip=2*mid-1-offset;
            for(int v=offset;v<tip;v++)b.Dot(x+d,y+v,Shade(top,rng.Next(-10,11)));
            for(int v=0;v<height;v++)
                b.Dot(x+d,y+tip+v,Shade(d<0?left:right,rng.Next(-12,11)+(v==0?12:0)));
        }
    }
    private static void Torch(GridInk b,int u,int v,bool powered)
    {
        b.Box(u-1,v,3,10,B);b.Box(u-1,v,1,8,0xd9a45c);
        b.Box(u-2,v-1,5,5,M);b.Box(u-1,v-2,3,7,powered?R:0x912521);
        b.Box(u-2,v,5,2,powered?F:R);b.Box(u-1,v-1,3,3,powered?Y:0xd84325);
        b.Dot(u,v,powered?W:F);
    }
    private static void Lamp(GridInk b,int x,int y,bool on)
    {
        b.Box(x,y,16,16,0x281713);
        for(int j=0;j<2;j++)for(int i=0;i<2;i++){
            int u=x+1+i*7,v=y+1+j*7;
            b.Stamp(u,v,"011110/122221/123321/123421/122221/011110",
                on?0x683310u:0x3e2115u,on?0xc27527u:0x62391bu,on?0xf7b548u:0x91592eu,
                on?0xffe28bu:0xa26938u,on?W:0xc38844u);
        }
        b.Edge(x+1,y+1,14,14,on?0xa8541cu:0x693514u);
        b.Edge(x,y,16,16,K);
    }
    private static void MaterialCube(GridInk b,string id)
    {
        uint tint=id switch{
            "glass"=>0xbbd9d9, "iron"=>0xc2c6c6, "wall"=>0x8d8983, "redstone_block"=>0xd32218,
            _=>id.StartsWith("light_blue_")?0x54b9deu:id.StartsWith("light_gray_")?0xb5b4afu:
                id.Split('_')[0] switch {
                    "red"=>0xc83629u,"yellow"=>0xf3c02fu,"black"=>0x514f51u,"white"=>0xdedddcu,
                    "green"=>0x689638u,"blue"=>0x434faau,"cyan"=>0x298b99u,"magenta"=>0xbf46a9u,
                    "purple"=>0x844eb2u,"lime"=>0x88c438u,"orange"=>0xea8036u,"pink"=>0xf493b8u,
                    "brown"=>0x98653eu,"gray"=>0x68686cu,_=>0xa4a39du
                }};
        bool glass=id.Contains("glass");
        Cube(b,10,2,8,9,Shade(tint,glass?34:16),Shade(tint,-10),Shade(tint,-47),13);
        if(glass)
        {
            uint shine=Shade(tint,82);
            b.Line(3,6,9,9,1,shine);b.Line(10,9,16,6,1,Shade(tint,54));b.Box(9,10,1,7,shine);
            b.Line(4,10,5,9,1,shine);b.Line(5,13,7,11,1,shine);b.Line(12,13,14,11,1,shine);
            b.Box(2,6,1,8,shine);
        }
    }

    private static BitmapSource Item(string kind)
    {
        var b=new GridInk(20,20);
        switch(kind){
            case "chip":case "layout":case "block":
                Cube(b,10,2,8,9,0xd9d6ca,0xaaa797,0x787370,27);
                b.Line(3,6,10,9,1,0xeee9d8);
                for(int i=0;i<3;i++){
                    b.Box(3+2*i,9+i,1,3,D);b.Box(13+2*i,11-i,1,3,D);
                }
                b.Box(7,5,6,3,M);b.Box(8,4,4,5,R);b.Box(9,4,2,3,F);
                b.Box(5,5,3,1,M);b.Box(12,6,4,1,R);b.Dot(9,4,0xffca9b);
                break;
            case "rtl":case "file":case "new":
                b.Box(4,2,9,16,G);b.Box(4,5,12,13,G);b.Box(4,2,8,14,W);b.Box(5,6,10,10,W);
                b.Box(12,3,2,2,0x969593);b.Box(13,4,2,2,0x92918e);
                if(kind=="new"){b.Box(8,6,3,9,0x438735);b.Box(5,9,9,3,0x438735);}
                else b.Stamp(5,7,"..0....0./.0...0..0/0...0...0/.0.0....0/..0....0.",0xa62d24);
                break;
            case "folder":
                b.Box(2,4,7,2,0xf8c452);b.Box(2,6,15,10,T);b.Box(3,7,13,7,W);
                b.Box(3,10,15,6,0xdf9b36);b.Box(4,9,14,2,Y);b.Box(3,12,2,3,0xeeb448);break;
            case "work":
                Cube(b,10,2,8,9,0xc88b4c,0x92532a,0x653217,9);
                for(int i=0;i<3;i++){
                    b.Line(4+2*i,5-i,11+2*i,8-i,1,B);b.Line(7-2*i,4+i,14-2*i,7+i,1,B);
                }
                b.Line(3,9,8,11,1,0xe9bd7a);b.Box(3,9,1,5,D);b.Box(8,11,1,5,D);
                b.Box(12,10,1,5,T);b.Box(16,8,1,5,T);b.Box(13,10,3,2,G);b.Box(14,12,1,3,D);break;
            case "torch":case "pins":
                b.Line(6,15,11,4,3,B);b.Line(6,15,10,6,1,0xefba6d);
                b.Stamp(7,2,"..000../.01110./0112110/0123310/0112210/.01110./..00...",M,F,Y,W);
                b.Box(9,1,2,1,F);b.Dot(16,4,R);b.Dot(6,8,F);break;
            case "sim":case "lever":
                Cube(b,10,10,8,3,0xbcbab5,0x878582,0x575654,13);
                b.Line(9,10,14,3,3,0x5d4228);b.Line(9,10,14,3,1,0xf1c577);
                b.Line(12,4,14,2,3,G);b.Box(14,2,2,2,W);b.Box(7,12,4,2,D);break;
            case "lamp":Lamp(b,2,2,true);break;
            case "lamp-off":Lamp(b,2,2,false);break;
            case "wave":
                b.Stamp(2,3,"....0000....0000/....0000....0000/....00......00../....00......00../....00......00../....00......00../....00......00../....00......00../....00......00../000000..000000../000000..000000..",0x81eafa);break;
            case "chest":case "parts":
                b.Box(2,4,16,13,0x834616);b.Box(3,5,14,9,0xbb6b24);b.Box(3,5,14,1,Y);
                b.Box(3,11,12,4,0xd38929);b.Box(2,8,16,2,B);b.Box(2,9,16,1,K);
                b.Box(8,8,4,5,K);b.Box(9,8,2,4,G);b.Box(9,8,2,2,W);break;
            case "proof":
                b.Box(4,3,12,15,0xaa7137);b.Box(5,4,10,12,W);b.Box(7,2,6,3,S);b.Box(8,2,4,2,G);
                b.Line(5,10,8,13,2,0x347622);b.Line(8,13,15,6,2,0x4b952e);break;
            case "rom":case "sram":
                b.Box(3,4,14,12,kind=="sram"?0x365c64u:0x384c28u);
                for(int i=0;i<4;i++){
                    b.Box(4+3*i,2,2,2,Y);b.Box(4+3*i,16,2,2,Y);
                    for(int j=0;j<3;j++)b.Box(4+3*i,6+3*j,2,2,(i+j)%3==0?F:kind=="sram"?0x78dfdf:A);
                }break;
            case "clock":
                b.Stamp(2,2,".....000000...../...0011111100.../..011122221110../.01122222222110./.01222233222210./0112222332222110/0122222332222210/0122222333333210/0124444433333410/0144444444444410/0114444444444110/.01444555544410./.01144444444110./..011144441110../...0011111100.../.....000000.....",0x8c5118,Y,0x50a6cd,W,0x26364b,0x7891ac);break;
            case "dust":case "wire":
                b.Stamp(1,2,"........00......../.......0110......./....00012110....../...012221110....../...01112321000..../..0122222211210.../.01122331112210.../.021111222232110../01122121111122110./012321222333111110/011111223211112210/.000112111233110../....00001111000.../........0000......",0x661012,0xad1613,0xf93721,0xff9672);break;
            case "logic":case "repeater":
                Cube(b,10,8,8,3,0xdddace,0xaa9c94,0x80706e,5);
                b.Box(4,8,3,4,B);b.Box(5,6,2,4,M);b.Box(4,5,4,3,F);b.Box(5,5,2,2,Y);
                b.Box(12,6,3,5,B);b.Box(11,4,5,3,R);b.Box(12,3,3,2,F);b.Line(8,12,12,10,1,R);break;
            case "export":
                b.Box(2,11,16,6,T);b.Box(2,11,16,2,Y);b.Box(9,3,2,8,0xbef48c);
                b.Line(5,6,9,2,2,A);b.Line(9,2,13,6,2,A);b.Box(7,13,5,2,B);break;
            case "settings":
                b.Stamp(2,2,"......0000....../..00..0110..00../.01100111100110./.01111111111110./..011110011110../..01100..00110../001110....011100/01110......01110/01110......01110/001110....011100/..01100..00110../..011110011110../.01111111111110./.01100111100110./..00..0110..00../......0000......",S,0xd0d0cc);break;
            case "book":
                b.Line(2,8,8,3,7,0x6a3322);b.Line(3,10,11,4,5,W);
                b.Line(3,9,9,4,6,0xad4928);b.Box(6,8,2,3,Y);b.Box(11,11,2,6,F);break;
            case "observer":
                Cube(b,10,2,8,9,0x7e7f7b,0x8a8b88,0x454648,7);
                b.Line(2,6,9,9,1,0x4a4c4f);b.Line(3,13,8,15,1,0x474749);
                b.Box(3,8,2,2,K);b.Box(7,10,2,2,K);
                b.Line(4,11,7,12,1,D);b.Line(11,11,16,9,1,0x333331);
                b.Line(12,12,14,11,1,R);b.Dot(13,11,F);break;
            case "comparator":
                Cube(b,10,9,8,3,0xe4dbd1,0xab998c,0x87705e,21);
                foreach(var (x,y) in new[]{(5,7),(13,6),(10,11)})
                {b.Box(x-1,y,2,4,B);b.Box(x-2,y-2,4,3,M);b.Box(x-1,y-2,2,2,F);b.Dot(x-1,y-2,Y);}
                break;
            case "bulb":
                Lamp(b,2,2,false);b.Edge(3,3,14,14,0xd88650);b.Edge(4,4,12,12,0xae562d);
                b.Box(7,7,6,6,0xc07248);b.Box(8,8,4,4,0x974527);b.Box(9,9,2,2,Y);break;
            case "iron":
                b.Box(2,3,16,14,0x8b8b8a);b.Box(2,2,16,14,0xc9c9c7);b.Box(2,2,16,1,W);
                for(int z=0;z<2;z++)for(int x=0;x<2;x++){b.Box(4+7*x,4+6*z,5,5,S);b.Box(4+7*x,5+6*z,5,4,D);}
                break;
            case "rail":
                for(int z=0;z<3;z++)b.Box(2,3+5*z,16,3,T);
                b.Box(4,2,2,15,G);b.Box(14,2,2,15,G);
                b.Box(7,2,1,15,R);b.Box(12,2,1,15,R);b.Box(8,7,4,4,Y);break;
            case "composter":
                b.Box(3,3,14,14,B);b.Box(3,3,14,2,T);
                for(int i=0;i<3;i++){b.Box(3,7+i*3,14,2,0xb0753d);b.Box(12,7+i*3,5,2,0x804825);}
                break;
            default: MaterialCube(b,kind);break;
        }
        b.Outline();return b.Finish();
    }

    // A small signal path built of original pixel-art parts, shown only on the empty workbench.
    private static BitmapSource Bench(bool on)
    {
        var b=new GridInk(116,46);
        Cube(b,25,18,19,7,0x968579,0x736459,0x554b44,37);
        Cube(b,57,18,19,7,0xb6afa4,0x847f79,0x656162,3);
        Cube(b,89,18,19,7,0xa79c88,0x7c6a55,0x534438,14);
        for(int x=36;x<80;x++){
            int y=26+(x%4==0?1:0);
            b.Box(x,y,1,3,M);b.Dot(x,y,on?0xff5550u:0xdb2118u);
        }
        for(int x=40;x<79;x+=9)b.Box(x,25,3,5,on?F:R);
        b.Box(10,6,22,24,D);b.Box(11,5,21,23,G);b.Box(11,5,17,21,0xf9f5df);
        b.Box(28,7,3,4,W);b.Line(28,5,32,9,1,D);b.Box(29,5,3,2,K);b.Box(31,7,1,1,K);
        b.Box(13,8,11,2,0xbfb99f);b.Box(13,22,14,2,0xc7c0a7);
        b.Line(17,13,14,16,2,M);b.Line(14,16,17,19,2,R);b.Line(23,13,26,16,2,M);b.Line(26,16,23,19,2,R);
        b.Line(22,12,19,20,1,S);
        Cube(b,55,21,10,3,0xf3f0e3,0xb8aaa0,0x8b817b,34);
        Torch(b,51,15,true);Torch(b,60,15,on);
        b.Dot(46,13,F);b.Box(51,10,2,2,Y);b.Dot(55,12,R);
        Cube(b,89,5,13,15,on?0xf2ab52u:0xb0783bu,on?0xd48b3au:0x915128u,0x603719,46);
        b.Line(77,11,88,17,1,0x55301f);b.Line(89,17,101,11,1,0x583423);
        for(int i=0;i<2;i++)for(int j=0;j<2;j++){
            int x=78+i*6,y=13+i*3+j*7;
            for(int side=0;side<2;side++){
                for(int u=0;u<5;u++)for(int v=0;v<6;v++){
                    int m=Math.Min(u,4-u)+Math.Min(v,5-v);
                    uint c=on?(m>2?0xffeb9fu:m>0?0xf7ac43u:0x9a5519u):(m>2?0xd18b42u:m>0?0x985722u:0x623419u);
                    b.Dot(side==0?x+u:177-x-u,y+v+u/2,Shade(c,side==0?0:-22));
                }
            }
        }
        if(on){b.Box(101,4,2,2,Y);b.Dot(105,9,Y);b.Box(78,3,1,3,Y);b.Box(77,4,3,1,Y);}
        b.Outline(0x110f0d);return b.Finish();
    }
}
