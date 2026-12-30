"""One-port, asynchronous-read, rising-edge SRAM compiler.

The macro uses one physical memory repeater per bit. A single-edge pulse
opens the selected word line for a bounded aperture. All data paths are
level-coded and all registers are read directly, including during reload.
"""
from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace

from .layout import TORCH,LAMP
from ..voxel import Chip
from ..clocktree import pad,straight,EAST,WEST,SOUTH
from .. import constraints,memrtl,rtl,formal,lvs,emission,patterns
from ..export import dump


def port(bus,i,width):
    return bus if width==1 else f'{bus}[{i}]'


class Array(Chip):
    """4 × 4 pitch. Read bit lines are above the storage plane.
    Write bit lines are below it. Address and timing share no crosspoints.
    """
    def __init__(self,c,pdk,words,bits,base=76):
        self.plan=SimpleNamespace(c=c)
        self.pdk=pdk
        self.palette=pdk['palette']
        self.base=base
        self.blocks={};self.tags={};self.classes={}
        self.inputs={};self.outputs={};self.pads=[];self.registers={}
        self.oscillator=None
        self.cells=[];self.vias=[];self.events=[]
        self.stages=[dict(stage=i,y=base+d,axis=k,nets=[]) for i,(d,k) in enumerate(
            [(-9,'I/O'),(-7,'Z'),(-5,'X'),(-4,'Z'),(-2,'X'),(0,'Q'),(2,'X'),(4,'Z')])]
        self.words=words;self.bits=bits
        self.clock=c.clock
        self.sram=dict(mode='1RW',words=words,bits=bits,storage='locked_repeater',
            sense='asynchronous',write='positive_aperture',pitch=[4,4])
        self.east=4*(bits-1)+2
        self.south=4*(words-1)
        self.control()
        self.address()
        for b in range(bits):self.data(b)
        for r in range(words):
            self.row(r)
            for b in range(bits):self.bit(r,b)
        self.inputs={n:self.inputs[n] for n in [*c.inputs,c.clock]}
        self.outputs={n:self.outputs[n] for n in c.outputs}
        self.refresh()

    def pin_in(self,x,h,name,kind='input'):
        self.tag='IN.'+name
        self.role='pad_in' if kind=='input' else kind
        s=(x,h,-8)
        p=(x,h,-9)
        self.put(p,'lever[face=wall,facing=north]')
        self.solid(s,'input' if kind=='input' else 'clock')
        self.inputs[name]=p
        pad(self,name,kind,p,s,'north')
        return s

    def wire(self,a,b,k):
        self.solid(b,k)
        straight(self,a,b,k,{'x':'support_x','z':'support_z',
                     'clock':'support_clock','register':'support_register'}[k])

    def via(self,x,h,z,k='join',label='vertical_inverter'):
        self.put((x,h+1,z),TORCH)
        self.solid((x,h+2,z),k)
        self.vias.append(dict(stage=(h+9-self.base)//2+1,src=self.tag,dst=self.tag,
                            kind=label,start=(x,h,z),end=(x,h+2,z)))

    def control(self):
        y=self.base
        # A strong merge realizes (~clk | delayed clk). The only other
        # driver is a torch mounted *on* the merge, giving one positive
        # pulse per rising edge. A falling edge never opens a word.
        x=-6;h=y-9
        self.pin_in(x,h,self.clock,'clock')
        self.tag='CLK.PULSE';self.role='clock'
        self.wall_torch((x,h,-7),SOUTH)
        self.diode((x,h,-6),SOUTH,'support_clock')
        self.diode((x+1,h,-8),EAST,'support_clock')
        self.solid((x+2,h,-8),'clock')
        for z in (-7,-6):self.diode((x+2,h,z),SOUTH,'support_clock',delay=4)
        self.solid((x+2,h,-5),'clock')
        self.diode((x+1,h,-5),WEST,'support_clock')
        self.solid((x,h,-5),'clock')
        self.via(x,h,-5,'clock','posedge_pulse')
        self.wire((x,h+2,-5),(x,h+2,-2),'clock')
        self.wire((x,h+2,-2),(x,h+2,self.south),'clock')
        we=self.pin_in(-8,y-7,'we')
        self.role='z'
        self.wire(we,(-8,y-7,self.south),'z')

    def address(self):
        y=self.base
        n=(self.words-1).bit_length()
        for i in range(n):
            x=-14-4*i
            self.pin_in(x,y-9,port('addr',i,n))
            self.role='gate'
            self.via(x,y-9,-8,'gate','literal')
            self.wall_torch((x+1,y-9,-8),EAST)
            self.solid((x+1,y-8,-8),'gate')
            self.wall_torch((x+2,y-8,-8),EAST)
            self.solid((x+2,y-7,-8),'gate')
            self.role='z'
            for a in (x,x+2):self.wire((a,y-7,-8),(a,y-7,self.south),'z')

    def data(self,b):
        x=4*b;y=self.base
        src=self.pin_in(x,y-4,port('din',b,self.bits))
        self.role='z'
        self.wire(src,(x,y-4,self.south),'z')
        name=port('dout',b,self.bits)
        self.tag='OUT.'+name;self.role='pad_out'
        lamp=(x,y+4,self.south+4)
        self.put(lamp,LAMP)
        pad(self,name,'output',lamp,lamp,'south')
        self.outputs[name]=lamp
        self.solid((x,y+4,2),'gate')
        straight(self,(x,y+4,2),lamp,'z','support_z')

    def row(self,r):
        y=self.base;z=4*r
        n=(self.words-1).bit_length()
        self.tag=f'SEL[{r}]';self.role='join'
        taps={-14-4*i+2*((r>>i)&1) for i in range(n)}
        for a in sorted(taps|{-6,-8}):
            self.put((a,y-6,z),TORCH)
        start=min(taps)
        self.solid((start,y-5,z),'join')
        self.wire((start,y-5,z),(-6,y-5,z),'x')
        # Branch before the last two inputs (WE and clock pulse).
        self.role='gate'
        x=-10
        for h in (y-5,y-3,y-1):self.via(x,h,z,'gate')
        self.wall_torch((x+1,y+1,z),EAST)
        self.solid((x+1,y+2,z),'gate')
        self.role='x'
        self.wire((x+1,y+2,z),(-6,y+2,z),'x')
        self.wire((-6,y+2,z),(self.east-2,y+2,z),'x')
        # The three folded inverters simultaneously offset the word line,
        # clear the bit lines and convert active-low select to unlock.
        self.tag=f'WRITE[{r}]';self.role='clock'
        for i,d in enumerate((SOUTH,EAST,EAST)):
            a=-6+i
            self.wall_torch((a,y-5+i,z+1),d)
            self.solid((a,y-4+i,z+1),'clock')
        self.wire((-4,y-2,z+1),(self.east,y-2,z+1),'clock')

    def bit(self,r,b):
        x=4*b;z=4*r;y=self.base
        name=f'mem[{r}][{b}]' if self.bits>1 else f'mem[{r}]'
        self.tag='BIT.'+name
        self.role='register'
        self.via(x,y-4,z,'register')
        self.via(x,y-2,z,'register')
        lock=x+1,y,z+1
        q=x,y,z+1
        self.diode(q,SOUTH,'support_register')
        self.solid((x,y,z+2),'register')
        self.role='clock'
        self.via(x+2,y-2,z+1,'clock','lock_gate')
        self.diode(lock,WEST,'support_clock')
        self.registers[name]=dict(q=q,slave=q,d=(x,y,z),lock=lock)
        self.cells.append(dict(stage=5,id=r*self.bits+b,pins=[],kind='SRAM',pos=q,bypass=False))
        self.role='join'
        self.via(x,y,z+2,'join','read_invert')
        self.diode((x,y+2,z+1),SOUTH,'support_x')
        self.put((x,y+3,z+2),TORCH)
        self.vias.append(dict(stage=7,src=name,dst=port('dout',b,self.bits),
                            kind='read_enable',start=(x,y+2,z+2),end=(x,y+4,z+2)))


