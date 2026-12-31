"""Extract logic from actual Java block positions and states.

Nothing here imports the placer, synthesis graph, route ownership, gate list,
net names or process delays. Ports are a pin correspondence only. A clocked
primitive is recognized by walking from the receiver to the transmitting
register through physical blocks; no D pin is substituted from RTL.
"""
from __future__ import annotations
from collections import Counter,defaultdict
from dataclasses import dataclass
from graphlib import TopologicalSorter,CycleError
from functools import lru_cache

P=tuple[int,int,int]
DOWN=(0,-1,0)
UP=(0,1,0)
SIDE={'west':(-1,0,0),'east':(1,0,0),'north':(0,0,-1),'south':(0,0,1)}
DIRECTIONS=(*SIDE.values(),UP,DOWN)
FACING={**SIDE,'down':DOWN,'up':UP}
TORCH={'redstone_torch','redstone_wall_torch'}
DIODES={'repeater','comparator'}
WALL='deepslate_brick_wall'
BULB='waxed_copper_bulb'
LAMP='redstone_lamp'
TRAP='iron_trapdoor'
RAIL='powered_rail'
TIE='black_terracotta'


class RuleError(ValueError):
    """A violated fabrication or electrical constraint, with a position."""
    def __init__(self,code,point,why):
        super().__init__(f'{code} at {point}: {why}')
        self.info={'rule':code,'position':point,'reason':why}


def expect(ok,code,p,why):
    if not ok:raise RuleError(code,p,why)


def shift(p,d,n=1):
    return (p[0]+d[0]*n,p[1]+d[1]*n,p[2]+d[2]*n)


@lru_cache(None)
def parse(block):
    b,_,a=block.removeprefix('minecraft:').partition('[')
    return b,dict(v.split('=',1) for v in a.rstrip(']').split(',') if v)


def conductor(b):
    return b.endswith(('_concrete','_terracotta','_wool')) or b in {LAMP,'polished_deepslate','smooth_quartz'}


def glass(b):
    return b=='glass' or b.endswith('_stained_glass')


def layout_blocks(layout):
    result={}
    for x,y,z,b,*_ in layout['blocks']:
        p=x,y,z
        expect(p not in result,'GEOM.OVERLAP',p,'duplicate voxel')
        result[p]=b
    return result


@dataclass
class Result:
    graph:dict
    stats:dict
    order:tuple
    deps:dict
    ids:dict
    # A routing census is separate from the timing schema of earlier
    # cell-library and panel certificates. Extraction always computes it.
    interconnect:dict | None = None

    def values(self,inputs,state=None):
        """Evaluate the extracted boolean DAG, preserving named correspondence."""
        g=self.graph
        v={n:bool(inputs[k]) for k,n in g['inputs'].items()}
        if state is not None:v.update({n:bool(state[k]) for k,n in g['state'].items()})
        for n in self.order:
            op,pins=g['nodes'][n]
            if op in ('IN','STATE'):continue
            if op=='TRUE':v[n]=True
            elif op=='FALSE':v[n]=False
            elif op=='NOT':v[n]=not v[pins[0]]
            elif op=='BUF':v[n]=v[pins[0]]
            elif op=='OR':v[n]=any(v[p] for p in pins)
            else:raise AssertionError(op)
        return {kind:{k:int(v[i]) for k,i in g[kind].items()} for kind in ('outputs','next')}


