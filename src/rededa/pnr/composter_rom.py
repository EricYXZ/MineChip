"""An 11-lane composter ROM with a shared ADC for each three-bit lane.

Each read cell occupies two blocks of pitch along X. Alternate cells feed
the bus from opposite sides. The default subtractor emits 15 minus the
stored level for the selected row, or zero for all other rows. A second
subtractor restores the digit at the end of the lane. Adjacent lanes share
a select block so that an inactive comparator cannot sense a nearby bucket. Stored levels 0..6,8 represent values 0..7.
"""

from __future__ import annotations

from .. import composter_adc, program_rom

DEPTH, WIDTH, LANES = 64, 32, 11


def make(words, *, x=0, y=70, z=0, address_z=None, controls=True, inverted=True):
    """Lay out a complete 6-input ROM with 32 binary outputs and one pad bit."""
    image = tuple(words)
    if len(image)!=DEPTH or any(type(w) is not int or not 0<=w<2**WIDTH for w in image):
        raise ValueError("expected 64 unsigned 32-bit words")
    address = tuple(address_z) if address_z is not None else tuple(range(z,z+36,6))
    if (len(address)!=6 or any(type(v) is not int or v%2 for v in address)
            or any(b-a<6 for a,b in zip(address,address[1:]))):
        raise ValueError("expected six ordered even address tracks at pitch >= 6")
    axes = [address[-1]+(6 if inverted else 5) + 4*i for i in range(LANES)]
    h = 6 if inverted else 8
    if type(x) is not int or type(y) is not int or not -64<=y<=311:
        raise ValueError("invalid ROM origin")
    blocks, inputs, levers, outputs, probes, analog = [], [], [], [], [], []
    cells = [[] for _ in image]
    def put(u,h,v,block,tag,role):
        position=[x+u,y+h,v]
        blocks.append([*position,block,tag,role])
        return position
    def east(u,h,v,tag,role="x"):
        put(u,h-1,v,"cyan_stained_glass",tag,role)
        return put(u,h,v,"repeater[delay=1,facing=west]",tag,role)
    def cmp(u,v,side,tag,role,mode="compare"):
        put(u,h-1,v,"blue_stained_glass",tag,"support")
        return put(u,h,v,f"comparator[mode={mode},facing={side}]",tag,role)
    span = 2 if inverted else 1
    program_rom.decoder(address,lambda row:axes[-1]+(-span if row%2 else span),put,east,inputs)
    if controls:
        for i,base in enumerate(address):
            levers.append(put(-1,0,base,"lever[face=wall,facing=west]",f"A[{i}]","lever"))
    for lane,v in enumerate(axes):
        rail=f"ROM.bus[{lane}]"
        # Eastbound comparator chain, including a zero terminator.
        put(0 if inverted else 2,h,v,"black_terracotta",rail,"tie")
        for row,word in enumerate(image):
            a=2*(row+1)
            # Adjacent inverted lanes share their selection block. With a
            # lone, unpowered block the comparator could see through it
            # and read the next lane's composter.
            side=-1 if (row+(lane if inverted else 0))%2 else 1
            tap=v+side
            tag=f"ROM.digit[{row}][{lane}]"
            level = composter_adc.LEVELS[(word>>(3*lane))&7]
            if inverted:
                # The selected row supplies 15, all others supply 0.
                # Subtracting the local composter strength multiplexes
                # and encodes the selected value in one comparator.
                if lane==0 or side>0:
                    put(a,5,v+2*side,"redstone_torch",tag,"gate")
                    put(a,6,v+2*side,"lime_concrete",tag,"enable")
                cmp(a,tap,"north" if side<0 else "south",tag,"select","subtract")
                cmp(a+1,tap,"east",tag,"read")
                cells[row].append(put(a+2,h,tap,f"composter[level={level}]",tag,"storage"))
                cmp(a-1,v,"west",rail,"bus")
                put(a,h,v,"light_blue_concrete",rail,"bus")
            else:
                # A matching row is low. Lift it without changing polarity.
                put(a,5,tap,"redstone_torch",tag,"gate")
                put(a,6,tap,"lime_concrete",tag,"enable")
                put(a,7,tap,"redstone_torch",tag,"gate")
                put(a,8,tap,"lime_concrete",tag,"enable")
                east(a+1,8,tap,tag,"enable")
                cmp(a+2,tap,"north" if side<0 else "south",tag,"read")
                cells[row].append(put(a+2,h,v+2*side,f"composter[level={level}]",tag,"storage"))
                cmp(a+1,v,"west",rail,"bus")
                put(a+2,h,v,"light_blue_concrete",rail,"bus")
        if inverted:
            cmp(129,v,"west",rail,"bus")
            put(130,h,v,"light_blue_concrete",rail,"bus")
            cmp(131,v,"west",rail,"bus")
            put(132,h,v+1,"redstone_block",rail,"reference")
            analog.append(cmp(132,v,"south",rail,"restore","subtract"))
            put(132,h,v-1,"orange_concrete",rail,"tap")
            cmp(133,v-1,"west",rail,"bus")
            origin=put(134,h,v-1,"orange_concrete",rail,"tap")
        else:
            analog.append(cmp(131,v,"west",rail,"bus"))
            origin=put(132,h,v,"orange_concrete",rail,"tap")
        adc=composter_adc.build(tuple(origin))
        for a,b,c,block,tag,role in adc["rows"]:
            blocks.append([a,b,c,block,f"lane{lane}.{tag}",role])
        outputs.extend(adc["outputs"])
        probes.extend(adc["probes"])
    coords={tuple(r[:3]) for r in blocks}
    if len(coords)!=len(blocks):
        raise ValueError("overlapping composter cells")
    low=[min(q[i] for q in coords) for i in range(3)]
    high=[max(q[i] for q in coords) for i in range(3)]
    return dict(format="minechip/composter-rom-1",blocks=blocks,inputs=inputs,levers=levers,
                cells=cells,analog=analog,inverted=inverted,probes=probes[:WIDTH],spare=probes[WIDTH],
                outputs=outputs[:WIDTH],origin=[x,y,address[0]],address_z=address,axes=axes,
                low=low,high=high,size=[b-a+1 for a,b in zip(low,high)])


def decode(blocks, *, origin, axes, inverted=True):
    """Read mask digits directly from the saved composter block states."""
    from ..export.anvil import _parse
    x,y,_=origin
    if len(axes)!=LANES or any(b-a!=4 for a,b in zip(axes,axes[1:])):
        raise ValueError("invalid composter bus geometry")
    words=[]
    for row in range(DEPTH):
        word=0
        for lane,v in enumerate(axes):
            delta = 1 if inverted else 2
            pos=x+2*(row+2),y+(6 if inverted else 8),v+(-delta if (row+(lane if inverted else 0))%2 else delta)
            name,props=_parse(blocks.get(pos,"air").removeprefix("minecraft:"))
            if name!="composter":
                raise ValueError(f"missing composter at {pos}")
            level=int(props.get("level",0))
            if level not in composter_adc.LEVELS:
                raise ValueError(f"unstable composter at {pos}")
            word |= composter_adc.LEVELS.index(level) << (3*lane)
        if word >= 2**WIDTH:
            raise ValueError(f"set padding bit at word {row}")
        words.append(word)
    return tuple(words)
