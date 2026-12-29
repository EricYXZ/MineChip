using System.Globalization;
using System.IO;
using System.Security.Cryptography;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using MineChip.Desktop.Services;
using static MineChip.Desktop.Views.Ui;

namespace MineChip.Desktop.Views;

/// <summary>Orthographic construction in physical XZ coordinates. Only the current floor is drawn.</summary>
internal sealed class LayerPlan : Grid
{
    private readonly ChipScene _scene;
    private readonly int[] _ys;
    private readonly Dictionary<int,List<int>> _rows;
    private readonly HashSet<int> _done=[];
    private readonly string _progress;
    private readonly ComboBox _select;
    private readonly TextBlock _status=Ui.Text("",13,"Sub");
    private readonly TextBlock _part=Ui.Text("",13,"Warm",true,wrap:false);
    private readonly TextBlock _name=Ui.Text("",12,"Sub",true);
    private readonly CheckBox _mark=new(){Content="本层完工",Foreground=Ui.Brush("Main"),VerticalAlignment=VerticalAlignment.Center};
    private readonly Floor _drawing;
    private readonly StackPanel _items=new();
    private readonly Button _prev,_next;
    internal int Level=>_ys[_select.SelectedIndex];
    internal int Done=>_done.Count;
    internal static async Task<LayerPlan> Open(string file,string home,CancellationToken token)
    {
        var prepared=await Task.Run(()=>{
            var scene=ChipScene.Load(file,token);
            var rows=new Dictionary<int,List<int>>();
            for(int i=0;i<scene.Blocks.Count;i++)
            {
                if((i&16383)==0)token.ThrowIfCancellationRequested();
                var b=scene.Blocks[i];
                if(!rows.TryGetValue(b.Y,out var layer))rows[b.Y]=layer=[];
                layer.Add(i);
            }
            using var stream=File.OpenRead(file);
            return(scene,rows,hash:Convert.ToHexString(SHA256.HashData(stream)).ToLowerInvariant());
        },token);
        token.ThrowIfCancellationRequested();
        return new LayerPlan(prepared.scene,prepared.rows,Path.Combine(home,"build","desktop-progress",prepared.hash+".json"));
    }
    private LayerPlan(ChipScene scene,Dictionary<int,List<int>> rows,string progress)
    {
        _scene=scene;_rows=rows;_progress=progress;_ys=rows.Keys.Order().ToArray();
        foreach(var y in JsonFiles.Read(progress,1024*1024).List("done"))
            if(y.TryGetInt32(out var n)&&rows.ContainsKey(n))_done.Add(n);
        _drawing=new Floor(scene,Inspect);
        _select=Pick(_ys.Select(n=>"Y "+n).ToArray(),Math.Max(0,Array.FindIndex(_ys,n=>!_done.Contains(n))));
        _select.Width=92;
        _prev=Button("−",()=>Step(-1),tip:"降低一层  Page Down");
        _next=Button("+",()=>Step(1),tip:"升高一层  Page Up");
        _mark.Click+=(_,_)=>Mark(_mark.IsChecked==true);
        var controls=Horizontal(_prev,_select.Gap(left:4,right:4),_next,
            Button("全图",_drawing.Fit).Gap(left:12),_mark.Gap(left:16));
        var header=Bar("分层施工图","上北下南，向右为东。中继器箭头指向输出，数字为档位。",controls);
        var info=Box(Column(_part,_name.Gap(top:4)),10);
        var side=Column(_status,Button("下一待建层",NextOpen).Gap(top:12),Rule(14),
            Ui.Text("本层材料",15,strong:true),_items,Rule(14),
            Ui.Text("滚轮缩放，拖动平移，点方块查看朝向和完整属性。侦测器箭头指向探测面。",12,"Sub"),
            Ui.Text("施工时保持 RUN 和 CLK 关闭。进度保存在本机工作区。",12,"Warm").Gap(10));
        Children.Add(Rows(Split(Rows(_drawing,null,info),Box(Scroll(side),13),228,12).Gap(0,15,17,17),header));
        _select.SelectionChanged+=(_,_)=>Refresh();
        PreviewKeyDown+=(_,e)=>{
            if(e.Key is Key.PageDown or Key.PageUp){Step(e.Key==Key.PageDown?-1:1);e.Handled=true;}
        };
        Refresh();
    }

