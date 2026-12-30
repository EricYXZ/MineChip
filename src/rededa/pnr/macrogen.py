"""Parameterized, reusable Minecraft hard memories, with a detachable fixture.

Local +Z is signal flow. A conductor on the north plane is a macro input,
a conductor on the south plane is an output. No lever, lamp, clock source
or gallery belongs to a master. Both data and timing adapters are physical.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import re
import tempfile
import zipfile
from dataclasses import dataclass
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from .. import lvs,formal,rom,sram,meminfer,padcheck
from .die import Geometry
from ..export import dump
from .layout import LAMP

GENERIC_RAM="""module rededa_sram #(
    parameter integer DEPTH=16, WIDTH=8
) (
    input wire clk, we,
    input wire [$clog2(DEPTH)-1:0] addr,
    input wire [WIDTH-1:0] din,
    output reg [WIDTH-1:0] dout
);
    reg [WIDTH-1:0] mem [0:DEPTH-1];
    always @(posedge clk) begin
        if (we && addr < DEPTH) mem[addr] <= din;
    end
    integer r;
    always @* begin
        dout = {WIDTH{1'b0}};
        for (r=0; r<DEPTH; r=r+1)
            if (addr == r) dout = mem[r];
    end
endmodule
"""


def sram_model(name,depth,width):
    # Keep the fixed model compatible with plain Verilog as well as SV.
    aw=(depth-1).bit_length()
    return f"""module {name}(
    input wire clk, we, input wire [{aw-1}:0] addr,
    input wire [{width-1}:0] din, output reg [{width-1}:0] dout
);
    reg [{width-1}:0] mem [0:{depth-1}];
    always @(posedge clk)
        if (we && addr < {depth}) mem[addr] <= din;
    integer r;
    always @* begin
        dout = {width}'b0;
        for (r=0; r<{depth}; r=r+1)
            if (addr == r) dout = mem[r];
    end
endmodule
"""


@dataclass(frozen=True)
class Spec:
    kind:str
    depth:int
    width:int
    name:str=''
    words:tuple=()

    def __post_init__(self):
        if self.kind not in ('rom','sram','sram_1r1w','sram_2r1w'):raise ValueError('expected rom, sram, sram_1r1w or sram_2r1w')
        if (type(self.depth) is not int or type(self.width) is not int or self.depth<2 or self.width<1):
            raise ValueError('DEPTH >= 2 and WIDTH >= 1 are required')
        if self.depth>4096 or self.width>512 or self.depth*self.width>65536:
            raise ValueError('single macro exceeds the 65536-bit / 4096-row / 512-bit port safety budget')
        if not self.name:object.__setattr__(self,'name',f'{self.kind}_{self.depth}x{self.width}')
        if not re.fullmatch('[a-zA-Z_][a-zA-Z_0-9]*',self.name) or re.fullmatch(r'(?:minechip|rededa)_(?:sram|rom|sram_1r1w|sram_2r1w)',self.name):
            raise ValueError('invalid or reserved master name')
        if self.kind=='rom':
            if len(self.words)!=self.depth:raise ValueError('ROM depth and image length differ')
            rom._image(self.words,self.width)
        elif self.words:raise ValueError('uninitialized SRAM does not take a ROM image')

    @property
    def descriptor(self):
        return dict(module=self.name,kind=self.kind,depth=self.depth,width=self.width)

    @property
    def model(self):
        if self.kind=='rom':return rom.verilog(self.words,self.width,top=self.name)
        if self.kind=='sram_2r1w':
            from .. import multiport
            return multiport.model(self.name,self.depth,self.width)
        if self.kind=='sram_1r1w':
            from .. import dualport
            return dualport.model(self.name,self.depth,self.width)
        return sram_model(self.name,self.depth,self.width)


def from_dict(item,base):
    if not isinstance(item,dict):raise ValueError('invalid memory specification')
    depth,width=item['depth'],item['width']
    if type(depth) is not int or type(width) is not int:raise ValueError('integer depth and width required')
    words=item.get('words',())
    if 'image' in item:
        if words:raise ValueError('provide either words or image')
        words=rom.read_mem(Path(base)/item['image'],width,depth=depth,radix=item.get('radix',16))
    if isinstance(words,list):
        words=[int(i,0) if isinstance(i,str) else i for i in words]
    return Spec(item['kind'].lower(),depth,width,item.get('module') or item.get('name',''),tuple(words))


def describe(item):
    if isinstance(item,Spec):return item
    return from_dict(item,Path.cwd())


def rotate(text,turn=0,mirror=False):
    dirs=['north','east','south','west']
    def direction(m):
        f=dirs[(dirs.index(m[1])+turn)%4]
        return 'facing='+({'west':'east','east':'west'}.get(f,f) if mirror else f)
    return re.sub(r'facing=(north|east|south|west)',direction,text)


def pins_of(p):
    from ..export.macro_export import _bus, _ports

    spec = dict(kind=p.spec.kind, width=p.spec.width, address_bits=max(1, (p.spec.depth - 1).bit_length()))
    roles = {name: role for port, width, _, role in _ports(spec) for name in _bus(port, width)}
    return [dict(name=n,direction=k,use=roles[n],position=q,socket=q,face=f)
            for k,f,table in (('input','north',p.inputs),('output','south',p.outputs)) for n,q in table.items()]


def make(spec):
    """Emit a bare legal master; height and all landing sites are independent
    of the ROM contents. Preserve propagation on unused and constant pins."""
    spec=describe(spec);d,w=spec.depth,spec.width
    if spec.kind=='sram_2r1w':
        from .. import multiport
        return multiport.make(spec)
    if spec.kind=='sram_1r1w':
        from .. import dualport
        return dualport.make(spec)
    inputs,outputs,states=meminfer.interface(d,w)
    isram=spec.kind=='sram'
    p=Geometry(clock='clk' if isram else None,base=0)
    p.spec=spec
    if isram:
        abi=SimpleNamespace(clock='clk',state=dict.fromkeys(states),inputs=inputs[:-1],outputs=outputs)
        raw=sram.Array(abi,p.pdk,d,w,base=13)
        def transform(q):
            x,y,z=q
            return x-raw.low[0],y,z+14
        holes=set(raw.inputs.values())
        for q,b in raw.blocks.items():
            if q in holes:continue
            p.tag=raw.tags[q];p.role=raw.classes[q]
            p.put(transform(q),p.palette['gate'] if b==LAMP else b)
        p.registers={k:{a:transform(q) for a,q in reg.items()} for k,reg in raw.registers.items()}
        p.sram=dict(raw.sram)
        input_sites={s:transform((x,y,z+1)) for s,(x,y,z) in raw.inputs.items()}
        output_sites={n:transform(q) for n,q in raw.outputs.items()}
        top=20
        raw_cells=raw.cells
        raw_stages=raw.stages
        raw_vias=raw.vias
    else:
        raw=rom.make(list(spec.words),w,base=4,top=spec.name,compress=False,fixed=True)
        def transform(q):
            x,y,z=q
            return raw['high'][2]-z,y,x+4
        for x,y,z,b,tag,role in raw['blocks']:
            if b.startswith('lever') or b==LAMP:continue
            p.tag=tag;p.role=role
            p.put(transform((x,y,z)),rotate(b,turn=1))
        input_sites={k['name']:transform(k['socket']) for k in raw['pads'] if k['kind']=='input'}
        output_sites={k['name']:transform(k['socket']) for k in raw['pads'] if k['kind']=='output'}
        top=12
        raw_cells=raw['cells']
        raw_stages=raw['stages']
        raw_vias=raw['vias']
    for c in raw_cells:p.cells.append({**c,'pos':transform(c['pos'])})
    for s in raw_stages:p.stages.append(dict(s))
    for v in raw_vias:p.vias.append({**v,'start':transform(v['start']),'end':transform(v['end'])})
    for name,q in input_sites.items():
        x,h,z=q
        p.tag='IN.'+name;p.role='clock' if name==p.clock else 'pad_in'
        pin=x,0,0
        material='clock' if name==p.clock else 'input'
        p.solid(pin,material)
        launch=p.up(pin,h,material)
        p.route(launch,q,material)
        p.inputs[name]=pin
    for name,q in output_sites.items():
        p.tag='OUT.'+name;p.role='pad_out'
        p.outputs[name]=p.up(q,top-q[1],'gate')
    p.refresh()
    if p.low!=(0,0,0) or any(pos[2]!=p.high[2] for pos in p.outputs.values()):
        raise ValueError(f'macro is not normalized: {p.low} {p.high}')
    p.plan.c.inputs={n:None for n in p.inputs if n!=p.clock}
    p.plan.c.outputs=dict.fromkeys(p.outputs)
    p.plan.c.state=dict.fromkeys(p.registers)
    return p


def fixture(master):
    """Clip one external lever to each inlet, one lamp to each outlet."""
    from ..clocktree import pad
    a=master
    p=Geometry(clock=a.clock,base=0)
    p.blocks=dict(a.blocks);p.classes=dict(a.classes);p.tags=dict(a.tags)
    p.registers=a.registers;p.stages=a.stages;p.vias=a.vias;p.cells=a.cells
    if a.clock:p.sram=dict(a.sram)
    for n,s in a.inputs.items():
        q=s[0],s[1],s[2]-1
        p.tag='FIX.'+n;p.role='pad_in'
        p.put(q,'lever[face=wall,facing=north]')
        p.inputs[n]=q
        pad(p,n,'clock' if n==p.clock else 'input',q,s,'north')
    for n,s in a.outputs.items():
        q=s[0],s[1],s[2]+1
        p.tag='FIX.'+n;p.role='pad_out'
        p.put(q,LAMP);p.outputs[n]=q
        pad(p,n,'output',q,s,'south')
    p.refresh()
    return p


def abstract(p,phy=None):
    if phy is None:
        f=fixture(p)
        phy=lvs.extract(vars(f),f.blocks)
        padcheck.verify(vars(f),phy)
    delay=phy.stats['delay_rt']
    spec=p.spec
    box=dict(low=p.low,high=p.high)
    timing=dict(read_rt=delay,period_rt=2*(delay+12) if p.clock else 0,
                setup_rt=delay+6 if p.clock else 0,hold_rt=delay+6 if p.clock else 0,
                clock_to_q_rt=delay if p.clock else 0)
    if p.clock:timing.update(pulse_width_rt=phy.stats['cts']['pulse_width_rt'])
    return dict(format='rededa/abstract-1',name=spec.name,kind=spec.kind,**box,size=p.size,
                width=spec.width,depth=spec.depth,address_bits=(spec.depth-1).bit_length(),
                pins=pins_of(p),obstructions=[box],core=box,die=box,timing=timing,materials=dict(
                    Counter(b.split('[')[0] for b in p.blocks.values())),
                placement=dict(halo=1,orientations=['R0','MY'],pin_pitch=2),
                behavior=dict(read='asynchronous',write='posedge' if p.clock else None,
                    invalid_address='read zero, ignore writes',initial_state='power-up fixture zero' if p.clock else 'fixed mask'),
                area=p.area,volume=p.volume,blocks=len(p.blocks))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def generate(spec,out,*,exports=True,timeout_ms=60000,proof_engine='redproof-native'):
    spec=describe(spec)
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    if (out/'manifest.json').exists():raise ValueError('choose a fresh destination for this macro')
    p=make(spec);f=fixture(p)
    phy=lvs.extract(vars(f),f.blocks)
    pins=padcheck.verify(vars(f),phy)
    raw=abstract(p,phy)
    raw['brand']='MineChip'
    dump(out/'abstract.json',raw)
    dump(out/'layout.json',p.layout(spec.name))
    dump(out/'fixture.json',dict(inputs=f.inputs,outputs=f.outputs,pads=f.pads))
    dump(out/'physical.json',phy.graph)
    model=out/(spec.name+'.sv')
    model.write_text(spec.model,encoding='utf8')
    if spec.kind=='rom':
        (out/'image.hex').write_text(''.join(f'{v:0{(spec.width+3)//4}x}\n' for v in spec.words),encoding='ascii')
    proof=formal.prove(model,spec.name,phy.graph,out/'formal',timeout_ms=timeout_ms,proof_engine=proof_engine)
    if proof['status']!='PROVED':raise ValueError(f"macro equivalence {proof['status']} in {out/'formal'}")
    if exports:
        from .. import macro_export,macro_view
        from minechip.paths import desktop_mode
        macro_export.render(out)
        if not desktop_mode():
            macro_view.render(out)
    files={path.relative_to(out).as_posix():digest(path) for path in sorted(out.rglob('*')) if path.is_file()}
    result=dict(format='rededa/library-1',**spec.descriptor,files=files,proof=proof['status'],
                pins=pins['contacts'],size=p.size,blocks=len(p.blocks))
    dump(out/'manifest.json',result)
    return result


def load(path):
    """Bind an existing master without generating new internal geometry."""
    folder=Path(path)
    if folder.is_file():folder=folder.parent
    read=lambda key:json.loads((folder/key).read_text(encoding='utf-8-sig'))
    manifest=read('manifest.json')
    if manifest.get('format')!='rededa/library-1' or manifest['proof']!='PROVED':
        raise ValueError('expected a verified memory master')
    files=manifest['files']
    name=manifest['module']
    required=['layout.json','abstract.json','formal/equivalence.json','physical.json',name+'.sv']
    if manifest['kind']=='rom':required.append('image.hex')
    for file in required:
        f=(folder/file).resolve()
        if not f.is_relative_to(folder.resolve()) or digest(f)!=files.get(file):
            raise ValueError('missing or changed memory view: '+file)
    words=() if manifest['kind']!='rom' else tuple(rom.read_mem(folder/'image.hex',manifest['width']))
    spec=Spec(manifest['kind'],manifest['depth'],manifest['width'],name,words)
    if (folder/(name+'.sv')).read_text(encoding='utf8')!=spec.model:
        raise ValueError('memory definition differs from the qualified model')
    data=read('layout.json')
    p=Geometry(clock=data['clock'],base=0)
    p.spec=spec
    for x,y,z,b,tag,role in data['blocks']:
        p.tag=tag;p.role=role;p.put((x,y,z),b)
    p.inputs={k:tuple(v) for k,v in data['inputs'].items()}
    p.outputs={k:tuple(v) for k,v in data['outputs'].items()}
    p.registers={n:{k:tuple(q) for k,q in r.items()} for n,r in data['registers'].items()}
    if p.clock:p.sram=data['sram']
    p.stages=data['stages'];p.cells=data['cells'];p.vias=data['vias']
    p.refresh()
    p.plan.c.inputs={n:None for n in p.inputs if n!=p.clock}
    p.plan.c.outputs=dict.fromkeys(p.outputs);p.plan.c.state=dict.fromkeys(p.registers)
    f=fixture(p)
    phy=lvs.extract(vars(f),f.blocks)
    padcheck.verify(vars(f),phy)
    if json.loads(json.dumps(phy.graph))!=read('physical.json'):
        raise ValueError('altered memory graph')
    saved=read('abstract.json')
    actual=abstract(p,phy)
    if saved.get('brand')=='MineChip':actual['brand']='MineChip'
    if json.loads(json.dumps(actual))!=saved:
        raise ValueError('memory abstraction mismatch')
    return p


def library(specs,path,**kw):
    """Generate a size sweep into one reusable physical library."""
    root=Path(path);root.mkdir(parents=True,exist_ok=True)
    specs=[describe(item) for item in specs]
    selected=kw.get('proof_engine')
    for spec in specs:
        out=root/spec.name
        if (out/'manifest.json').is_file():
            if load(out).spec!=spec:raise ValueError('library name collision: '+spec.name)
            proof=json.loads((out/'formal/equivalence.json').read_bytes())
            selected=formal.engine_for(proof,selected)
    kw['proof_engine']=selected if selected is not None else 'redproof-native'
    if kw['proof_engine'] not in formal.PROOF_ENGINES:raise ValueError('invalid proof engine')
    previous=root/'library.json'
    if previous.exists():
        catalog=json.loads(previous.read_bytes())
        if (catalog.get('format')!='rededa/catalog-1' or
            [s['module'] for s in catalog['masters']]!=[s.name for s in specs] or
            any(not (root/s.name/'manifest.json').is_file() for s in specs)):
            raise ValueError('choose a fresh --out for a different macro catalogue')
    entries=[]
    for spec in specs:
        out=root/spec.name
        if (out/'manifest.json').is_file():
            entry=json.loads((out/'manifest.json').read_text(encoding='utf8'))
        else:entry=generate(spec,out,**kw)
        entries.append(dict(**spec.descriptor,size=entry['size'],blocks=entry['blocks'],
                                 path=spec.name,manifest_sha256=digest(out/'manifest.json')))
    if previous.exists():
        if entries!=catalog['masters']:raise ValueError('changed macro catalogue, choose a fresh --out')
    else:dump(previous,dict(format='rededa/catalog-1',masters=entries))
    return entries


def bundle(folder):
    """Export exactly the verified master views as a reusable library."""
    root=Path(folder).resolve()
    descriptor=root/'library.json'
    data=json.loads(descriptor.read_text(encoding='utf8'))
    if data.get('format')!='rededa/catalog-1':raise ValueError('not a macro catalog')
    keep=[descriptor]
    for m in data['masters']:
        path=(root/m['path']).resolve()
        if not path.is_relative_to(root) or digest(path/'manifest.json')!=m['manifest_sha256']:
            raise ValueError('unverified macro directory')
        files=json.loads((path/'manifest.json').read_text(encoding='utf8'))['files']
        keep.append(path/'manifest.json')
        for name,sha in files.items():
            f=(path/name).resolve()
            if not f.is_relative_to(path) or not f.is_file() or digest(f)!=sha:
                raise ValueError('invalid macro view: '+name)
            keep.append(f)
    target=root/'exports'/'macros.zip'
    target.parent.mkdir(exist_ok=True)
    if target.parent.resolve()!=target.parent:raise ValueError('redirected export directory')
    with tempfile.TemporaryDirectory(dir=target.parent) as stage:
        ready=Path(stage)/target.name
        with zipfile.ZipFile(ready,'w',zipfile.ZIP_DEFLATED,compresslevel=6) as z:
            for f in sorted(set(keep)):z.write(f,f.relative_to(root).as_posix())
        with zipfile.ZipFile(ready) as z:
            if z.testzip() is not None:raise ValueError('macro library failed CRC')
        ready.replace(target)
    return target


def main(args=None):
    parser=argparse.ArgumentParser(prog='minechip macro')
    parser.add_argument('kind',choices=['rom','sram','sram_1r1w','sram_2r1w','library'])
    parser.add_argument('--depth',type=int)
    parser.add_argument('--width',type=int)
    parser.add_argument('--name',default='')
    parser.add_argument('--image',type=Path)
    parser.add_argument('--radix',type=int,choices=[2,16],default=16)
    parser.add_argument('--spec',type=Path)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--timeout-ms',type=int,default=60000)
    parser.add_argument('--proof-engine',choices=formal.PROOF_ENGINES,default='redproof-native')
    o=parser.parse_args(args)
    if o.kind=='library':
        if not o.spec:parser.error('library requires --spec <JSON list>')
        data=json.loads(o.spec.read_text(encoding='utf-8-sig'))
        entries=library([from_dict(i,o.spec.parent) for i in data],o.out,timeout_ms=o.timeout_ms,proof_engine=o.proof_engine)
    else:
        if not o.width or not o.depth:parser.error('specify --width and --depth')
        if o.kind=='rom' and not o.image:parser.error('ROM needs --image file.hex')
        if o.kind!='rom' and o.image:parser.error('SRAM is uninitialized')
        words=tuple(rom.read_mem(o.image,o.width,depth=o.depth,radix=o.radix)) if o.image else ()
        spec=Spec(o.kind,o.depth,o.width,o.name,words)
        entries=[generate(spec,o.out,timeout_ms=o.timeout_ms,proof_engine=o.proof_engine)]
    for entry in entries:print(entry['module'],entry['size'],entry['blocks'],'PROVED',o.out)
