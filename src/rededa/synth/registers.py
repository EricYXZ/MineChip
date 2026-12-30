"""A scheduled edge is committed by a locked-repeater pair, then broadcast
downward via a side-actuated wall. Never observe a pre-latch data signal.
"""
from ..pnr.layout import LAMP,TORCH


def close(chip):
    p=chip
    c=p.plan.c
    h=p.top
    y=p.base
    if p.depth%2 or h<y+8 or not c.state:
        raise ValueError('state rows need positive even depth')
    p.tag='CLK'
    p.role='clock'
    root=(-5,h-2,-5)
    if getattr(p,'clock_link',None):
        from ..pnr.fastline import clock
        clock(p,root,**p.clock_link)
    else:
        p.inputs[p.clock]=(-5,h-2,-6)
        p.put(p.inputs[p.clock],'lever[face=wall,facing=north]')
    p.solid(root,'clock')
    # Equal delay for the two rails: inverter + repeater versus two repeaters.
    for x,dx in [(-3,1),(-7,-1)]:
        p.diode((x-dx,h-2,-5),(dx,0),'support_clock')
        p.solid((x,h-2,-5),'clock')
        if x==-3:p.wall_torch((x,h-2,-4),(0,1))
        else:p.diode((x,h-2,-4),(0,1),'support_clock')
        for z in range(-3,4*len(c.state)-1):
            if z%2:
                p.diode((x,h-2,z),(0,1),'support_clock')
            else:
                p.solid((x,h-2,z),'clock')
        for j in range(len(c.state)):
            z=4*j
            p.put((x,h-1,z+2),TORCH)
            p.solid((x,h,z+2),'clock')
            p.diode((x,h,z+1),(0,-1),'support_clock')
    for j,(name,q) in enumerate(c.state.items()):
        z=4*j
        p.role='register'
        p.tag='FF.'+name
        for x in range(-8,0):
            if x%2 or x==-8:
                p.diode((x,h,z),(-1,0),'support_register')
            else:
                p.solid((x,h,z),'register')
        p.role='return'
        p.put((-9,h,z),'iron_trapdoor[half=bottom,facing=east]')
        for b in range(y+2,h+1):
            p.solid((-10,b,z-1),'spine')
            p.solid((-10,b,z+1),'spine')
            p.put((-10,b,z),p.palette['return']+'[north=low,south=low,up=false]')
        p.put((-10,y+1,z),'observer[facing=up]')
        p.put((-10,y,z),'waxed_copper_bulb')
        p.diode((-9,y,z),(1,0),'support_register',True)
        p.role='register'
        if q in c.outputs.values():
            p.put((-8,y,z),LAMP)
            p.pins[q]=(-8,y,z)
        else:p.solid((-8,y,z),'register')
        for x in range(-7,0):
            if x%2:p.diode((x,y,z),(1,0),'support_register')
            else:p.solid((x,y,z),'register')
        p.registers[name]=dict(master=(-3,h,z),slave=(-7,h,z),q=(-8,y,z),d=(0,h,z))
        p.events.append(dict(kind='wall',source=(-9,h,z),receiver=(-10,y,z),destination=(-8,y,z)))


def columns(p):
    """8 x 4 bank tiles. The odd/odd holes in all four-layer crosspoints
    line up, leaving a continuous vertical shaft for each registered output.
    A slave can change only once per edge, unlike an ordinary logic net.
    """
    t=p.top+4
    p.tag='CLK'
    p.role='clock'
    p.bank_top=t
    from ..pnr import gated_word
    gated_word.prepare(p)
    if p.write_sites and (p.front or not getattr(p.pack, "htree", False)):
        raise ValueError("gated register landings require a balanced H-tree")
    if hasattr(p.pack,'fast_trunk'):
        from ..pnr.fast_trunk import distribute
        distribute(p, floor=p.base - 30 if getattr(p.pack,'lower_pins',None) else None)
    elif getattr(p.plan,'returns',None):
        from ..pnr.terrace import distribute
        distribute(p)
    elif p.front:
        from ..clocktree import tree
        tree(p)
    elif getattr(p.pack,'tree',False):
        from ..pnr.forest import distribute
        distribute(p)
    else:
        trunk(p)
    if p.strip_roots:
        if p.top in p.gated_tops:
            p.bank_top += gated_word.extra_height(p.plan.c)
        p.clock_schedule["word_distribution_rt"] = gated_word.extra_rt(p.plan.c)
        p.clock_schedule["word_pulse_sources"] = len(p.strip_roots)
        p.clock_schedule["balanced_in_tree"] = sum(v == 0 for v in p.phase_residual.values())
    bank_tiles(p)


