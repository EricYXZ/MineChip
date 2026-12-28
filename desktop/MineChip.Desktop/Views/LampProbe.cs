using System.Windows;
using System.Windows.Input;
using System.Windows.Media;
using static MineChip.Desktop.Views.Ui;

namespace MineChip.Desktop.Views;

/// <summary>1:1 row-major display of the selected physical sample, including unlit lamps.</summary>
internal sealed class LampProbe : FrameworkElement
{
    private string _sample="";
    private int _pin, _hover=-1;
    public event Action<int>? Picked;
    public int Pin => _pin;
    public string Bits => _sample;

    public LampProbe()
    {
        Cursor=Cursors.Hand;ClipToBounds=true;
        MouseLeftButtonDown+=(_,e)=>{
            int bit=Hit(e.GetPosition(this));
            if(bit>=0){Picked?.Invoke(bit);e.Handled=true;}
        };
        MouseMove+=(_,e)=>{
            var bit=Hit(e.GetPosition(this));
            if(_hover==bit)return;
            _hover=bit;
            ToolTip=bit<0 || _sample.Length!=256 ? null : $"led[{bit}]   ·   ({bit%16}, {bit/16})   ·   {(_sample[bit]=='1'?"亮":"灭")}";
            InvalidateVisual();
        };
        MouseLeave+=(_,_)=>{_hover=-1;InvalidateVisual();};
    }

    public void Select(string bits,int pin)
    {
        if(bits.Length!=256 || pin is <0 or >255)throw new ArgumentException("无效的方屏位序。");
        _sample=bits;_pin=pin;InvalidateVisual();
    }

    private (double x,double y,double pitch) Grid()
    {
        double pitch=Math.Max(0,Math.Floor((Math.Min(ActualWidth,ActualHeight)-4)/16));
        return (Math.Floor((ActualWidth-16*pitch)/2),Math.Floor((ActualHeight-16*pitch)/2),pitch);
    }
    internal int Hit(Point p)
    {
        var (x,y,pitch)=Grid();
        if(pitch<3 || p.X<x || p.Y<y || p.X>=x+16*pitch || p.Y>=y+16*pitch)return -1;
        return (int)((p.Y-y)/pitch)*16+(int)((p.X-x)/pitch);
    }
    protected override void OnRender(DrawingContext dc)
    {
        var (x,y,pitch)=Grid();
        if(pitch<3 || _sample.Length!=256)return;
        var on=Brush("Warm");var off=Brush("Rule");
        var selected=new Pen(Brush("Accent"),1.5);
        var hover=new Pen(Brush("Sub"),1);
        dc.DrawRectangle(Brush("Canvas"),null,new Rect(x-2,y-2,16*pitch+4,16*pitch+4));
        for(int i=0;i<256;i++)
        {
            var lamp=new Rect(x+(i%16)*pitch+1.5,y+(i/16)*pitch+1.5,pitch-3,pitch-3);
            dc.DrawRoundedRectangle(_sample[i]=='1' ? on : off,null,lamp,1.6,1.6);
            if(i==_pin || i==_hover)
            {
                lamp.Inflate(1,1);
                dc.DrawRoundedRectangle(null,i==_pin ? selected : hover,lamp,2.3,2.3);
            }
        }
    }
}
