"""Process-specific fabrication and observation files, with no logic commands."""
from ..export import xyz,dump

def layer(block):
    b=block.split('[')[0]
    if b.endswith('_wall'):return 1
    if b in ('powered_rail','iron_trapdoor'):return 2
    if b in ('redstone_torch','redstone_wall_torch'):return 4
    if b in ('repeater','comparator','lever'):return 3
    if b=='observer':return 5
    if b=='waxed_copper_bulb':return 6
    return 0

def placement_key(point, block):
    block = block.removeprefix("minecraft:")
    y = point[1]
    return layer(block), -y if block.startswith("observer") else y, point


def chip_files(p,top,out,vectors,period,*,program=None,display=False):
    out.mkdir(parents=True,exist_ok=True)
    data=dict(top=top,format='weave/3',brand='MineChip',inputs=p.inputs,outputs=p.outputs,registers=p.registers,
              clock=p.clock,stages=p.stages,events=p.events,cells=p.cells,vias=p.vias,low=p.low,
              high=p.high,size=p.size,spawn=[-14 if p.clock else -5,59,0],
              blocks=[[*q,b,p.tags[q],p.classes[q]] for q,b in p.blocks.items()])
    if getattr(p,'initial_state',None):
        data.update(initial_state=p.initial_state,idle_state=p.idle_state)
    if getattr(p,'program_rom',None):
        data['program_rom']=p.program_rom
        dump(out/'program-rom.json',p.program_rom)
    if getattr(p,'clock_link',None):data['clock_link']=p.clock_link
    if getattr(p,'pads',None):data['pads']=p.pads
    if getattr(p,'oscillator',None):data['oscillator']=p.oscillator
    if getattr(p,'sram',None):data['sram']=p.sram
    if getattr(p,'memories',None):data['memories']=p.memories
    if getattr(p,'bank_clock',None):data['bank_clock']=p.bank_clock
    if getattr(p,'near_banks',None):
        data.update(near_banks=p.near_banks,ingress_stages=p.ingress_stages,
                    clusters=p.plan.c.cluster_report,bank_clock=p.bank_clock)
    if getattr(p,'ticket_objective',None):data['ticket_objective']=p.ticket_objective
    if getattr(p,'routing_frame',None):data['routing_frame']=p.routing_frame
    if getattr(p,'local_routes',None):data['local_routes']=p.local_routes
    if getattr(p,'captures',None):data['captures']=p.captures
    if getattr(p,'instances',None):
        data['instances']=p.instances
        data['keepouts']=p.keepouts
        data['nets']=[dict(name=k,paths=v) for k,v in p.nets.items()]
        data['core']=p.core
        data['die']=dict(low=p.low,high=p.high)
    if getattr(p,'distributed_io',False):
        data['distributed_io']=True
    elif getattr(getattr(p,'pack',None),'console',False):data['operator_panel']=True
    if getattr(getattr(p,'pack',None),'lamp_panel',None):data['lamp_panel']=p.pack.lamp_panel
    if getattr(p,'instances',None) and p.oscillator and all(q['facing']=='north' for q in p.pads):
        data['operator_panel']=True
    from .. import die, macro_view
    plan=die.manifest(data)
    data.update(die=plan['die'],core=plan['core'],chip_outline=1)
    if data.get('operator_panel') and getattr(p,'dense',False):
        data['console_version']=3
    dump(out/'floorplan.json',plan)
    decor=[]
    if display:
        from .showcase import design
        stage=design(data)
        decor=stage.pop('commands')
        data.update(spawn=stage['spawn'],yaw=stage['yaw'],pitch=stage['pitch'],display=stage['stats'])
        dump(out/'showcase.json',stage)
        dump(out/'views.json',dict(width=1920,height=1200,renderDistance=12,time=4500,nightVision=True,
            views=[dict(name=k,pose=v) for k,v in stage['views'].items() if k in ('overview','iso','top','pins','legend','levels','title','logic','entrance','front','clock','return','outputs','console','outputs_bank','pins_bank')]))
    data['world_name']=f'MineChip  ·  {top}  |  Java 26.4'
    data['blocks']=data.pop('blocks')
    dump(out/'layout.json',data)
    from minechip.paths import desktop_mode
    if not data.get('instances') and not data.get('distributed_io') and not desktop_mode():
        macro_view.render(out)
    first,presets,late=[],[],[]
    # Raise preset slaves only after the clock locks settle. Their startup
    # pulses must finish before the retained bulbs and the D paths arrive.
    seed={p.registers[k]['slave'] for k,v in data.get('initial_state',{}).items() if v and 'slave' in p.registers[k]}
    # The clock and both lock phases must be at rest before any D signal
    # can reach a master. A powered/slave-at-boot would put a toggle receiver
    # one transition out of phase even if its initial lamp appeared dark.
    enable_last=set()
    for reg in [*p.registers.values(),*data.get('captures',{}).values()]:
        if reg.get('storage')=='copper_bulb':continue
        if 'sram' in data or 'memories' in data or reg.get('storage')=='locked_repeater':
            enable_last.add(reg['slave'])
            continue
        x,y,z=reg['d']
        enable_last.add((x,y-1,z) if getattr(p,'packed',False) else (x-1,y,z))
    for q in sorted(p.blocks,key=lambda a:placement_key(a, p.blocks[a])):
        b=p.blocks[q]
        dest=presets if q in seed else late if layer(b)==6 or q in enable_last else first
        dest.append(f'setblock {xyz(q)} minecraft:{b}')
    text='\n'.join([*decor,*first])+'\n'
    for batch in (presets,late):
        if batch:
            text+='# @settle\n'+'\n'.join(batch)+'\n'
    (out/'place.mcfunction').write_text(text,encoding='utf8')
    tasks=[f'wait {period}']
    for kind,ports in [('in',p.inputs),('out',p.outputs)]:
        tasks+=[kind+' '+xyz(q) for q in ports.values()]
    tasks+=['probe '+xyz(c['pos']) for c in p.cells]
    if p.clock:
        tasks.append('clock '+xyz(p.inputs[p.clock]))
        if data.get('clock_link'):
            from ..verify.clockline import watches
            tasks+=['watch '+xyz(pos) for pos in watches(data)]
        receivers={e['destination']:e['receiver'] for e in p.events if e['kind'] in ('column','wall')}
        names=p.registers if 'near_banks' in data else p.plan.c.state
        for k in names:
            reg=p.registers[k]
            direct=('sram' in data or 'memories' in data or
                    reg.get('storage') in ('copper_bulb','locked_repeater'))
            tasks.append('state '+xyz(reg['q'] if direct else receivers[reg['q']]))
    if 'initial_state' in data:
        tasks.append(initial_line(data))
    for i,(a,b) in enumerate(vectors):
        tasks.append(f'test {a or "-"} {b}'+(' '+program.states[i] if p.clock and program else ''))
    if program is None or program.restore:
        a,b=vectors[0]
        tasks.append(f'test {a or "-"} {b}'+(' '+program.states[0] if p.clock and program else ''))
    (out/'test.txt').write_text('\n'.join(tasks)+'\n',encoding='ascii')
    return data


def initial_line(data):
    """Both registered decks use the complete, ordered physical Q list."""
    return 'init '+''.join(str(data['idle_state'][k]) for k in data['registers'])