def make(depth,width,*,base=76,process=None):
    if depth*width>16384 or depth>1024 or width>256:raise ValueError('array exceeds size limit')
    aw=memrtl._address_width(depth,width)
    desc=SimpleNamespace(clock='clk',state=dict.fromkeys(memrtl.state_names(depth,width)),
        inputs=['we',*[port('addr',i,aw) for i in range(aw)],*[port('din',i,width) for i in range(width)]],
        outputs=[port('dout',i,width) for i in range(width)])
    pdk=constraints.array_process('sram',process)
    return Array(desc,pdk,depth,width,base)


def dimensions(g):
    from ..frontend.meminfer import bind
    m=bind(g)
    if m:return m["depth"],m["width"]
    return None


def build_rtl(paths,top,out,*,parameters=None,defines=(),include_dirs=(),base=76,display=True,
              timeout_ms=60000,profile='full',world_name=None,g=None,process=None,
              proof_engine=None,frontend='native'):
    from time import perf_counter
    from .. import inspector, padcheck
    started=perf_counter()
    files=[Path(paths)] if isinstance(paths,(str,Path)) else list(map(Path,paths))
    opts=dict(parameters=parameters or {},include_dirs=include_dirs,defines=defines)
    from .. import meminfer
    if proof_engine is None:
        proof_engine='redproof-native' if frontend=='native' else 'yosys-z3'
    if proof_engine not in formal.PROOF_ENGINES:raise ValueError('unknown proof engine')
    if frontend=='native':
        from .. import sram_bind
        if g is not None:raise ValueError('native SRAM requires source RTL, not a supplied netlist')
        binding=sram_bind.bind(files,top,**opts)
    elif frontend=='slang':
        if g is None:g=rtl.read_design(files,top,frontend='slang',**opts)
        binding=meminfer.bind(g)
    else:raise ValueError('unknown SRAM frontend')
    if not binding:raise ValueError('cannot bind a one-port RAM with positive write-enable and asynchronous read')
    depth,width=binding['depth'],binding['width']
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    if (out/'report.json').exists():raise ValueError('preserve existing evidence in a separate directory')
    if any(x.resolve()==(out/'input.sv').resolve() for x in files):
        raise ValueError('choose an output directory separate from the source')
    (out/'input.sv').write_bytes(b'\n'.join(p.read_bytes() for p in files))
    info=memrtl.write_workload(out,depth,width,profile=profile)
    chip=make(depth,width,base=base,process=process)
    meminfer.relabel(chip,info,binding)
    dump(out/"memory.json",info)
    design=chip.plan.c
    if list(chip.inputs)!=info['input_order'] or list(chip.outputs)!=info['output_order'] or list(chip.registers)!=info['state_order']:
        raise ValueError('incorrect SRAM port ABI')
    dump(out/'recipe.json',dict(top=top,files=[p.name for p in files],parameters=opts['parameters'],
        defines=defines,display=display,proof_engine=proof_engine,frontend=frontend,
        physical=dict(macro='sram',depth=depth,width=width,profile=profile,base=base)))
    dump(out/'process.json',dict(**chip.pdk,macro=chip.sram))
    dump(out/'netlist.json',dict(inputs=design.inputs,outputs=design.outputs,clock=design.clock,state=design.state,
                                 macro=chip.sram))
    phy=lvs.extract(vars(chip),chip.blocks)
    dump(out/'physical.json',phy.graph)
    proof=formal.prove(files,top,phy.graph,out/'formal',timeout_ms=timeout_ms,proof_engine=proof_engine,**opts)
    if proof['status']!='PROVED':
        raise ValueError(f"SRAM function is not verified: {proof['status']}, see {out/'formal'}")
    oracle=patterns.Oracle(out,top,design)
    prog=oracle.drive(memrtl.patterns(depth,width,profile=profile))
    for row in memrtl.observations(depth,width,profile=profile):
        if (row.drive,row.expected)!=prog.vectors[row.vector] or row.expected_q!=prog.states[row.vector]:
            raise ValueError(f'gold RTL disagrees with word model at sample {row.vector}')
    stats=phy.stats
    period=max(64,2*stats['delay_rt']+chip.pdk['clock_guard_gt']+4)
    prog.coverage='memory write/read/hold'
    prog.label='workload.csv'
    data=emission.chip_files(chip,top,out,prog.vectors,period,program=prog,display=display)
    data['idle_outputs']=dict.fromkeys(chip.outputs,0)
    if world_name:data['world_name']=world_name
    dump(out/'layout.json',data)
    row=dict(mapper='word-array',topology='sram',gates=len(chip.cells),blocks=len(chip.blocks),
             size=chip.size,area=chip.area,volume=chip.volume,delay_rt=stats['delay_rt'],stages=7,selected=True)
    report=dict(**stats,top=top,engine='native',format='weave/3',stages=7,area=chip.area,volume=chip.volume,
        size=chip.size,vias=len(chip.vias),registers=len(chip.registers),core=row,
        objective='static word array',period_gt=period,formal=proof,drc_errors=0,macro=chip.sram,
        timing_scope='stable inputs before clock, held through physical aperture until word-line closure',
        game=dict(status='NOT_RUN'),vectors=len(prog.vectors),coverage=prog.coverage,clock_edges=prog.edges,
        trace=prog.label,return_to_zero=False,transitions=0,clock=chip.clock,
        writes=info['writes'],elapsed_s=round(perf_counter()-started,3))
    report['pads']=padcheck.publish(out,data,phy)
    if display:report['display']=data['display']
    dump(out/'candidates.json',[row]);dump(out/'vectors.json',prog.vectors);dump(out/'states.json',prog.states)
    dump(out/'lab.json',dict(fast=True,dynamic=True,forceChunks=True,keepChunks=True,
             maxTicks=max(period*2,512),settleTicks=max(period*3,1024),quietTicks=14,minTicks=16,
             failFast=True,heapMB=2500,timeoutSeconds=2400))
    dump(out/'report.json',report)
    from minechip.paths import desktop_mode
    if not desktop_mode():
        inspector.render(out)
    print(f'{top} | SRAM {depth} x {width} | {len(chip.blocks):,} blocks | {chip.size} | PROVED | {len(prog.vectors)} samples',flush=True)
    return report


def build(depth,width,out,*,top=None,**options):
    out=Path(out);out.mkdir(exist_ok=True,parents=True)
    top=top or f'sram_{depth}x{width}'
    src=out/'reference.sv'
    with src.open('x',encoding='utf8') as f:
        f.write(memrtl.source(depth,width,top))
    return build_rtl(src,top,out,**options)


def main():
    p=argparse.ArgumentParser(description='Generate RTL, compile and prove a static word array')
    p.add_argument('--depth',type=int,required=True)
    p.add_argument('--width',type=int,required=True)
    p.add_argument('--base',type=int,default=76)
    p.add_argument('--profile',choices=['full','smoke'],default='full')
    p.add_argument('--frontend',choices=['slang','native'],default='native')
    p.add_argument('--proof-engine',choices=formal.PROOF_ENGINES)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--top')
    p.add_argument('--bare',action='store_true')
    opt=p.parse_args()
    build(opt.depth,opt.width,opt.out,top=opt.top,base=opt.base,profile=opt.profile,
          display=not opt.bare,proof_engine=opt.proof_engine,frontend=opt.frontend)


if __name__=='__main__':main()