    internal void Mark(bool done)
    {
        if(done)_done.Add(Level);else _done.Remove(Level);
        try
        {
            JsonFiles.AtomicWrite(_progress,JsonSerializer.Serialize(new{format="minechip/layer-progress-1",done=_done.Order()}));
        }
        catch(Exception e)when(e is IOException or UnauthorizedAccessException)
        {
            if(done)_done.Remove(Level);else _done.Add(Level);
            Notify(this,"未保存施工进度。"+e.Message);
        }
        Totals();
    }
    internal void Step(int n)=>_select.SelectedIndex=Math.Clamp(_select.SelectedIndex+n,0,_ys.Length-1);
    private void NextOpen()
    {
        for(int offset=1;offset<_ys.Length;offset++)
        {
            int i=(_select.SelectedIndex+offset)%_ys.Length;
            if(!_done.Contains(_ys[i])){_select.SelectedIndex=i;return;}
        }
    }
    private void Totals()
    {
        _mark.IsChecked=_done.Contains(Level);
        _status.Text=$"已完成 {_done.Count:N0} / {_ys.Length:N0} 层\n{_done.Sum(y=>_rows[y].Count):N0} / {_scene.Blocks.Count:N0} 个方块";
    }
    private void Refresh()
    {
        _prev.IsEnabled=Level!=_ys[0];_next.IsEnabled=Level!=_ys[^1];
        Totals();
        var entries=_rows[Level];_drawing.SetLayer(entries);
        _items.Children.Clear();
        foreach(var group in entries.GroupBy(i=>_scene.Materials[_scene.Blocks[i].State].Name).OrderByDescending(g=>g.Count()))
        {
            var label=BlockInventory.Label(group.Key);
            var item=Horizontal(BlockArt.Icon(label.Sprite,19),Ui.Text(label.Label,12.5).Gap(left:7));
            var line=Split(item,Ui.Text(group.Count().ToString("N0"),13,"Main",true),gap:6);
            line.ToolTip=group.Key;
            _items.Children.Add(line.Gap(6,4));
        }
    }
    private void Inspect(ChipScene.Block b)
    {
        var m=_scene.Materials[b.State];
        string pin=_scene.Pins.GetValueOrDefault((b.X,b.Y,b.Z),"");
        _part.Text=$"X {b.X}    Y {b.Y}    Z {b.Z}    ·    {BlockInventory.Label(m.Name).Label}    {pin}";
        _name.Text=m.State;
    }

    private sealed class Floor:FrameworkElement
    {
        private readonly ChipScene _scene;
        private readonly Action<ChipScene.Block> _inspect;
        private readonly Dictionary<ushort,SolidColorBrush> _inks=[];
        private readonly Dictionary<ushort,System.Windows.Media.Imaging.BitmapSource> _faces=[];
        private readonly Typeface _face=new("Consolas, Microsoft YaHei UI");
        private List<int> _indices=[];
        private int _chosen=-1;
        private Point _start;
        private bool _drag;
        private double _zoom=1,_dx,_dz,_unit,_x,_z;

