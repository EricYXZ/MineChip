"""Physical design-space search. Every accepted candidate is voxelized, then
re-extracted. Ranking never substitutes theoretical logic depth for actual delay.
"""
from __future__ import annotations
import math
from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from .. import fabric, negotiated, legalize, sat_route, lvs
from ..pnr.voxel import Chip


WEIGHTS={
    # area, volume, non-air, active elements, delay
    'balanced':(20,26,18,12,24),
    'compact':(36,42,12,5,5),
    'speed':(5,6,5,6,78),
    'throughput':(5,6,5,6,78),
    # Proxy only for structural preselection. Routed wall-clock scores use GT events.
    'wallclock':(5,6,5,33,51),
    'quiet':(8,12,10,60,10)
}


class DefaultPolicy(StrEnum):
    """String-compatible defaults whose omission survives dataclasses.replace."""

    OBJECTIVE = "balanced"
    CYCLE = "settled"


@dataclass
class Options:
    mapper:str='auto'
    topology:str='auto'
    objective:str=DefaultPolicy.OBJECTIVE
    io:str='pads'
    base:int=68
    seed:int=17
    iters:int=350
    grid:tuple|None=None
    schedule:str='auto'
    effort:str='normal'
    escape:int=0
    spread:bool=False
    padding:int=1
    bank_order:str='normal'
    repair:str='auto'
    radius:int=2
    max_area:int|None=None
    max_delay:int|None=None
    max_volume:int|None=None
    max_blocks:int|None=None
    max_period_gt:int|None=None
    max_peak_per_gt:int|None=None
    lamp_panel:str|None=None
    panel_deck:bool=True
    activity_edges:int=0
    activity_wall_peak:int=0
    wall_phases:int=1
    activity_inputs:str|None=None
    clock_source:str='auto'
    half_rt:int=0
    cts:str='auto'
    floorplan:str|None=None
    console:bool=False
    console_depth:int=10
    cycle:str=DefaultPolicy.CYCLE
    clock_gating:bool=False
    input_span:int|None=None
    clock_span:int|None=None
    clock_line:str|None=None


def score(row,objective):
    if objective=='wallclock' and 'wallclock' in row:
        return row['wallclock']['cycle_ms']
    if objective=='throughput' and 'period_gt' in row:
        return row['period_gt']
    values=[row[k] for k in ['area','volume','blocks','active','delay_rt']]
    # Dimensionless weighted geometric mean, used only to compare this design.
    return round(math.exp(sum(w*math.log(max(1,v)) for w,v in zip(WEIGHTS[objective],values))/100),5)


def pareto(rows):
    keys=('area','volume','blocks','active','delay_rt')
    ok=[r for r in rows if 'score' in r]
    for r in ok:
        axes=keys+('period_gt',) if 'period_gt' in r else keys
        r['pareto']=not any(('period_gt' in s)==('period_gt' in r) and
                            all(s[k]<=r[k] for k in axes) and any(s[k]<r[k] for k in axes) for s in ok)


def rank(row,objective):
    if objective=='wallclock':
        return row['score'],row['peak_per_gt'],row['blocks'],row['volume']
    # Preserve established scores while allowing a strict cycle-first order.
    if objective=='throughput' and 'period_gt' in row:
        return row['period_gt'],row.get('pulse_skew_rt',0),row['active'],row['blocks'],row['area']
    return int('period_gt' in row and row.get('pulse_skew_rt',0)>0),row['score']


