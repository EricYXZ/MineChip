using System.Globalization;
using System.Numerics;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using MineChip.Desktop.Views;

namespace MineChip.Desktop.Services;

/// <summary>
/// A synchronous evaluator for MineChip's signed OR/XOR netlist. The same
/// VexRiscv, instruction guard, joystick, trail and lamp RTL is placed in
/// Minecraft. There is deliberately no alternative game engine or frame tape.
/// </summary>
internal sealed class SnakeMachine : ISnakeMachine
{
    private sealed class Model
    {
        public string Format {get;init;}="";
        public string Top {get;init;}="";
        public int Slots {get;init;}
        public int[] Inputs {get;init;}=[];
        public string[] Controls {get;init;}=[];
        public int[] Q {get;init;}=[];
        public int[] D {get;init;}=[];
        public int[][] Gates {get;init;}=[];
        public Dictionary<string,int[]> Taps {get;init;}=[];
        public string[] Words {get;init;}=[];
        public Dictionary<string,string> Sources {get;init;}=[];
        public int Goal {get;init;}
        public string Program_sha256 {get;init;}="";
    }
    private readonly Model _g;
    private readonly byte[] _v, _latched;
    private readonly uint[] _words;
    private readonly int[] _ops;
    private readonly List<SnakeBus> _transactions = new(8);
    private int _mode, _lastPc;
    private uint _lastWord;
    private long _tick,_move;
    public string FirmwareName { get; }
    public SnakeFrame Current { get; private set; }=null!;
    public int Goal => _g.Goal;
    public string ProgramHash {get;}
    public int StateCount=>_g.Q.Length;
    public int Operations=>_g.Gates.Length;
    public IReadOnlyDictionary<string,string> Sources=>_g.Sources;
    public event Action<long,int,int,uint,BigInteger>? EdgeObserved;
    public SnakeMachine(byte[]? firmware=null,string name="snake.S")
    {
        var model=JsonSerializer.Deserialize<Model>(DesktopContext.Resource("snake-machine.json"),
            new JsonSerializerOptions{PropertyNameCaseInsensitive=true}) ?? throw new InvalidDataException("缺少实时 RTL。");
        _g=model;
        if(model.Format!="minechip/snake-rtl-1" || model.Top!="vex_snake" || model.Words.Length!=64 || model.Taps["led"].Length!=256 ||
           model.Q.Length!=model.D.Length || model.Inputs.Length!=40 || model.Slots is <100 or >1_000_000 ||
           !model.Controls.SequenceEqual(["reset","pause","up","right","down","left","wrap","seed"]))
            throw new InvalidDataException("蛇板的端口、状态或指令深度不正确。");
        var present=new bool[model.Slots];
        present[1]=true;
        void Declare(int slot)
        {
            if(slot<=1 || slot>=present.Length || present[slot]) throw new InvalidDataException("逻辑网络编号重复。");
            present[slot]=true;
        }
        void Check(int signed)
        {
            int slot=Math.Abs(signed);
            if(slot==0||slot>=present.Length||!present[slot])throw new InvalidDataException("引用了未驱动的网线。");
        }
        foreach(var pin in model.Inputs.Concat(model.Q)) Declare(pin);
        var ops=new List<int>();
        foreach(var gate in model.Gates)
        {
            if(gate.Length<3||gate[0]<0&&gate.Length!=3)throw new InvalidDataException("非法逻辑节点。");
            ops.Add(gate[0]);ops.Add(gate.Length-1);
            for(int j=1;j<gate.Length;j++){Check(gate[j]);ops.Add(gate[j]);}
            Declare(Math.Abs(gate[0]));
        }
        foreach(int pin in model.D.Concat(model.Taps.Values.SelectMany(x=>x))) Check(pin);
        _ops=ops.ToArray();
        _latched=new byte[model.Q.Length]; _v=new byte[model.Slots];
        if(firmware!=null && firmware.Length!=256) throw new InvalidDataException("需要 64 × 32 位小端 ROM。");
        _words=new uint[64];
        for(int i=0;i<64;i++)
            _words[i]=firmware==null?uint.Parse(model.Words[i],NumberStyles.HexNumber,CultureInfo.InvariantCulture):
                System.Buffers.Binary.BinaryPrimitives.ReadUInt32LittleEndian(firmware.AsSpan(i*4,4));
        ProgramHash=Convert.ToHexString(SHA256.HashData(Encoding.ASCII.GetBytes(string.Concat(_words.Select(n=>$"{n:x8}\n"))))).ToLowerInvariant();
        if(firmware==null && ProgramHash!=model.Program_sha256)throw new InvalidDataException("出厂固件与签核摘要不同。");
        FirmwareName=name;
        Restart(false,false);
    }
    public static SnakeMachine FromDirectory(string directory)
    {
        var receipt=JsonFiles.Read(Path.Combine(directory,"flash.json"));
        var source=receipt.Text("file");
        if(source=="")
        {
            receipt=JsonFiles.Read(Path.Combine(directory,"closure.json"));
            source="snake.S";
        }
        if(receipt.Text("top")!="vex_snake")throw new InvalidDataException("请选择贪吃蛇主板或它的烧录镜像。");
        var image=File.ReadAllBytes(Path.Combine(directory,"firmware","program.bin"));
        var cpu=new SnakeMachine(image,source);
        var signature=receipt.Text("program_sha256",receipt.Get("program_rom").Text("program_sha256"));
        if(cpu.ProgramHash!=signature)throw new InvalidDataException("实体 ROM 读回与机器码不一致。");
        var manifest=JsonFiles.Read(Path.Combine(directory,"exports","implementation.json"));
        if(manifest.Text("top")!="vex_snake"||manifest.Get("ports").Get("program_rom").Text("program_sha256")!=signature)
            throw new InvalidDataException("烧录清单与 ROM 不一致。");
        if(receipt.Text("status")=="CLOSED" && (receipt.Get("program_readback").Text("status")!="PASS"
              || receipt.Get("program_readback").Text("hex_sha256")!=signature))
            throw new InvalidDataException("缺少存档取指存储体的实物回读。");
        if(receipt.Text("status") is "CLOSED" or "LAYOUT_PROVED")
        {
            var files=receipt.Get("phase").List("sources").ToDictionary(s=>s.Text("name"),s=>s.Text("sha256"));
            if(files.Count!=cpu.Sources.Count || !cpu.Sources.All(x=>files.GetValueOrDefault(x.Key)==x.Value))
                throw new InvalidDataException("工程 RTL 与此版交互引擎不同，无法保证等价。");
        }
        return cpu;
    }