def trunk(p):
    sites=p.pack.sites
    t=p.top+4
    xx=sorted({x for x,z in sites.values()})
    # Single two-block-pitch trunk. Feed at its midpoint to halve insertion
    # delay and run the two phases over matched lengths in each column.
    mid=xx[len(xx)//2]+3
    p.inputs[p.clock]=(mid,t-2,-6)
    p.put(p.inputs[p.clock],'lever[face=wall,facing=north]')
    for u in range(xx[0]+3,xx[-1]+4):
        if u%2:p.solid((u,t-2,-5),'clock')
        else:p.diode((u,t-2,-5),(1 if u>mid else -1,0),'support_clock')
    for x in xx:
        zs=[z for xx0,z in sites.values() if x==xx0]
        p.diode((x+3,t-2,-4),(0,1),'support_clock')
        p.solid((x+3,t-2,-3),'clock')
        for a,sign in ((x+1,-1),(x+5,1)):
            p.diode((a-sign,t-2,-3),(sign,0),'support_clock')
            p.solid((a,t-2,-3),'clock')
            if sign==-1:p.wall_torch((a,t-2,-2),(0,1))
            else:p.diode((a,t-2,-2),(0,1),'support_clock')
            for z in range(-1,max(zs)+3):
                if z%2:p.diode((a,t-2,z),(0,1),'support_clock')
                else:p.solid((a,t-2,z),'clock')
            for z in zs:
                p.put((a,t-1,z+2),TORCH)
                p.solid((a,t,z+2),'clock')
                p.diode((a,t,z+1),(0,-1),'support_clock')
def _state_receivers(p):
    """Validate physical Q ingress independently of the placement cost model."""
    layers = getattr(p.plan, "state_layers", {})
    if not layers:
        return {}
    c = p.plan.c
    cut = getattr(c, "partition", None)
    if (not getattr(p.pack, "sparse", False) or getattr(c, "register_pitch", 8) != 6
            or cut is None or getattr(c, "cluster_cover", None) != "native"):
        raise ValueError("elevated Q requires a compact native compute mesh")
    fixed = set(getattr(cut.main, "fixed_registers", ()))
    fixed.update((getattr(c, "program", None) or {}).get("address", ()))
    fixed.update(c.ingress.inputs)
    fixed.update(k for k, n in c.state.items() if n in c.outputs.values())
    first = {}
    for d, row in enumerate(p.plan.rows):
        for gate in row.values():
            if gate:
                for arg in gate.args:
                    if arg in layers:
                        first.setdefault(arg, d)
    result = {}
    for name, node in c.state.items():
        if node not in layers:
            continue
        d = layers[node]
        if (type(d) is not int or d <= 0 or d % 2 or name in fixed
                or d > p.plan.end(name) - 2 or first.get(node, 0) <= d
                or p.plan.rows[d].get(node, False) is not None):
            raise ValueError("invalid or protected elevated Q landing")
        result[node] = p.stages[d]["y"]
    if len(result) != len(layers):
        raise ValueError("elevated Q has no physical register")
    return result


def _receiver_bottom(p, x, z, level):
    """Fit the two read diodes and dry bulb underneath a raised Q contact.

    A glass bed can meet an H-tree branch. Descend in complete inverter
    pairs until the reader has its own isolated volume. Keep the launch
    itself on the chosen plane, including every additional restoring torch.
    """
    offsets = ((7, 0, 1), (6, -1, 1), (6, 0, 1), (5, -1, 1), (5, 0, 1),
               (4, 0, 1), (4, 0, 0), (8, 0, 1), (7, -1, 1), (7, 0, 0), (7, 0, 2))
    for y in range(level - 3, p.base - 3, -4):
        if not any((x + dx, y + dy, z + dz) in p.blocks for dx, dy, dz in offsets):
            return y
    return p.base - 3


def bank_tiles(p):
    c=p.plan.c
    from .word_gate import data_offset
    from ..pnr import toggle_copy
    p.reserved_copies = set()
    p.priority_copies = (toggle_copy.read_launches(c)
                         if getattr(p.pack, "sparse", False) else set())
    # Each pair of screen rows shares a routing plane. Dropping the
    # receiver in multiples of four preserves Q polarity through the
    # additional vertical inverter pairs on the path back into the ALU.
    drop={}
    from ..pnr.pixel_panel import DEEP, SIZES
    panel=getattr(p.pack,'lamp_panel',None)
    if panel in DEEP:
        width,_=SIZES[panel]
        drop={v:(i//(2*width))*4 for i,v in enumerate(c.outputs.values())}
    if getattr(c,'program',None):
        from ..pnr.program_bus import ADDRESS_DROP, DIRECT_DROP
        address_drop=DIRECT_DROP if c.program.get('direct') else ADDRESS_DROP
        address_drop += getattr(p.pack, "address_branch_drop", 0)
        drop.update({c.state[name]: address_drop for name in c.program['address']})
    returns=getattr(p.plan,'returns',{})
    elevated = _state_receivers(p)
    for name,(x,z) in p.pack.sites.items():
        top=p.stages[returns[name]]["y"] if name in returns else p.top
        t=top+4 if name in returns else p.bank_top
        if name in returns and (x,z) in getattr(p, "write_sites", {}):
            from ..pnr.gated_word import extra_height
            t += extra_height(c)
        leaf = x + getattr(p, "clock_shift", 0), z
        if leaf in getattr(p, "phase_heights", {}):
            t=top+4+p.phase_heights[leaf]
        q=c.state[name]
        high=p.base-3-drop.get(q,0)
        branched=name in getattr(p.pack,'branch_names',())
        low=(not branched and name in getattr(p.pack,'lower_pins',{}))
        level0=p.pack.switch_level if low else elevated.get(q,p.base)
        y=level0-3 if low else high
        if q in elevated:
            if branched or low or q in drop:
                raise ValueError("an elevated state cannot drive a second physical interface")
            y = _receiver_bottom(p, x, z, level0)
        p.tag='FF.'+name
        p.role='register'
        lead = data_offset(c, name)
        for h in range(top,t,2):
            p.put((x+lead,h+1,z),TORCH)
            p.solid((x+lead,h+2,z),'register')
        for j in range(lead+1,8):
            if j == 7 or (not lead and j in (2,4)):p.solid((x+j,t,z),'register')
            else:p.diode((x+j,t,z),(1,0),'support_register')
        p.role='return'
        src=x+7,t,z+1
        p.put(src,'iron_trapdoor[half=bottom,facing=south]')
        for v in range(y+1,t):
            p.put((x+7,v,z+1),'observer[facing=up]')
        dst=x+7,y,z+1
        p.put(dst,'waxed_copper_bulb')
        p.role='register'
        p.diode((x+6,y,z+1),(-1,0),'support_register',True)
        p.diode((x+5,y,z+1),(-1,0),'support_register')
        tap=x+4,y,z+1
        if q in c.outputs.values() and not p.front and not low and not getattr(p,'distributed_io',False):
            p.put(tap,LAMP)
            p.pins[q]=tap
        else:p.solid(tap,'register')
        if branched and toggle_copy.priority(p, name, tap):
            p.reserved_copies.add(name)
        else:
            p.wall_torch((x+4,y,z),(0,-1))
            for level in range(y+1,level0,2):
                p.solid((x+4,level,z),'register')
                p.put((x+4,level+1,z),TORCH)
        p.registers[name]=dict(master=(x+lead+1,t,z),slave=(x+5,t,z),q=tap,d=(x+lead,t,z))
        if (x,z) in getattr(p, "write_sites", {}):
            slave = (x+5,t,z)
            p.registers[name] = dict(storage="locked_repeater", slave=slave, q=slave,
                                     d=(x+4,t,z), lock=(x+5,t,z+1), feedback=tap)
            p.cells.append(dict(stage=p.plan.end(name),id=c.next[name],kind="DFFE",
                                pos=slave,pins=[c.next[name],c.write_enable[name]],bypass=False))
        if low:
            from ..pnr.near_emit import tap_compute
            p.solid((x+4,level0,z),'register')
            visible=q in c.outputs.values() and not getattr(p,'distributed_io',False)
            p.registers[name]['branch']=tap_compute(p,tap,high,visible)
        if branched:
            bottom=p.pack.switch_level + getattr(p.pack, "inlet_lifts", {}).get(name, 0)
            u,h,v=toggle_copy.attach(p,tap,bottom-3,paired=name)
            p.wall_torch((u,h,v-1),(0,-1))
            p.solid((u,h+1,v-1),'register')
            p.put((u,h+2,v-1),TORCH)
            p.solid((u,bottom,v-1),'register')
        p.events.append(dict(kind='column',source=src,receiver=dst,destination=tap))