def grids(plan,opt,front=False):
    if opt.grid:
        yield opt.grid
        return
    n=len(plan.c.state)
    peak=max(map(len,plan.rows))
    # Only simultaneous projected loads need distinct taps. Counting the
    # whole cone here can overestimate a bus fanout by an order of magnitude.
    k=max((max(Counter(v for g in row.values() if g for v in g.args).values(),default=0)
           for row in plan.rows),default=1)
    side=max(4,round(math.sqrt(peak)*(2.25 if n else 1.95)),math.ceil(math.sqrt(n*8)),k+1)
    factors=[1,1.29] if opt.effort=='normal' else ([1.1] if opt.effort=='fast' else [.82,.94,1.08,1.2,1.42])
    deep=sum(map(len,plan.rows))>=1000
    if deep:
        # A good starting solution must have enough tracks to separate
        # high-fanout pins before the shrink passes. Fanout across several
        # timing layers is amortized by vertical relay cells.
        side=max(math.ceil(math.sqrt(peak)*3.25),math.ceil(math.sqrt(n*12)),k+1)
        if opt.lamp_panel=='16x16':
            # The large display's decoder rails are fanned out locally after
            # landing stages are inserted. Only first-stage Q loads are fixed.
            side=max(math.ceil(math.sqrt(peak)*4.5),math.ceil(math.sqrt(n*12)))
        factors={'fast':[1.17],'normal':[1,1.16],'high':[.94,1.04,1.18]}[opt.effort]
    word_width=0
    if plan.compact:
        from ..pnr.compact_schedule import words
        sizes=Counter(len(group) for group in words(plan.c,plan.uses).values())
        # A word per row aligns hold, write and read cones. Reject a
        # pathological aspect ratio in favour of the regular grid estimate.
        word_width=max(sizes,key=lambda w:w*sizes[w],default=0)
    seen=set()
    for scale in factors:
        t=max(4,round(side*scale),math.ceil(math.sqrt(n*8)))
        cols=(max(1,min(t//4,round(math.sqrt(n/2))))) if n else 0
        if n and deep:cols=max(1,min(t//4,round(math.sqrt(n*.84))))
        if word_width and cols<=2*word_width and 4*word_width<=t:
            cols=word_width
        if opt.lamp_panel:
            if opt.lamp_panel in ('8x16','16x16'):
                width = int(opt.lamp_panel.split('x')[0])
                cols=max(width+int(bool(getattr(plan.c,'program',None))),min(t//5,cols,n//16))
            else:
                cols=max(12,min(t//5,cols))
            t=max(t,5*cols)
        if front:cols=1
        h=max(t,math.ceil(n/max(1,cols))*(4 if opt.cts=='htree' else 2),2*len(plan.c.inputs) if front else 0)
        q=(t,h,cols)
        if q not in seen:
            seen.add(q);yield q


def run_grid(plan,grid,opt,front=False,*,fast_returns=False):
    nx,nz,nc=grid
    names=list(plan.c.state)
    if nc and opt.bank_order=='snake':
        names=[n for j in range(0,len(names),nc) for n in names[j:j+nc][::(-1 if (j//nc)%2 else 1)]]
    if nc and opt.bank_order=='vertical':
        nrows=math.ceil(len(names)/nc)
        names=sorted(names,key=lambda v:(list(plan.c.state).index(v)%nrows,list(plan.c.state).index(v)//nrows))
    if opt.lamp_panel:
        from ..pnr.pixel_panel import bank_order
        names=bank_order(plan.c,names,nc,opt.lamp_panel)
        if opt.lamp_panel=='16x16' and not plan.banked and not opt.floorplan and opt.bank_order=='normal':
            from ..pnr.panel_distribution import bank_affinity
            names=bank_affinity(plan.c,names,nc,nx,nz)
    if plan.banked and not opt.floorplan and opt.bank_order=='normal':
        if plan.compact:
            from ..pnr.compact_schedule import word_order
        else:
            from ..pnr.banked import word_order
        names=word_order(plan.c,names,nc)
    from ..pnr.checkpoint import settings
    replay=settings(opt.floorplan) if opt.floorplan else None
    deep=sum(map(len,plan.rows))>=1000
    auto_bank=bool(nc and deep and (not opt.grid or opt.lamp_panel) and not replay and not front)
    dense=auto_bank and not plan.banked and opt.effort!='fast'
    seed_rounds=max(opt.iters,650) if dense else opt.iters
    if not plan.banked and opt.lamp_panel=='16x16' and opt.effort=='fast':
        # Starting at physical bank locations leaves relatively few hot
        # crossings. Spend the longer pass on sliding the two-plane handoff.
        seed_rounds=min(220,seed_rounds)
    p=negotiated.Packed(plan,nx,nz,nc,seed=opt.seed,iters=seed_rounds,padding=opt.padding,
        diagnose=True,escape=opt.escape or ((3 if plan.compact else 2 if dense else 1) if (auto_bank or plan.banked) and opt.padding>0 else 0),
        spread=opt.spread or auto_bank or bool(opt.lamp_panel) or opt.cts=='htree',permutation=names,front=front,checkpoint=replay,
        lamp_panel=opt.lamp_panel)
    if getattr(p, "sparse", False):
        # A simultaneous X/Y/Z result has no axis-specific lane interval
        # which the old single-plane optimizers can move independently.
        p.validate()
        return p
    fixed_frame = hasattr(plan.c, 'physical_groups')
    if fixed_frame and not replay:
        from ..pnr.weave3 import legalize as in_frame
        p=in_frame(p,repair=opt.repair,radius=opt.radius,fast=opt.effort=='fast',
                   allow_jogs=not opt.activity_edges)
    if p.collisions:
        if opt.repair=='none':raise negotiated.Congested(f'{p.collisions} conflicting incidences')
        if opt.repair=='split' or ((opt.lamp_panel or plan.banked) and opt.repair=='auto'):
            from ..pnr.track_split import split
            p=split(p,ordered=plan.banked)
        elif opt.repair=='sat' or (opt.repair=='auto' and p.collisions<=80):
            try:
                sat_route.legalize(p,opt.radius,budget_s=25 if opt.effort!='fast' else 4,solver='native')
            except (ImportError,TimeoutError,negotiated.Congested):
                if opt.repair=='sat' or front:raise
                legalize.repair(p)
        elif front:raise negotiated.Congested('need more tracks for exterior pins')
        else:legalize.repair(p)
    p.validate()
    if plan.compact and not replay and not getattr(p, 'jogs', None):
        from ..pnr.compact_route import squeeze
        p=squeeze(p)
    if opt.activity_edges:
        from ..pnr.activity_route import trim
        p=trim(p,opt.activity_edges,opt.activity_inputs)
    if p.plan.returns:
        from ..pnr.terrace import clear
        p=clear(p,replay=bool(replay) and not opt.activity_edges)
    if plan.compact and plan.c.next and not replay and not getattr(p, 'jogs', None):
        from ..pnr import path_balance
        p=path_balance.balance(p,fast=fast_returns,margin=160)
        if p.plan.returns:
            first=p.clearance
            p=clear(p)
            p.clearance['repaired']+=first['repaired']
        if (opt.objective in ('wallclock','throughput','speed') and opt.iters>=1300
                and p.plan.returns and p.lamp_panel in (None,'4x6')
                and not getattr(plan.c,'program',None)):
            from ..pnr.delay_cut import refine_paths
            p=refine_paths(p,fast=fast_returns)
            if opt.iters>=2000:
                from ..pnr.critical_window import improve
                p=improve(p,fast=fast_returns)
    if hasattr(plan.c, "native_cells"):
        from ..pnr.compact_compound import reserve
        p.native_turns = reserve(p)
    return p


def portfolio(g,fanin,opt,*,workdir=None):
    """Optional co-optimization. Map exactly the same state cuts, keep
    representation-independent names and rank on the final physical die."""
    from .. import selection,abcmap
    large=len(g.nodes)>500
    limit=1 if opt.effort=='fast' else (3 if opt.effort=='high' else 2) if large else 5
    choices=selection.candidates(g,fanin,limit=limit,objective=opt.objective)
    abc=abcmap.candidates(g,fanin,workdir=workdir)
    if large or opt.effort=='fast':
        abc=dict(sorted(abc.items(),key=lambda item:selection.estimate(item[1],opt.objective))[:limit])
    return {**choices,**abc}


def _evaluate(place,pdk,opt,front,grid,ring,row,return_path,wall_budget):
    """Extract and score one vertical return policy on an existing placement."""
    def instantiate(half=150, *, final=False):
        from ..pnr.breakout import base_height
        base=max(74 if ring else 68,base_height(place)) if opt.io=='pads' and not front else 72 if front else opt.base
        if opt.lamp_panel:base=max(110 if opt.lamp_panel in ('8x16','16x16') else 78,base)
        if hasattr(place,'ingress'):
            from ..pnr import near_place
            # Leave room for the lowest copies and their support pads,
            # preserving the common phase of all physical clocks.
            low = pdk["min_y"] + near_place.ingress_drop(place) + 8
            base = max(base, 4 * math.ceil(low / 4))
        clock_link=dict(span=opt.clock_span,line=opt.clock_line or opt.io) if opt.clock_span else None
        base = max(base, opt.base)
        if hasattr(place.plan.c, "physical_groups") and opt.base == Options.base:
            # Preserve the relative phase of every tap while using negative
            # Java heights for deep designs. Recheck *actual* voxels in Chip.
            from ..pnr import clustered
            gap = sum(clustered.clearances(place.plan).values()) if hasattr(place.plan.c, "partition") else (
                4 * len(set(place.plan.returns.values())))
            extra = 8 if getattr(place.plan.c, "word_strips", None) else 0
            ceiling = pdk["max_y"] - 4 * place.plan.depth - gap - 12 - extra
            base -= 4 * max(0, math.ceil((base - ceiling) / 4))
        p=Chip(place,pdk,opt.io,base,half,input_span=opt.input_span,clock_link=clock_link)
        if hasattr(p, 'local_routes'):
            row['local_routes'] = p.local_routes
        if (not getattr(place, "sparse", False)
                and (hasattr(place, 'native_turns') or hasattr(place, 'ingress'))):
            from ..pnr import compact_compound
            row['compound']=compact_compound.apply(p,min_shared=1,max_extra_rt=3)
        if getattr(place, "sparse", False):
            from . import native_cells, word_gate
            row["compound"] = dict(
                model="folded-mesh-1", write_gating=word_gate.report(place.plan.c),
                mapped_primitives=native_cells.stats(getattr(place.plan.c, "native_cells", ())),
                **place.plan.folding,
            )
        if p.packed and p.clock and return_path in ('wall','critical'):
            from .. import wallgrid
            selected=None
            margins={} if opt.wall_phases>1 else None
            if return_path=='critical':
                selected,row['wall_timing']=wallgrid.select_critical(p,opt.cycle,wall_budget,opt.half_rt,margins=margins)
                if opt.activity_wall_peak:
                    from ..pnr.activity_route import extra_walls
                    selected,row['activity_walls']=extra_walls(
                        p,selected,opt.activity_edges,opt.activity_inputs,opt.activity_wall_peak,wall_budget)
            counts=row['wallgrid']=wallgrid.retrofit(p,selected)
            if margins is not None:
                from ..pnr.activity_route import stagger_walls
                row['wall_schedule']=stagger_walls(p,margins,opt.activity_edges,opt.activity_inputs,opt.wall_phases)
            if not counts.get('converted'):
                if return_path=='wall':raise ValueError('no legal folded wall return in this grid')
                row['return_path']='column'
            else:
                row['return_path']='wall' if not counts.get('retained') else 'mixed'
        if opt.lamp_panel or p.distributed_io or row.get("frame"):
            from ..pnr.chunk_fit import place_panel
            deck = bool(opt.lamp_panel and opt.panel_deck and not p.distributed_io)
            # A front panel may have a decorative service platform extending
            # beyond the die. Bind the actual electrical enclosure separately.
            frame = row.get("frame")
            row["chunk_fit"]=place_panel(p,deck,frame=frame if not deck else None)
            if hasattr(p, "routing_frame"):
                row["frame"] = p.routing_frame
            if getattr(place, "ticket_objective", False):
                from ..pnr.chunk_fit import loaded
                p.ticket_objective = dict(deck=deck, chunks=row["chunk_fit"]["after"])
                if loaded(p.blocks,p.pads,deck=deck)!=p.ticket_objective["chunks"]:
                    raise ValueError("placed footprint differs from the selected chunk phase")
        pins=dict(inputs=p.inputs,outputs=p.outputs,registers=p.registers,clock=p.clock,
                  oscillator=p.oscillator,pads=p.pads,clock_link=p.clock_link)
        if getattr(p, "program_rom", None):
            pins["program_rom"] = p.program_rom
            if p.program_rom.get("hex", {}).get("receiver") in ("balanced", "balanced22"):
                from ..pnr import hex_phase
                row["address_phase"] = hex_phase.apply(p)
        if getattr(p,'near_banks',None):
            pins['near_banks']=p.near_banks
        if p.distributed_io:
            pins['distributed_io']=True
            row['distributed_io']=True
        if final and getattr(p,'program_rom',{}).get('socket'):
            from .. import socket_proof
            row['socket_timing']=socket_proof.bounds(lvs.extract(pins,p.blocks).stats, p.program_rom)
            socket_proof.paint(p)
        result=lvs.extract(pins,p.blocks)
        if result.stats['cts'].get('bank_pulses'):
            p.bank_clock={k:result.stats['cts'][k] for k in ('insertion_rt','bank_pulses')}
        if 'wall_timing' in row:
            after=result.stats['delay_rt']
            if p.oscillator:
                after=2*max(result.stats['cts']['min_half_rt'],
                            (after+16)//2 if opt.cycle=='settled' else 0)
            if after>row['wall_timing']['target_rt']:
                raise ValueError('physical timing misses the selected return budget')
            row['wall_timing']['achieved_rt']=after
        if p.pads:
            from .. import padcheck
            p.pad_result=padcheck.verify(vars(p),result)
        return p,result
    try:
        p,physical=instantiate()
    except ValueError:
        if not grid or not place.buried or opt.cts!='auto':raise
        place.buried=False
        p,physical=instantiate()
    if grid:row['buried']=place.buried
    if hasattr(p,'clock_schedule'):row['htree']=p.clock_schedule
    if ring:
        minimum=physical.stats['cts']['min_half_rt']
        if opt.cycle=='settled':minimum=max(minimum,(physical.stats['delay_rt']+16)//2)
        if opt.half_rt and opt.half_rt<minimum:raise ValueError(f'half period below conservative limit {minimum} RT')
        # Do not retain a whole provisional chip while building its final ring.
        del p,physical
        p,physical=instantiate(opt.half_rt or minimum,final=True)
        if p.oscillator['half_rt']<physical.stats['cts']['min_half_rt']:
            raise ValueError('oscillator too fast for extracted feedback')
        row['period_gt']=p.oscillator['period_gt']
    stats=physical.stats
    mat=stats['materials']
    active=stats['devices']+mat.get('observer',0)+mat.get('powered_rail',0)+mat.get('waxed_copper_bulb',0)
    row.update(size=p.size,volume=p.volume,area=p.area,blocks=len(p.blocks),active=active,
               stages=p.depth,delay_rt=stats['delay_rt'],vias=len(p.vias))
    from .constraints import check_candidate
    from . import wallclock
    wallclock.candidate(row,p,physical,opt,pdk)
    check_candidate(row,opt)
    row['score']=score(row,opt.objective)
    return p,physical


def search(g,pdk,opt,rows,*,workdir=None,return_path='auto',wall_budget=None):
    replay=None
    if opt.floorplan:
        from ..pnr.checkpoint import clock_options,settings
        replay=settings(opt.floorplan)
        opt=clock_options(opt,replay)
    edge_contacts = (opt.io == "rail" or opt.input_span is not None
                     or (opt.clock_span is not None and opt.clock_source != "ring"))
    if opt.topology not in ("auto", "grid"):
        raise ValueError("unknown topology, select the Weave 3 grid")
    if opt.clock_span is not None or opt.clock_line is not None:
        from dataclasses import replace
        if type(opt.clock_span) is not int or not 7<=opt.clock_span<=256:
            raise ValueError('clock span must be between 7 and 256 blocks')
        if (not g.clock or opt.clock_line not in (None,'rail','pads') or opt.io not in ('rail','pads')
                or opt.mapper in ('bulb','compound') or opt.clock_gating or opt.console or opt.lamp_panel):
            raise ValueError('clock span requires ordinary registers and rail or pad wiring')
        if opt.objective=='wallclock' and not replay and opt.clock_line is None:
            # A shorter distribution tree can cost more server work. Keep
            # the same span and placement budget for both physical trunks.
            candidates=[]
            for line in ('pads','rail'):
                trials=[]
                try:
                    result=search(g,pdk,replace(opt,clock_line=line),trials,workdir=workdir,
                                  return_path=return_path,wall_budget=wall_budget)
                except ValueError as exc:
                    if not trials:
                        trials.append(dict(rejected=str(exc)))
                else:
                    candidates.append(result)
                for item in trials:
                    item['clock_line']=line
                    item.pop('selected',None)
                rows.extend(trials)
            if not candidates:
                raise ValueError('no legal wallclock trunk: '+'; '.join(
                    item['rejected'] for item in rows[:3] if 'rejected' in item))
            best=min(candidates,key=lambda result:rank(result[0],opt.objective))
            pareto(rows)
            best[0]['selected']=True
            return best
        if opt.clock_source=='ring':
            if (opt.io!='pads' or edge_contacts or opt.cts not in ('auto','tree') or opt.spread
                    or opt.input_span is not None or (opt.grid and opt.grid[2]!=1)):
                raise ValueError('ring clock span needs a single-bank grid with pads and a balanced tree')
            opt=replace(opt,topology='grid')
        else:
            if opt.grid or opt.floorplan or return_path not in ('auto','wall'):
                raise ValueError('external clock span requires perimeter contacts and wall returns')
    if opt.input_span is not None:
        from dataclasses import replace
        if type(opt.input_span) is not int or not 7<=opt.input_span<=256:
            raise ValueError('input span must be between 7 and 256 blocks')
        if (not g.inputs or opt.io not in ('rail','pads') or opt.grid
                or opt.mapper in ('bulb','compound') or opt.clock_gating or opt.floorplan
                or opt.clock_source=='ring' or opt.console or opt.lamp_panel):
            raise ValueError('long inputs require perimeter rail or pad data inputs and no ring')
    if type(opt.wall_phases) is not int or not 1<=opt.wall_phases<=4:
        raise ValueError('wall phase count must be 1..4')
    if opt.wall_phases>1 and (not opt.activity_edges or return_path!='critical' or opt.clock_source!='ring'):
        raise ValueError('staggered walls require activity profiling, critical returns and a board clock')
    if type(opt.activity_wall_peak) is not int or not 0<=opt.activity_wall_peak<=65536:
        raise ValueError('invalid wall transition allowance')
    if opt.activity_wall_peak and (not opt.activity_edges or return_path!='critical'):
        raise ValueError('profiled walls require --activity-edges and --return-path critical')
    if opt.activity_edges and (not g.clock or edge_contacts):
        raise ValueError('activity profiling requires a clocked grid')
    if opt.lamp_panel and (opt.lamp_panel not in ('4x6','8x16','16x16') or opt.console or opt.io!='pads' or not g.clock or
                           opt.clock_source=='external' or edge_contacts or opt.cts=='trunk'):
        raise ValueError('lamp panel requires a clocked register grid with ring, tree and pads')
    if return_path not in ('wall','column','critical','auto'):raise ValueError('unknown vertical return path')
    if wall_budget is not None and (return_path!='critical' or type(wall_budget) is not int or wall_budget<0):
        raise ValueError('a nonnegative wall budget requires --return-path critical')
    if return_path=='critical' and (not g.clock or edge_contacts):
        raise ValueError('critical returns require a clocked folded grid')
    if opt.console_depth not in (6,8,10) or (opt.console_depth!=10 and not opt.console):
        raise ValueError('use --console with a depth of 6, 8 or 10')
    if replay:
        from dataclasses import replace
        if replay.get('htree') and opt.cts=='auto':opt=replace(opt,cts='htree')
        if return_path=='auto':
            return_path=replay.get('return_path','auto')
            wall_budget=replay.get('wall_budget')
            if return_path=='critical' and not g.clock:
                raise ValueError('critical returns require a clocked folded grid')
        if opt.grid and tuple(opt.grid)!=tuple(replay['grid']):raise ValueError('grid disagrees with routing file')
        opt=replace(opt,topology='grid',grid=tuple(replay['grid']),mapper=replay['mapper'],
                    schedule='alap' if replay['schedule']=='all' else replay['schedule'],padding=replay['padding'])
    if opt.schedule in ('banked','compact') and (not g.clock or edge_contacts
            or opt.mapper in ('bulb','compound') or opt.clock_gating):
        raise ValueError(f'{opt.schedule} scheduling requires a clocked folded grid')
    if opt.schedule=='compact':
        from dataclasses import replace
        if opt.cts not in ('auto','htree') or opt.clock_span is not None:
            raise ValueError('compact scheduling requires the folded H-tree')
        opt=replace(opt,cts='htree',topology='grid')
    if edge_contacts and (opt.grid or opt.floorplan or return_path not in ('auto','wall')):
        raise ValueError('perimeter contacts require an automatic grid and wall returns')
    if opt.cts=='htree' and not g.clock:raise ValueError('H-tree requires registers')
    if g.clock and opt.cts in ('tree','buried','htree') and (edge_contacts):
        raise ValueError('the balanced clock tree requires the folded grid')
    if opt.mapper=='bulb' or opt.clock_gating:
        from ..pnr import bulb
        return bulb.candidate(g,pdk,opt,rows)
    if opt.schedule=='clustered':
        from . import near_flow
        return near_flow.search(g,pdk,opt,rows,replay,return_path,wall_budget,workdir=workdir)
    write_gating = bool(
        g.next_bits and opt.schedule in ("auto", "weave3")
        and not opt.lamp_panel and (not opt.grid or opt.grid[2] >= 8)
        and not edge_contacts
        and opt.cts in ("auto", "htree") and not opt.clock_span
        and opt.mapper not in ("bulb", "compound") and not getattr(opt, "submitted_cell", None)
        and (not replay or (replay.get("htree") and replay["schedule"] == "weave3"))
    )
    ports = {}
    if write_gating:
        from .word_gate import project
        g, ports = project(g)
    large=len(g.nodes)>500
    choices={}
    if opt.mapper not in ('auto','refine'):modes=[opt.mapper]
    elif opt.effort=='fast' and opt.objective=='wallclock':modes=['cut4d','factor']
    elif opt.effort=='fast':modes=['cut4d' if g.clock else 'factor']
    elif large:modes=['cut4d','factor','select-cut'] if opt.effort!='high' else ['cut4d','cut3','factor','sop']
    else:modes=['factor','parity','sop','cut3','cut4d']
    # Keep each selected graph until routing. A logic-only estimate cannot
    # predict congestion or the cost of the actual clock and IO terminals.
    if opt.mapper=='portfolio':
        choices=portfolio(g,pdk['fanin'],opt,workdir=workdir)
        modes=list(choices)+(['cut4d','factor'] if opt.effort!='fast' else [])
    elif opt.mapper=='select' or (opt.mapper in ('auto','refine') and not replay and
             opt.effort!='fast' and (not large or opt.effort=='high')):
        from .. import selection
        limit=1 if opt.effort=='fast' else 2 if large else 5
        choices=selection.candidates(g,pdk['fanin'],limit=limit,objective=opt.objective)
        modes=list(choices)+([] if opt.mapper=='select' else modes)
    screen=None
    if (opt.mapper=='auto' and opt.effort=='fast' and not opt.grid and not replay and not opt.lamp_panel
            and not opt.activity_edges and not getattr(g,'program_rom',None)):
        from ..synth.fast import compact_feedback
        alternative=compact_feedback(g,pdk['fanin'],opt.objective)
        if alternative:
            name,circuit,screen=alternative
            choices[name]=circuit
            modes.insert(0,name)
    if opt.mapper=='refine':
        from .. import native_refine
        extra=native_refine.candidates(g,pdk['fanin'],limit=1 if opt.effort=='fast' else 2,objective=opt.objective)
        choices.update(extra)
        modes.extend(extra)
    from ..pnr.compound import candidate
    best=candidate(g,pdk,opt,rows) if opt.input_span is None and opt.clock_span is None else None
    if opt.mapper=='compound':
        pareto(rows)
        best[0]['selected']=True
        return best
    schedules={'weave3':['weave3'],'auto':(['balanced'] if large else [True,False]),'early':[False],'late':[True],'alap':['all'],'balanced':['balanced'],'banked':['banked'],'compact':['compact']}[opt.schedule]
    from ..pnr import weave3
    from .native_cells import bind as bind_native
    if opt.schedule in ("auto", "weave3"):
        schedules = ["weave3"]
    if opt.grid:schedules=schedules[:1]
    seen=set()
    for mode in modes:
        # Spend the same two scheduling trials on one cover. The original
        # cut is a fallback only if no refined placement satisfies all limits.
        if screen and best is not None and opt.objective!='wallclock':break
        if large and best is not None and opt.effort!='high' and opt.schedule=='auto':break
        if mode in choices:c=choices[mode]
        elif mode.startswith('refine-'):
            from .. import native_refine
            objective=(replay or {}).get('mapping_objective',opt.objective)
            c=native_refine.cover(g,mode,pdk['fanin'],objective=objective)
        elif mode.startswith('abc-'):
            from .. import abcmap
            c=abcmap.cover(g,mode,pdk['fanin'])
        elif mode.startswith('select-'):
            from .. import selection
            c=selection.cover(g,mode,pdk['fanin'],objective=(replay or {}).get('mapping_objective',opt.objective))
        else:c=fabric.cover(g,mode,fanin=pdk['fanin'])
        if getattr(g,'program_rom',None):
            from ..pnr.program_bus import bind
            c=bind(c,g.program_rom)
        if opt.lamp_panel=='16x16':
            from ..pnr.panel_distribution import share_decoders
            c=share_decoders(c,pdk['fanin'])
        if getattr(g,'initial_state',None):
            c.initial_state=g.initial_state
        if 'weave3' in schedules:
            bind_native(c, write_gating=write_gating, ports=ports)
        supported=(not getattr(c, 'write_enable', None) and bool(c.state) and len(c.state)<=24 and
                   set(c.outputs.values())<=set(c.state.values()) and len(set(c.outputs.values()))==len(c.outputs))
        auto=bool(c.state) and (set(c.outputs.values())<=set(c.state.values()) or
             (opt.io=='pads' and len(c.inputs)<=8 and len(c.outputs)<=32))
        ring=bool(opt.lamp_panel) or opt.clock_source=='ring' or (opt.clock_source=='auto' and auto and not edge_contacts and opt.cts!='trunk')
        front=ring and not opt.lamp_panel and supported and not opt.spread and opt.cts not in ('buried','htree') and (not opt.grid or opt.grid[2]==1)
        if ring and opt.clock_span is not None and not front:
            raise ValueError('ring clock span requires up to 24 state bits and direct, distinct registered outputs')
        if replay and front!=replay['front']:raise ValueError('board type disagrees with checkpoint')
        if ring and (not c.state or edge_contacts or opt.cts=='trunk'):
            raise ValueError('clock board requires a sequential grid and balanced tree')
        if ring and not front and opt.io=='local':raise ValueError('multi-bank clock board requires exposed pads')
        for late in schedules:
            if late == "weave3":
                plan = weave3.schedule(c, perimeter=edge_contacts)
                # A fixed edge wall, panel or external line comes with a
                # specified pin escape. Unconstrained pad boards share
                # the same three-dimensional router as the storage decks.
                if replay:
                    plan.folded = "mesh" in replay
                elif (not edge_contacts and not front and opt.io == "pads" and not opt.grid
                      and not opt.lamp_panel and not opt.clock_span and not opt.input_span
                      and not opt.activity_edges and opt.cts in ("auto", "htree")):
                    plan.folded = True
                if (getattr(c, "word_strips", None) and not getattr(c, "program", None)
                        and not plan.returns):
                    c.register_pitch = replay.get("register_pitch", 8) if replay else 6
            else:
                plan=fabric.plan(c,late)
            key=tuple(tuple(row.items()) for row in plan.rows)
            if key in seen:continue
            seen.add(key)
            trial=[]
            frames = {}
            if edge_contacts:
                trial.append(("grid", None))
            elif plan.depth > 0:
                if late == "weave3" and not opt.grid:
                    for frame in weave3.frames(plan, front=front, panel=opt.lamp_panel, clock_span=opt.clock_span):
                        frames[frame.grid] = frame
                        trial.append(('grid', frame.grid))
                else:
                    trial.extend(('grid',gsize) for gsize in grids(plan,opt,front))
            for topology,grid in trial:
                row=dict(mapper=mode,topology=topology,grid=grid,schedule=late if isinstance(late,str) else 'late' if late else 'early',
                         seed=opt.seed,gates=len(c.gates))
                if grid in frames:
                    row["frame"] = frames[grid].record()
                elif replay and "frame" in replay:
                    row["frame"] = replay["frame"]
                if screen and mode in choices:row['cover_screen']=screen
                rows.append(row)
                try:
                    place=weave3.edge_route(plan, seed=opt.seed, iters=opt.iters, repair=opt.repair,
                                             radius=opt.radius) if edge_contacts else run_grid(
                        plan,grid,opt,front,fast_returns=return_path in ('wall','critical'))
                    if edge_contacts:
                        row["final_grid"] = place.grid
                        row["edge_contacts"] = True
                        row["continuation"] = place.history
                    if grid in frames:
                        row["frame"] = frames[grid].record(place)
                    if grid:
                        place.tree=bool(c.state) and opt.cts!='trunk'
                        place.htree=opt.cts=='htree' or bool(
                            late == "weave3" and opt.cts == "auto" and c.state and not front and
                            (not replay or replay.get("htree")))
                        place.buried=bool(c.state) and (opt.cts in ('buried','htree') or (opt.cts=='auto' and bool(replay and replay.get('buried'))) or
                          (opt.cts=='auto' and large and not replay and not front and
                           not opt.grid and place.plan.depth>=12))
                        if place.htree:place.buried=True
                        place.ring=ring
                        place.tight_spine=bool(front and ((replay or {}).get("tight_spine") or
                            (not replay and opt.mapper=="auto")))
                        if place.tight_spine:row["tight_spine"]=True
                        place.console=opt.console or bool(opt.lamp_panel)
                        place.console_depth=opt.console_depth
                        row['negotiation_overflow']=place.collisions
                        row['sat']=getattr(place,'sat_stats',None)
                        row['padding']=opt.padding
                        row['final_grid']=place.grid
                        if hasattr(place,'activity'):row['activity']=place.activity
                        if hasattr(place,'clearance'):row['shelf_clearance']=place.clearance
                        if hasattr(place,'path_balance'):row['feedback_paths']=place.path_balance
                        if hasattr(place,'delay_cut'):row['timing_cut']=place.delay_cut
                        if hasattr(place,'critical_window'):row['critical_window']=place.critical_window
                        if hasattr(c,'decoder_stats'):row['decoder_sharing']=c.decoder_stats
                        if hasattr(place.plan,'distribution'):row['distribution']=place.plan.distribution
                        if hasattr(place,'split_count'):
                            row['track_split']=dict(extra=place.split_count,rounds=place.split_rounds)
                        row['continuation']=getattr(place,'history',[])
                    if opt.console and (not grid or not ring or front or opt.io!='pads'):
                        raise ValueError('the panel needs a multi-column oscillator grid and external pads')
                    # Search vertical timing alternatives on the same legal
                    # coordinates. A fallback must not mutate an earlier winner.
                    policies=[return_path]
                    if (return_path=='auto' and grid and c.clock and not replay
                            and opt.effort!='fast'
                            and (opt.objective in ('speed','throughput','wallclock') or opt.effort=='high')):
                        policies=['column','critical','wall']
                    if (return_path=='auto' and grid and c.clock and not replay
                            and opt.effort=='fast' and not large and opt.mapper=='auto'
                            and opt.objective in ('speed','throughput','wallclock')):
                        policies=['column','critical']
                    clean=row.copy()
                    accepted=False
                    for variant,policy in enumerate(policies):
                        if variant:
                            row=clean.copy()
                            rows.append(row)
                        if len(policies)>1:
                            from copy import copy
                            template=copy(place)
                            row['vertical_policy']=policy
                            row['return_path']=policy
                        else:template=place
                        try:
                            p,physical=_evaluate(template,pdk,opt,front,grid,ring,row,policy,wall_budget)
                        except (ValueError,OSError,TimeoutError) as exc:
                            row['rejected']=str(exc)
                            continue
                        accepted=True
                        if best is None or rank(row,opt.objective)<rank(best[0],opt.objective):
                            best=(row,p,physical)
                    if (accepted and (large or late=='weave3') and grid and opt.effort!='high' and
                        not opt.grid and not place.collisions and not replay):
                        # The larger seed is a fallback for a congested die.
                        break
                except (ValueError,OSError,TimeoutError) as exc:
                    row['rejected']=str(exc)
    pareto(rows)
    if not best:
        raise ValueError('no legal physical plan: '+'; '.join(r['rejected'] for r in rows[:3]))
    best[0]['selected']=True
    return best