    private int Value(int id) => id<0 ? _v[-id]^1 : _v[id];
    private int Read(string tap)
    {
        int value=0;
        var pins=_g.Taps[tap];
        for(int i=0;i<pins.Length;i++) value|=Value(pins[i])<<i;
        return value;
    }
    public BigInteger Lamps()
    {
        BigInteger value=0;
        int i=0;
        foreach(var bit in _g.Taps["led"]) {value|=(BigInteger)(uint)Value(bit)<<i;i++;}
        return value;
    }

    internal int Edge(int switches)
    {
        var address=Read("pc_word");
        var word=_words[address];
        var inputs=_g.Inputs;
        var v=_v;
        for(int i=0;i<8;i++)v[inputs[i]]=(byte)((switches>>i)&1);
        for(int i=0;i<32;i++)v[inputs[8+i]]=(byte)((word>>i)&1);
        // Evaluate each combinational node once in topological order.
        var ops=_ops;
        for(int i=0;i<ops.Length;)
        {
            int target=ops[i++],width=ops[i++];
            int result=Value(ops[i++]);
            if(target<0)v[-target]=(byte)(result^Value(ops[i++]));
            else
            {
                int end=i+width-1;
                while(i<end)result|=Value(ops[i++]);
                v[target]=(byte)result;
            }
        }
        _tick++;
        if(Read("fetch")!=0){ _lastPc=address*4;_lastWord=word; }
        int commit=-1;
        if(Read("transfer")!=0)
        {
            int io=Read("db_addr");
            bool write=Read("write")!=0;
            // The physical pixel aperture uses all eight bits on writes.
            _transactions.Add(new SnakeBus(_tick,-1,write,io,(uint)Read(write?"db_data":"data_in")));
            if(write)commit=io;
        }
        var d=_g.D;var q=_g.Q;
        for(int i=0;i<q.Length;i++)_latched[i]=(byte)Value(d[i]);
        for(int i=0;i<q.Length;i++)v[q[i]]=_latched[i];
        EdgeObserved?.Invoke(_tick,switches,address,word,Lamps());
        return commit;
    }

    private SnakeFrame Frame()
    {
        int len=Read("span")+2;
        return new SnakeFrame(Lamps(),Read("head"),Read("growing")==1||Read("won")==1?-1:Read("food"),
            len,len-3,(SnakeDirection)Read("trail"),Read("dead")!=0,Read("won")!=0,_move,_tick,
            _lastPc,_lastWord,_transactions.TakeLast(10).ToArray());
    }

    public SnakeFrame Restart(bool wrap,bool alternateSeed)
    {
        Array.Clear(_v);_v[1]=1;
        _mode=(wrap?64:0)|(alternateSeed?128:0);
        _tick=0;_move=0;_lastPc=0;_lastWord=0;
        _transactions.Clear();
        for(int i=0;i<512;i++)
            if(Edge(_mode)==0x10c && Read("alive")!=0)return Current=Frame();
        throw new InvalidDataException("这份固件没有向 0x10C 提交开局指令。请选择兼容的贪吃蛇程序。");
    }

    public SnakeFrame Advance(SnakeDirection direction)
    {
        if(Current.Dead||Current.Won)return Current;
        int switches=_mode | (direction switch {SnakeDirection.Up=>4,SnakeDirection.Right=>8,SnakeDirection.Down=>16,SnakeDirection.Left=>32,_=>0});
        _transactions.Clear();
        for(int i=0;i<512;i++)
        {
            int write=Edge(switches);
            if(write==0x10c){_move=0;return Current=Frame();}
            if(write!=0x108)continue;
            _move++;
            for(int j=0;j<129 && Read("growing")!=0;j++)Edge(switches);
            if(Read("growing")!=0)throw new InvalidDataException("食物选择端口未释放总线。");
            return Current=Frame();
        }
        throw new InvalidDataException("512 个板钟周期内未见写屏。请检查固件的 0x108 写操作。");
    }
}