        internal Floor(ChipScene scene,Action<ChipScene.Block> inspect)
        {
            _scene=scene;_inspect=inspect;ClipToBounds=true;Focusable=true;
            RenderOptions.SetBitmapScalingMode(this,BitmapScalingMode.NearestNeighbor);
            MouseWheel+=(_,e)=>{
                double old=_zoom;
                _zoom=Math.Clamp(old*(e.Delta>0?1.4:1/1.4),1,96);
                var p=e.GetPosition(this);
                _dx=(p.X-ActualWidth/2-13)*(1-_zoom/old)+_dx*_zoom/old;
                _dz=(p.Y-ActualHeight/2-7)*(1-_zoom/old)+_dz*_zoom/old;
                if(_zoom==1)_dx=_dz=0;
                InvalidateVisual();e.Handled=true;
            };
            MouseLeftButtonDown+=(_,e)=>{Focus();_start=e.GetPosition(this);_drag=false;CaptureMouse();};
            MouseMove+=(_,e)=>{
                if(!IsMouseCaptured)return;
                var p=e.GetPosition(this);
                if(!_drag&&(p-_start).Length<4)return;
                _drag=true;_dx+=p.X-_start.X;_dz+=p.Y-_start.Y;_start=p;InvalidateVisual();
            };
            MouseLeftButtonUp+=(_,e)=>{
                ReleaseMouseCapture();
                if(_drag||_unit<=0)return;
                var p=e.GetPosition(this);
                int x=(int)Math.Floor((p.X-_x)/_unit)+_scene.MinX,z=(int)Math.Floor((p.Y-_z)/_unit)+_scene.MinZ;
                int id=_indices.FirstOrDefault(i=>_scene.Blocks[i].X==x&&_scene.Blocks[i].Z==z,-1);
                if(id<0)return;
                _chosen=id;_inspect(_scene.Blocks[id]);InvalidateVisual();
            };
        }
        internal void SetLayer(List<int> indices)
        {
            _indices=indices;_chosen=indices.FirstOrDefault(i=>_scene.Materials[_scene.Blocks[i].State].Shape==ChipScene.Shape.Repeater,indices[0]);
            _inspect(_scene.Blocks[_chosen]);InvalidateVisual();
        }
        internal void Fit(){_zoom=1;_dx=_dz=0;InvalidateVisual();}
        protected override void OnRender(DrawingContext dc)
        {
            double w=ActualWidth,h=ActualHeight;
            if(w<80||h<68)return;
            dc.DrawRectangle(Ui.Brush("Canvas"),null,new Rect(0,0,w,h));
            _unit=Math.Min(86,Math.Min(64,Math.Min((w-78)/_scene.SpanX,(h-56)/_scene.SpanZ))*_zoom);
            _x=(w-_scene.SpanX*_unit)/2+13+_dx;_z=(h-_scene.SpanZ*_unit)/2+7+_dz;
            var dpi=VisualTreeHelper.GetDpi(this).PixelsPerDip;
            void Label(string value,double x,double y,Brush color,double size=12)
            {
                var t=new FormattedText(value,CultureInfo.InvariantCulture,FlowDirection.LeftToRight,_face,size,color,dpi);
                dc.DrawText(t,new Point(x-t.Width/2,y-t.Height/2));
            }
            double X(int x)=>_x+(x-_scene.MinX)*_unit;
            double Z(int z)=>_z+(z-_scene.MinZ)*_unit;
            int strideX=Math.Max(1,(int)Math.Ceiling(37/_unit)),strideZ=Math.Max(1,(int)Math.Ceiling(18/_unit));
            var border=new Pen(Ui.Brush("Rule"),.65);
            int ax=Math.Max(0,(int)Math.Floor((41-_x)/_unit)),az=Math.Max(0,(int)Math.Floor((25-_z)/_unit));
            int bx=Math.Min(_scene.SpanX,(int)Math.Ceiling((w-_x)/_unit)),bz=Math.Min(_scene.SpanZ,(int)Math.Ceiling((h-_z)/_unit));
            int grid=Math.Max(1,(int)Math.Ceiling(4/_unit));
            dc.PushClip(new RectangleGeometry(new Rect(41,25,w-41,h-25)));
            for(int a=ax;a<=bx;a+=grid)dc.DrawLine(border,new(_x+a*_unit,_z),new(_x+a*_unit,_z+_scene.SpanZ*_unit));
            for(int b=az;b<=bz;b+=grid)dc.DrawLine(border,new(_x,_z+b*_unit),new(_x+_scene.SpanX*_unit,_z+b*_unit));
            foreach(int i in _indices)
            {
                var b=_scene.Blocks[i];
                double x=X(b.X),z=Z(b.Z);
                if(x+_unit<41||z+_unit<25||x>w||z>h)continue;
                var m=_scene.Materials[b.State];
                if(!_inks.TryGetValue(b.State,out var brush))
                {
                    uint c=m.Tint;
                    brush=new SolidColorBrush(Color.FromArgb(m.Shape==ChipScene.Shape.Glass?(byte)125:(byte)255,
                        (byte)(c>>16),(byte)(c>>8),(byte)c));brush.Freeze();_inks[b.State]=brush;
                }
                var tile=new Rect(x+1,z+1,Math.Max(1,_unit-2),Math.Max(1,_unit-2));
                if(_unit<12||m.Shape==ChipScene.Shape.Glass)dc.DrawRectangle(brush,null,tile);
                else
                {
                    if(!_faces.TryGetValue(b.State,out var icon))
                        _faces[b.State]=icon=BlockArt.TopFace(m);
                    dc.DrawImage(icon,tile);
                }
                if(_unit<13)continue;
                bool diode=m.Shape is ChipScene.Shape.Repeater or ChipScene.Shape.Comparator;
                string label=m.State.Contains("facing=")||diode?"↑→↓←⊙⊗"[diode?(m.Facing+2)%4:m.Facing].ToString():
                    m.Shape switch{ChipScene.Shape.Lamp=>"L",ChipScene.Shape.Torch=>"T",ChipScene.Shape.Bulb=>"B",_=>""};
                if(m.Shape==ChipScene.Shape.Repeater&&_unit>=18)label+=m.Variant;
                if(label.Length>0)
                {
                    var size=Math.Clamp(_unit*.46,11,26);
                    if(!diode)Label(label,x+_unit/2+1,z+_unit/2+1,Brushes.Black,size);
                    Label(label,x+_unit/2,z+_unit/2,diode?Brushes.Black:Brushes.White,size);
                }
            }
            if(_chosen>=0)
            {
                var chosen=_scene.Blocks[_chosen];
                dc.DrawRectangle(null,new Pen(Ui.Brush("Warm"),2),new Rect(X(chosen.X),Z(chosen.Z),_unit,_unit));
            }
            dc.Pop();
            for(int a=(ax+strideX-1)/strideX*strideX;a<bx;a+=strideX)
            {
                var pos=_x+(a+.5)*_unit;
                if(pos>55&&pos<w-12)Label((_scene.MinX+a).ToString(),pos,13,Ui.Brush("Sub"));
            }
            for(int b=(az+strideZ-1)/strideZ*strideZ;b<bz;b+=strideZ)
            {
                var pos=_z+(b+.5)*_unit;
                if(pos>30&&pos<h-7)Label((_scene.MinZ+b).ToString(),20,pos,Ui.Brush("Sub"));
            }
            Label("Z↓ X→",21,13,Ui.Brush("Sub"));
        }
    }
}