class Extractor:
    def __init__(self,layout,blocks=None):
        self.layout=layout
        self.b=layout_blocks(layout) if blocks is None else blocks
        self.kinds={p:parse(self.b[p])[0] for p in sorted(self.b)}
        self.inputs={tuple(p):n for n,p in layout['inputs'].items()}
        expect(len(self.inputs)==len(layout['inputs']),'PIN.ALIAS',None,'two inputs share a lever')
        self.outputs={n:tuple(p) for n,p in layout['outputs'].items()}
        self.clock=layout.get('clock')
        self.oscillator=layout.get('oscillator')
        self.ctl=tuple(self.oscillator['run']) if self.oscillator else None
        self.osc_stats={}
        self.qpins={tuple(d['q']):k for k,d in layout.get('registers',{}).items()}
        self.sample_pins={tuple(d['q']):k for k,d in layout.get('captures',{}).items()}
        expect(len(self.sample_pins)==len(layout.get('captures',{}))
               and self.qpins.keys().isdisjoint(self.sample_pins)
               and layout.get('registers',{}).keys().isdisjoint(layout.get('captures',{})),
               'CAP.ALIAS',None,'temporary storage must be disjoint from all functional state')
        expect(not self.sample_pins or layout.get('memories'),'CAP.ARRAY',None,'sampler without a word array')
        expect(len(self.qpins)==len(layout.get('registers',{})),'FF.ALIAS',None,'two states share a Q pin')
        self.driven=defaultdict(list)
        self.weak=defaultdict(list)
        self.inputs_by_device={}
        self.dirs={}
        self.locks={}
        self.subtract={}
        self.bulb_reads={}
        self.toggle_copies={}
        self.rec={}
        self.rails=set()
        self.rail_links={}
        self.wall_uses=set()
        self.memory_walls=set()
        self.observers=set()
        self.reg={}
        self.delay={}
        self.clocks={}
        self.unconnected=set()
        self.hybrid_rom=None
        if (layout.get("program_rom") or {}).get("hex"):
            from . import hybrid_rom
            self.hybrid_rom=hybrid_rom.inspect(layout,self.b)
        self.index()
        self.external_links={}
        self.package_links={}
        if "io_package" in self.layout:
            from . import hybrid_package
            self.package_links=hybrid_package.prepare(self)

    def kind(self,p):
        return self.kinds.get(p,'air')

    def prop(self,p,key,default=None):
        return parse(self.b[p])[1].get(key,default)

    def facing(self,p):
        name=self.prop(p,'facing','north')
        expect(name in FACING,'GEOM.ROT',p,f'invalid orientation {name}')
        return FACING[name]

    def require(self,p,b):
        expect(self.kind(p)==b,'GEOM.MISSING',p,f'expected {b}, got {self.kind(p)}')

    def supported(self,p):
        b=self.kind(shift(p,DOWN))
        expect(conductor(b) or glass(b),'GEOM.SUPPORT',p,'missing solid or glass support')

    def index(self):
        for p,n in self.inputs.items():self.require(p,'lever')
        die = self.layout.get('distributed_io') is True
        if die:
            expect(len(self.outputs)==len(set(self.outputs.values())), 'PIN.ALIAS', None,
                   'distributed outputs must be distinct')
        for p in self.outputs.values():self.require(p,'repeater' if die else LAMP)
        for p,b in self.kinds.items():
            expect(-64<=p[1]<=319,'GEOM.HEIGHT',p,'outside Java overworld')
            if b in DIODES:
                self.supported(p)
                back=self.facing(p)
                expect(back in SIDE.values(),'GEOM.ROT',p,'vertical diode')
                out=shift(p,back,-1)
                self.driven[out].append(p)
                self.dirs[p]=back
                self.delay[p]=int(self.prop(p,'delay','1'))
                expect(1<=self.delay[p]<=4,'SIG.DELAY',p,'invalid repeater delay')
                if b=='comparator':
                    mode=self.prop(p,'mode','compare')
                    rear=self.kind(shift(p,back))
                    expect(mode=='compare' or (mode=='subtract' and rear!=BULB),
                           'SIG.MODE',p,'uncharacterized comparator mode')
                    expect(self.delay[p]==1,'SIG.DELAY',p,'comparator delay is fixed')
            elif b in TORCH:
                back=DOWN if b=='redstone_torch' else tuple(-x for x in self.facing(p))
                src=shift(p,back)
                expect(conductor(self.kind(src)),'GEOM.TORCH',p,'no conductive mounting block')
                self.dirs[p]=back
                self.driven[shift(p,UP)].append(p)
                self.delay[p]=1
                for d in DIRECTIONS:
                    if d!=back and d!=UP:self.weak[shift(p,d)].append(p)
            elif b=='lever':
                expect(p in self.inputs or p==self.ctl,'PIN.EXTRA',p,'unbound switch')
                face=self.prop(p,'face','wall')
                d={'wall':tuple(-x for x in self.facing(p)),'floor':DOWN,'ceiling':UP}.get(face)
                expect(d is not None and conductor(self.kind(shift(p,d))),'GEOM.LEVER',p,'bad switch mounting')
                self.driven[shift(p,d)].append(p)
                for side in DIRECTIONS:
                    if side!=d:self.weak[shift(p,side)].append(p)
                self.delay[p]=0
            elif b=='observer':
                self.driven[shift(p,self.facing(p),-1)].append(p)
            elif b==RAIL:
                self.supported(p)
            elif b in ("composter","redstone_block") and self.hybrid_rom and p in self.hybrid_rom.devices:
                self.delay[p]=0
            elif b in (TRAP,BULB,WALL) or conductor(b) or glass(b):continue
            else:raise RuleError('GEOM.UNKNOWN',p,f'unsupported block {b}')
        for p,b in self.kinds.items():
            if b not in DIODES:continue
            if self.hybrid_rom and p in self.hybrid_rom.devices:
                continue
            incoming=[d for d in self.driven[p] if self.kind(d) in DIODES and p[1]==d[1]
                      and (p[0]-d[0])*self.dirs[p][0]+(p[2]-d[2])*self.dirs[p][2]==0]
            if b=='comparator' and self.prop(p,'mode')=='subtract':
                # A side repeater is a strong, binary source. A powered
                # conductor cannot serve as a comparator side-input diode.
                expect(len(incoming)==1 and self.kind(incoming[0])=='repeater',
                       'SIG.SUBTRACT',p,'one isolated side repeater required')
                self.subtract[p]=incoming[0]
            elif incoming:
                expect(b=='repeater' and len(incoming)==1,'SIG.SIDE',p,'ambiguous side input')
                self.locks[p]=incoming[0]
        if die:
            for pin in self.outputs.values():
                socket=shift(pin,self.dirs[pin])
                expect(self.delay[pin]==1 and pin not in self.locks
                       and self.kind(shift(pin,self.dirs[pin],-1))=='air'
                       and conductor(self.kind(socket)) and len(self.driven[socket])==1,
                       'PIN.BUFFER',pin,'expected an isolated one-tick output with a clear face')

    def power(self,p):
        # A mechanism can also receive from a neighboring strongly powered
        # conductor. An ordinary solid only relays a direct power source.
        s=set(self.driven[p])|set(self.weak[p])
        for d in DIRECTIONS:
            q=shift(p,d)
            if conductor(self.kind(q)):s.update(self.driven[q])
        return tuple(sorted(s))

    def pin(self,p):
        b=self.kind(p)
        if b==LAMP:
            source=self.power(p)
        else:
            q=shift(p,self.dirs[p])
            if conductor(self.kind(q)):
                source=tuple(self.driven[q])
                if self.kind(q)==TIE:
                    expect(not source,'SIG.TIE',q,'zero tie driven')
                    source=(q,)
            elif self.kind(q) in DIODES:
                source=(q,) if p in self.dirs and q in self.driven[p] else ()
            elif self.kind(q) in TORCH|{'lever','observer'}:
                source=(q,) if q in self.driven[p] or q in self.weak[p] else ()
            else:source=()
        expect(bool(source),'SIG.OPEN',p,'no driver at input')
        return source

    def decode_receiver(self,p):
        """Walk backwards, comparator -> bulb -> observer -> level-renewing source."""
        b=shift(p,self.dirs[p])
        self.require(b,BULB)
        recv=self.power(b)
        expect(len(recv)==1 and self.kind(recv[0])=='observer','EDGE.ISOLATE',b,f'bulb feed {recv}')
        obs=recv[0]
        target=shift(obs,self.facing(obs))
        expect(shift(obs,self.facing(obs),-1)==b,'EDGE.DIRECTION',obs,'receiver orientation')
        self.observers.add(obs)
        pin=shift(p,self.dirs[p],-1)
        expect(self.driven[pin]==[p],'EDGE.SHORT',pin,'receiver has another driver')
        self.rec[p]=(b,obs)
        if p in self.package_links:
            from . import hybrid_package
            return hybrid_package.decode(self,p,obs,pin)
        if (self.layout.get('near_banks') and self.dirs[p]==SIDE['west']
                and self.facing(obs)==UP and (self.kind(target) in ('observer',TRAP)
                    or (self.kind(target)==WALL and self.kind(pin)=='repeater'))):
            from ..pnr.toggle_copy import decode
            return decode(self,p,obs,pin)
        if self.kind(target)==RAIL:
            if self.facing(obs)!=DOWN:
                from ..verify.fastline import decode
                return decode(self,p,obs)
            # No cycle, branch or feedback allowed in edge transport.
            expect(self.facing(obs)==DOWN,'EDGE.SENSE',obs,'expected downward observer')
            taps=set()
            track=[]
            step=-1 if self.kind(shift(target,SIDE['west']))==RAIL else 1
            for j in range(10):
                r=shift(target,(step,0,0),j)
                if self.kind(r)!=RAIL:break
                expect(self.prop(r,'shape','north_south')=='east_west','RAIL.SHAPE',r,'rail not straight')
                expect(r not in self.rails,'RAIL.SHARE',r,'shared rail domains')
                self.rails.add(r);track.append(r)
                taps.update(self.power(r))
            expect(len(track)<=9 and len(taps)==1 and self.kind(next(iter(taps)))=='lever',
                   'RAIL.RANGE',target,'rail must be driven by a single external lever within nine blocks')
            src=next(iter(taps))
            tail=shift(track[-1],(step,0,0))
            expect((src==tail or (conductor(self.kind(tail)) and self.driven[tail]==[src] and
                   src==shift(tail,(step,0,0)))) and self.kind(shift(target,(-step,0,0)))!=RAIL,
                   'RAIL.SOURCE',src,'wrong source')
            self.inputs_by_device[p]=(src,)
            self.delay[p]=2
            return
        if self.layout.get('memories') and self.kind(target)==WALL:
            from ..synth.wordcells import wall
            wall(self,p,obs,pin)
            return
        if self.kind(target)=='observer':
            if self.layout.get('memories'):
                from ..synth.wordcells import column
                column(self,p,obs,pin)
                return
            self.column(p,obs,pin)
            return
        self.require(target,WALL)
        if (self.oscillator and self.layout.get('near_banks') and self.facing(obs)==UP
                and conductor(self.kind(pin)) and pin not in self.qpins):
            from .clock_wall import decode
            return decode(self,p,obs,pin)
        if self.kind(pin)=='repeater':
            self.column(p,obs,pin,wall=True)
            return
        expect(self.facing(obs)==UP,'EDGE.SENSE',obs,'expected upward observer')
        expect(pin in self.qpins,'FF.QPIN',pin,'unbound wall receiver')
        name=self.qpins[pin]
        v=target
        while self.kind(v)==WALL:
            self.wall_uses.add(v)
            for sign in (-1,1):
                side=shift(v,(0,0,1),sign)
                expect(conductor(self.kind(side)) or self.kind(side)==WALL,'EDGE.POST',side,'wall side missing')
                extra=shift(v,(1,0,0),sign)
                expect(not conductor(self.kind(extra)) and not glass(self.kind(extra)) and self.kind(extra)!=WALL,
                       'EDGE.BLOCKED',extra,'extra wall connection')
            v=shift(v,UP)
        expect(self.kind(v)=='air','EDGE.CAP',v,'wall top covered')
        top=shift(v,DOWN)
        forward=tuple(-a for a in self.dirs[p])
        expect(forward[2]==0,'FF.AXIS',pin,'non-X register output')
        def at(n):return shift(top,forward,n)
        trap=at(1)
        self.require(trap,TRAP)
        expect(self.facing(trap)==forward,'EDGE.TRAP',trap,'trapdoor swings away from the wall')
        expect(self.power(trap)==(at(2),),'EDGE.TRAP',trap,'trapdoor is shorted or floating')
        for i in (2,3,5,7,9):
            self.require(at(i),'repeater')
            expect(self.dirs[at(i)]==forward and self.delay[at(i)]==1,
                   'FF.PATH',at(i),'wrong direction or delay in register')
        for i in (3,5,7,9):
            expect(self.driven[at(i-1)]==[at(i)],'FF.SHORT',at(i-1),'register path has another driver')
        for i in (4,6,8):
            expect(conductor(self.kind(at(i))),'FF.SPACER',at(i),'missing conductor')
        master,slave=at(7),at(3)
        for t in (master,slave):
            expect(t in self.locks,'FF.UNLOCKED',t,'missing side lock')
        expect(self.pin(at(2))==(slave,),'FF.RETURN',at(2),'wrong return source')
        self.reg[name]=dict(q=p,master=master,slave=slave,d=at(9),tap=trap,observer=obs)
        self.delay[p]=4 # slave, output repeater, observing pulse, comparator
        self.inputs_by_device[p]=()

    def column(self,p,obs,pin,*,wall=False):
        # 1 x 1 interstitial return. A strictly vertical chain is only safe
        # following a slave output with one transition per capture.
        q=shift(pin,(-1,0,0))
        self.require(pin,'repeater')
        expect(self.dirs[pin]==(1,0,0) and self.delay[pin]==1 and self.driven[q]==[pin],
               'FF.COLUMN_Q',q,'bad comparator receiver')
        v=obs
        count=0
        while self.kind(v)=='observer':
            expect(self.facing(v)==UP,'EDGE.SENSE',v,'inverted shaft observer')
            self.observers.add(v);count+=1
            v=shift(v,UP)
        if wall:
            from .. import wallgrid
            expect(count==1,'EDGE.SENSE',obs,'one observer per folded wall')
            v,cap,wall_height=wallgrid.recover(self,v)
        else:
            self.require(v,TRAP)
            cap=shift(v,SIDE['north'])
        def at(i):return shift(cap,SIDE['west'],i)
        expect(self.power(v)==(at(1),) and conductor(self.kind(cap)),
               'EDGE.TRAP',v,'trapdoor is shorted or floating')
        # Distinguish the consecutive master/relay/slave and direct gated
        # data riser from legacy long cells. No pitch or timing metadata is
        # supplied to extraction. Every path below has its own full check.
        slave = at(2)
        lift = shift(at(3), DOWN)
        direct = (slave in self.qpins and self.kind(lift) == 'redstone_torch'
                  and self.driven[at(3)] == [lift])
        compact = self.kind(at(3)) == 'repeater'
        chain = (1, 2) if direct else (1, 2, 3, 4) if compact else (1, 2, 4, 6)
        for i in chain:
            self.require(at(i),'repeater')
            # Only the repeater after a folded wall's slave may be
            # retimed. Derive that delay from the block itself.
            expect(self.dirs[at(i)]==SIDE['west'] and (self.delay[at(i)]==1 or (wall and i==1)),
                   'FF.PATH',at(i),'wrong direction or delay in register')
        for i in chain:
            if compact and i == 3:
                expect(self.pin(slave) == (at(3),), 'FF.SHORT', slave, 'unexpected slave data')
            else:
                expect(self.driven[at(i-1)]==[at(i)],'FF.SHORT',at(i-1),'register path has another driver')
        for i in ((3,) if direct else (5,) if compact else (3,5,7)):
            expect(conductor(self.kind(at(i))),'FF.SPACER',at(i),'missing conductor')
        master=at(4) if compact else at(6)
        if compact:
            expect(slave not in self.qpins and at(3) not in self.locks,
                   'FF.RELAY', at(3), 'a relay cannot be state or have a side lock')
            expect(self.pin(at(3)) == (master,), 'FF.RELAY', at(3), 'missing master relay')
        if slave in self.qpins:
            # A single-lock word bit is sampled at the upper repeater.
            # Its comparator is a delayed copy, never a second state pin.
            name = self.qpins[slave]
            expect(q not in self.qpins and master not in self.locks and slave in self.locks,
                   'FF.WRITE_LOCK',slave,'missing or conflicting write aperture')
            expect(len(self.pin(slave)) == 1,'FF.D',slave,'ambiguous gated data input')
            self.reg[name] = dict(storage='locked_repeater',q=slave,slave=slave,
                                  d=self.pin(slave)[0],lock=self.locks[slave],receiver=p,
                                  tap=v,observer=obs,column_height=count)
            if wall:self.reg[name].update(wall_height=wall_height)
            extra=self.delay[at(1)]-1
            if extra:self.reg[name]['return_shift_rt']=extra
            self.delay[p]=2+count+extra
            self.inputs_by_device[p]=(slave,)
            return
        expect(q in self.qpins,'FF.QPIN',q,'missing state correspondence')
        name=self.qpins[q]
        for t in (master,slave):
            expect(t in self.locks,'FF.UNLOCKED',t,'missing side lock')
        expect(len(self.pin(master))==1,'FF.D',master,'ambiguous D input')
        self.reg[name]=dict(q=p,master=master,slave=slave,d=self.pin(master)[0],
                            tap=v,observer=obs,column_height=count)
        if wall:self.reg[name].update(wall_height=wall_height)
        extra=self.delay[at(1)]-1
        if extra:self.reg[name]['return_shift_rt']=extra
        self.delay[p]=3+count+extra
        self.inputs_by_device[p]=()

    def trace_devices(self):
        """Discover actual electrical leads. No graph or timing verdict yet."""
        for p,b in self.kinds.items():
            if self.hybrid_rom and p in self.hybrid_rom.devices:
                rear,side=self.hybrid_rom.arcs[p]
                self.inputs_by_device[p]=rear+side
            elif p in self.subtract:
                rear=self.kind(shift(p,self.dirs[p]))
                source=self.pin(p)
                expect(len(source)==1 and (rear=='repeater' or
                       (conductor(rear) and self.kind(shift(p,self.dirs[p],2))!=BULB))
                       and self.kind(source[0]) in TORCH|{'lever','repeater','comparator'},
                       'SIG.SUBTRACT',p,'rear port must carry a single full-strength signal')
                self.inputs_by_device[p]=(source[0],self.subtract[p])
            elif b=='comparator':
                rear=shift(p,self.dirs[p])
                if rear in self.qpins and self.kind(rear)==BULB:
                    self.bulb_reads[p]=rear
                    self.inputs_by_device[rear]=()
                    self.inputs_by_device[p]=(rear,)
                else:self.decode_receiver(p)
            elif b in TORCH|{'repeater',LAMP}:
                self.inputs_by_device[p]=self.pin(p)
            elif b in ('lever',TIE):
                self.inputs_by_device[p]=()
                if b==TIE:self.delay[p]=0
        if "io_package" in self.layout:
            from . import hybrid_package
            hybrid_package.validate(self)
        if self.hybrid_rom:
            self.hybrid_rom.isolate(self)

    def interconnect(self):
        """Recover turns and through columns from the energized contacts.

        A column continues only if the next torch is mounted on the
        conductor driven by the previous one and that net has a single
        physical load. A second driver is a reduction and a second consumer
        is a tap. Neither may disappear inside a pass-through segment. Keep
        every device and every delay in the proof graph.
        """
        loads = Counter()
        for sources in self.inputs_by_device.values():
            loads.update(sources)
        columns = Counter()
        turns = 0
        fanins = 0
        branches = 0
        through = 0
        for point, sources in self.inputs_by_device.items():
            kind = self.kinds[point]
            if kind not in TORCH and kind not in DIODES:
                continue
            if len(sources) > 1:
                fanins += 1
            if loads[point] > 1:
                branches += 1
            if kind == "repeater" and point not in self.locks:
                for driver in sources:
                    if self.kind(driver) in DIODES and self.dirs[driver][0] != self.dirs[point][0]:
                        if self.dirs[driver][2] != self.dirs[point][2]:
                            turns += 1
                continue
            if kind != "redstone_torch":
                continue
            x, y, z = point
            lower = x, y - 2, z
            if (sources == (lower,) and self.kind(lower) == "redstone_torch"
                    and loads[lower] == 1):
                continue
            count = 1
            current = point
            while loads[current] == 1:
                above = x, current[1] + 2, z
                if (self.kind(above) != "redstone_torch"
                        or self.inputs_by_device.get(above) != (current,)):
                    break
                expect(self.driven[shift(current, UP)] == [current],
                       "SIG.COLUMN", current, "multiple drivers inside isolated inverter stack")
                count += 1
                current = above
            columns[count] += 1
            through += count
        standing = sum(1 for b in self.kinds.values() if b == "redstone_torch")
        expect(through == standing, "SIG.COLUMN", None, "unaccounted vertical inverter")
        return dict(standing_torches=standing, horizontal_turns=turns, branches=branches,
                    multiple_inputs=fanins, longest_column_rt=max(columns, default=0),
                    level_columns=sum(n for size, n in columns.items() if size >= 3),
                    column_inverters={str(k): columns[k] for k in sorted(columns)},
                    wall_blocks=len(self.wall_uses), rail_blocks=len(self.rails))

    def extract(self):
        self.trace_devices()
        # Observe the physical fanout before a clock cut changes the DAG.
        routes = self.interconnect()
        result = self._finish()
        if "io_package" in self.layout:
            from . import hybrid_package
            result.stats["package_io"]=hybrid_package.evidence(self)
        if self.hybrid_rom:
            result.stats["strength"]=self.hybrid_rom.stats()
        result.interconnect = routes
        return result

    def _finish(self):
        if self.layout.get('near_banks') or any(r.get('storage') == 'locked_repeater'
                                                for r in self.reg.values()):
            from ..pnr.near_bank_lvs import extract
            return extract(self)
        if self.bulb_reads:
            from ..verify import bulb
            return bulb.extract(self)
        if self.layout.get('sram') or self.layout.get('memories'):
            from ..synth.wordcells import extract
            if self.oscillator:self.clock_source()
            return extract(self)
        expect(set(self.reg)==set(self.qpins.values()),'FF.COUNT',None,'state pins and recognized cells disagree')
        # Some packages tap the high end of the column in addition to
        # the local feedback receiver. Keep the state cut at the physical
        # slave, never propagate D combinationally to those output pads.
        for r in self.reg.values():
            if not r.get('column_height'):continue
            cap=shift(r['tap'],DOWN if r.get('wall_height') else SIDE['north'])
            if self.kind(shift(cap,UP)) not in TORCH:continue
            q=r['q'];s=r['slave']
            self.inputs_by_device[s]=()
            self.inputs_by_device[q]=(s,)
            self.delay[q]-=self.delay[s]
            r.update(q=s,receiver=q)
        if self.oscillator:self.clock_source()
        expected_locks={reg[r] for reg in self.reg.values() for r in ('slave','master')}
        expect(set(self.locks)==expected_locks,'SIG.LOCK',None,f'unplanned locks {set(self.locks)-expected_locks}')
        for typ,expected in [('observer',self.observers),(BULB,{t[0] for t in self.rec.values()}),
                             (TRAP,{q['tap'] for q in self.reg.values()} |
                              {v['source'] for v in self.external_links.values()}),
                             (RAIL,self.rails),(WALL,self.wall_uses)]:
            actual={p for p in self.kinds if self.kind(p)==typ}
            expect(actual==expected,'EDGE.ORPHAN',next(iter(actual^expected),None),f'unmatched {typ}')
        self.timing()
        if self.rail_links:
            from .fast_trunk import qualify
            qualify(self)
        return self.netlist()

    def clock_source(self):
        """Prove the disable-dominant ring from its physical edges.

        Identify a unique oscillator branch, feedback, the independent RUN
        inhibit and the step path. Cut only after structural checks. The
        synchronous miter may then quantify over a single arbitrary edge.
        """
        deps=self.inputs_by_device
        root=tuple(self.oscillator['root'])
        step=next((q for q,n in self.inputs.items() if n==self.clock),None)
        self.require(root,'repeater');self.require(self.ctl,'lever')
        expect(step and step!=self.ctl,'CLK.PIN',root,'missing isolated step input')
        expect(len(deps[root])==2,'CLK.MERGE',root,'manual and oscillator must converge only at the clock root')
        def trace(p):
            chain=[];seen=set()
            while True:
                expect(p not in seen and p in deps,'CLK.LOOP',p,'invalid generator path')
                chain.append(p);seen.add(p)
                if len(deps[p])!=1:return chain
                p=deps[p][0]
        paths=[trace(q) for q in deps[root]]
        def split(paths,terminal):
            direct=[v for v in paths if v[-1]==terminal]
            expect(len(direct)==1,'CLK.PATH',terminal,'missing or duplicated control path')
            return direct[0],next(v for v in paths if v!=direct[0])
        manual,output=split(paths,step)
        gate=output[-1]
        expect(self.kind(gate) in TORCH and len(deps[gate])==2,'CLK.INHIBIT',gate,'gated inverter expected')
        inhibit,loop=split([trace(q) for q in deps[gate]],self.ctl)
        expect(set(deps[loop[-1]])==set(deps[root]),'CLK.RING',loop[-1],'feedback loop must close on the merge node')
        for path,num in ((manual,0),(output,1),(inhibit,1),(loop,0)):
            expect(sum(self.kind(q) in TORCH for q in path)==num,'CLK.POLARITY',path[0],'wrong ring phase')
            expect(all(self.kind(q) in TORCH|{'repeater','lever'} or
                       (q in self.external_links and (path is manual or path is inhibit))
                       for q in path),'CLK.PART',path[0],'unsupported oscillator element')
        internal=set(output+inhibit+loop)
        for node,args in deps.items():
            if node not in internal and node!=root:
                expect(internal.isdisjoint(args),'CLK.LEAK',node,'clock source also drives unrelated logic')
        half=sum(self.delay[q] for q in [*loop,*output])
        expect(half>=8 and half*4==self.oscillator['period_gt'],'CLK.PERIOD',root,'physical ring length differs from requested period')
        self.osc_stats=dict(period_gt=4*half,half_rt=half,ring_devices=len(internal),root=root)
        # The oscillator is cut out of the data DAG. Keep its genuine
        # parked levels for schematic export with RUN and STEP both off.
        self.idle_ring=dict.fromkeys(output+loop,0)
        value=0
        for q in reversed(inhibit):
            value ^= int(self.kind(q) in TORCH)
            self.idle_ring[q]=value
        for q in internal:del deps[q]
        deps[root]=(manual[0],)

    def timing(self):
        deps=self.inputs_by_device
        try:self.order=tuple(TopologicalSorter(deps).static_order())
        except CycleError as e:
            raise RuleError('SIG.LOOP',e.args[1][0],'combinational cycle') from e
        # Timing domain validation. Clocks must only traverse unary, positive
        # or negative, monotone paths to the locking repeaters.
        self.arr={};self.prev={};self.launch={}
        states={r['q']:name for name,r in self.reg.items()}
        for p in self.order:
            expect(p in deps,'SIG.UNMODELED',p,'edge device used as a level wire')
            fan=deps[p]
            parent=max(fan,key=self.arr.get,default=None)
            self.prev[p]=parent
            self.arr[p]=self.arr.get(parent,0)+self.delay.get(p,0)
            if not fan and self.clock and self.inputs.get(p)==self.clock:
                self.clocks[p]=1
            if any(q in self.clocks for q in fan):
                expect(len(fan)==1,'FF.CLK_MIX',p,'clock and data share an input')
                self.clocks[p]=self.clocks[fan[0]]*(-1 if self.kind(p) in TORCH else 1)
        valid_clock=set()
        for n,r in self.reg.items():
            for key,polarity in [('master',1),('slave',-1)]:
                p=self.locks[r[key]]
                expect(self.clocks.get(p)==polarity,'FF.PHASE',p,'clock polarity or source is wrong')
                r[key+'_rt']=self.arr[p]
                while p is not None and p not in valid_clock:
                    valid_clock.add(p)
                    p=self.prev[p]
            # At the falling edge the slave must close before a transparent
            # master value can cross both the master and the middle repeater.
            expect(r['master_rt']+2>r['slave_rt'],'FF.HOLD_FALL',r['slave'],'race across latch pair')
        expect(valid_clock==set(self.clocks),'FF.CLOCK_FANOUT',None,'clock drives a non-clock device')
        earliest={}
        for p in self.order:
            if p in states:
                t=self.reg[states[p]]['slave_rt']+self.delay[p]
                earliest[p]=t;self.arr[p]=t
            else:
                fan=deps[p]
                earliest[p]=min((earliest[q] for q in fan),default=10**9)+self.delay.get(p,0)
                parent=max(fan,key=self.arr.get,default=None)
                self.prev[p]=parent
                self.arr[p]=self.arr.get(parent,0)+self.delay.get(p,0)
        for n,r in self.reg.items():
            hold=earliest[r['d']]-r['master_rt']
            r['hold_rt']=hold if hold<10**8 else None
            expect(hold>0,'FF.HOLD_RISE',r['d'],'feedback may overtake master lock')
        end=max(self.order,key=self.arr.get)
        self.critical=[]
        while end is not None:
            self.critical.append([*end,self.kind(end)])
            end=self.prev[end]
        self.critical.reverse()

    def presets(self):
        # Check both copies at the physically identified DFF. Never trust
        # event labels, register metadata or a power-up output trace here.
        initial=self.layout['initial_state']
        idle=self.layout.get('idle_state')
        expect(isinstance(initial,dict) and initial and initial.keys()<=self.reg.keys()
               and all(type(v) is int and v in (0,1) for v in initial.values())
               and isinstance(idle,dict) and idle.keys()==self.reg.keys()
               and all(type(v) is int and v==initial.get(k,0) for k,v in idle.items()),
               'FF.INIT',None,'invalid or inconsistent power-on state')
        for name,r in self.reg.items():
            expected='true' if idle[name] else 'false'
            if r.get('storage')=='copper_bulb':
                expect(self.prop(r['q'],'lit','false')==expected and self.prop(r['q'],'powered','false')=='false',
                       'FF.INIT',r['q'],f'{name} bulb must start at {idle[name]}')
                continue
            bulb=self.rec[r.get('receiver',r['q'])][0]
            expect(self.prop(r['slave'],'powered','false')==expected
                   and self.prop(bulb,'lit','false')==expected
                   and self.prop(bulb,'powered','false')=='false',
                   'FF.INIT',r['slave'],f'{name} slave and return bulb must both start at {idle[name]}')
        return initial.copy()

    def netlist(self):
        # Real passive junctions are the union of strong sources. Keep every
        # active diode in the graph so a witness can be mapped back to voxels.
        deps=self.inputs_by_device; states={r['q']:name for name,r in self.reg.items()}
        nodes={};ids={};positions={}
        def alloc(p,op,pins):
            i=len(nodes)+1
            nodes[i]=[op,list(pins)]
            positions[i]=p
            return i
        if self.hybrid_rom:
            from .hybrid_levels import Lower
            mixed=Lower(self.hybrid_rom,lambda pos,op,*pins: alloc(pos,op,pins))
        for p in self.order:
            if p in self.clocks:continue
            if self.hybrid_rom and p in self.hybrid_rom.devices:
                ids[p]=mixed.node(p,ids)
                continue
            args=[ids[q] for q in deps[p]]
            b=self.kind(p)
            if p in states:op='STATE'
            elif p in self.inputs:op='IN'
            elif p in self.subtract:
                # Binary max(0,A-B) = NOT(NOT(A) OR B). The two internal
                # Boolean nodes share the actual comparator's one-RT site.
                rear,side=args
                args=[alloc(p,'OR',[alloc(p,'NOT',[rear]),side])]
                op='NOT'
            elif b==TIE:op='FALSE'
            elif b in TORCH:op='NOT'
            elif len(args)>1:op='OR'
            else:op='BUF'
            if op=='NOT' and len(args)>1:
                args=[alloc(shift(p,self.dirs[p]),'OR',args)]
            ids[p]=alloc(p,op,args)
        def d_pin(r):
            if r.get('storage')=='copper_bulb':
                from ..verify.bulb import next_bit
                return next_bit(r,ids,alloc)
            return ids[r['d']]
        graph=dict(nodes=nodes,positions=positions,clock=self.clock,
            inputs={n:ids[p] for p,n in self.inputs.items() if n!=self.clock},
            outputs={n:ids[p] for n,p in self.outputs.items()},
            state={n:ids[r['q']] for n,r in self.reg.items()},
            next={n:d_pin(r) for n,r in self.reg.items()})
        if self.rail_links:
            graph['rail_paths']=self.rail_links
        if self.layout.get('clock_link'):
            from ..verify.clockline import extract
            graph['clock_link']=extract(self)
        if 'initial_state' in self.layout:
            graph['initial_state']=self.presets()
        rt=max(self.arr.values())
        locks=([r['gate_rt'] for r in self.reg.values()] if self.bulb_reads else
               [r[port+'_rt'] for r in self.reg.values() for port in ('master','slave')])
        insertion=self.arr[tuple(self.oscillator['root'])] if self.oscillator else 0
        tree=dict(insertion_rt=max(locks,default=0)-insertion,skew_rt=max(locks,default=0)-min(locks,default=0),
                  sinks=len(locks),devices=len(self.clocks),source=self.osc_stats)
        if self.oscillator:
            expect(tree['skew_rt']==0,'CLK.SKEW',None,'unbalanced master/slave network')
            # In free-running mode all primary data pins must remain stable.
            # Measure each feedback arrival relative to the *next capture
            # clock at that register*. Common launch and capture latency
            # cancels. Setup includes the master and middle data repeater.
            guard=12
            worst=max(self.arr[r['d']]-r['master_rt']+2 for r in self.reg.values())
            readout=max(self.arr[q]-insertion for q in [*self.outputs.values(),*[r['q'] for r in self.reg.values()]])
            minimum=max(36,worst+guard,readout+guard,2*(tree['insertion_rt']+6))
            tree.update(feedback_rt=worst,readout_rt=readout,guard_rt=guard,
                        min_half_rt=(minimum+1)//2,
                        setup_slack_rt=self.osc_stats['half_rt']*2-worst)
        stats=dict(delay_rt=rt,critical_path=self.critical,cts=tree,
            devices=len(self.order),max_dust=0,settle_gt=rt*2+4,
            materials=dict(Counter(self.kinds.values())),blocks=len(self.b),
            clocked_bits=len(self.reg),edge_receivers=len(self.rec),rail_blocks=len(self.rails),
            clock_paths=self.reg,clock_skew_rt=0 if self.bulb_reads else max((r['master_rt'] for r in self.reg.values()),default=0)-
                min((r['master_rt'] for r in self.reg.values()),default=0))
        return Result(graph,stats,tuple(nodes),deps,ids)


def extract(layout,blocks=None):
    """Use unlabelled voxel kinds plus port and Q pin positions only."""
    return Extractor(layout,blocks).extract()
