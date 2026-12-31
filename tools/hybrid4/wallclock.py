"""Independent monotone command strobes with vertically repeated wall listeners.

Every edge toggles one bulb per tap once. Stability of this phase invariant
is separately tested from the command barrier through three disk reloads.
No combinational or data wires may drive the wall.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from rededa.export import anvil
from rededa.pnr.hex import E, N, W
from tools.weave3_micro.meter import require

WALL = "deepslate_brick_wall"
BRACE = "gray_stained_glass"
BULB = "waxed_copper_bulb"


def install(t, x, z, levels, key="capture"):
    head = max(levels) + 5
    t.block(x-3,z,head-1)
    t.pin(key,x-3,z,head-1,side=W)
    t.diode(x-2,z,E,head-1,delay=1)
    t.block(x-1,z,head-1)
    t.put(x-1,z,"iron_trapdoor[half=bottom,facing=west]",head)
    t.put(x+1,z,BRACE,head-1)
    for y in range(min(levels),head+1):
        t.put(x,z+1,BRACE,y)
        if y in levels:
            t.put(x,z-1,"observer[facing=south]",y)
            t.put(x,z-2,BULB,y,late=True)
            t.diode(x,z-3,N,y)
            t.block(x,z-4,y)
        else:
            t.put(x,z-1,BRACE,y)
        extra = "east=low,west=low," if y==head-1 else ""
        t.put(x,z,f"{WALL}[{extra}north=low,south=low,up=false]",y)


@dataclass
class Spine:
    raw: dict
    head: tuple
    readers: tuple


def _shaft(blocks, x, z, heights, controls):
    """Check one actuator against the original layout, including adjacent columns."""
    def kind(q):
        return blocks.get(q,"air").partition("[")[0]

    lo,high = min(heights),max(heights)
    require(len(heights)==high-lo+1 and kind((x,high+1,z))=="air","broken or capped shaft")
    raw = {}
    kept = set()
    readers = []

    def check(q,material,keep=False):
        require(blocks.get(q)==material,f"missing or altered clock primitive {q} {material}")
        if keep:
            kept.add(q)
        else:
            raw[q]=material

    control = (x-4,high-1,z)
    require(control in controls,"wall command is not an isolated input")
    check(control,"lever[face=wall,facing=west]",True)
    check((x-3,high-1,z),"cyan_concrete",True)
    check((x-2,high-2,z),"glass")
    check((x-2,high-1,z),"repeater[delay=1,facing=west]")
    check((x-1,high-1,z),"cyan_concrete")
    check((x-1,high,z),"iron_trapdoor[half=bottom,facing=west]")
    check((x+1,high-1,z),BRACE)
    for y in range(lo,high+1):
        wall = (x,y,z)
        name,props=anvil._parse(blocks[wall])
        attrs={**anvil._defaults(name),**props}
        require(attrs["up"]=="false" and attrs["waterlogged"]=="false"
                and attrs["north"]==attrs["south"]=="low"
                and attrs["east"]==attrs["west"]==("low" if y==high-1 else "none"),
                f"invalid brace or post phase {wall}")
        raw[wall]=blocks[wall]
        for side in (-1,1):
            if y<high-1 or (y==high and side==1):
                require(kind((x+side,y,z))=="air",f"unplanned horizontal contact at {wall}")
        check((x,y,z+1),BRACE)
        north=(x,y,z-1)
        if kind(north)!="observer":
            check(north,BRACE)
            continue
        require(high-y>=5,"observer too close to actuator")
        check(north,"observer[facing=south]")
        check((x,y,z-2),BULB)
        reader=(x,y,z-3)
        check(reader,"comparator[mode=compare,facing=south]",True)
        check((x,y-1,z-3),"glass",True)
        check((x,y,z-4),"cyan_concrete",True)
        for dx,dy in ((1,0),(-1,0),(0,1),(0,-1)):
            require(kind((x+dx,y+dy,z-2))=="air","foreign bulb contact")
        require(all(kind((x+d,y,z-3))=="air" for d in (-1,1)), "clock reader side input")
        readers.append(reader)
    require(readers and readers[0][1]==lo, "unobserved wall tail")
    # The input repeater vanishes in the reduced network. A hidden side lock
    # or an additional strong driver at its rear must be rejected here.
    require(all(kind(p)=="air" for p in ((x-2,high-1,z-1),(x-2,high-1,z+1),
                                        (x-3,high-1,z-1),(x-3,high-1,z+1),
                                        (x-3,high-2,z),(x-3,high,z))),
            "wall command has another contact")
    require(all(kind(p)=="air" for p in ((x-1,high+1,z),(x-1,high,z-1),(x-1,high,z+1),
                                        (x-2,high,z),(x-1,high-1,z-1),(x-1,high-1,z+1),
                                        (x-1,high-2,z))), "wall actuator has another contact")
    return control, Spine(raw,(x,high,z),tuple(readers)), kept


def recover_many(blocks, controls):
    """Recover every wall from its physical column and direct lever.

    Controls can include unrelated inputs in any order. Each column is
    checked before *any* block is removed, so a neighbouring assembly can
    neither hide a contact nor lend a brace to another shaft.
    """
    candidates = frozenset(controls)
    columns = defaultdict(list)
    devices = set()
    for p,state in blocks.items():
        kind = state.partition("[")[0]
        if kind == WALL:
            x,y,z = p
            columns[x,z].append(y)
        if kind in {WALL,"observer",BULB,"iron_trapdoor"}:
            devices.add(p)
    require(columns, "no wall shaft")
    links,spines = {},{}
    owned,removed = set(),set()
    for (x,z),heights in sorted(columns.items()):
        control,spine,kept = _shaft(blocks,x,z,heights,candidates)
        require(control not in spines, "one command assigned to multiple wall shafts")
        require(owned.isdisjoint(spine.raw) and owned.isdisjoint(kept),
                "wall shafts share a physical contact")
        owned.update(spine.raw)
        owned.update(kept)
        removed.update(spine.raw)
        links.update(dict.fromkeys(spine.readers,control))
        spines[control] = spine
    require(devices <= removed, "unverified wall receiver")
    return {p:s for p,s in blocks.items() if p not in removed},links,spines


def recover(blocks, capture):
    """Single-command interface retained for the ALU and single-wall memories."""
    clean,links,spines = recover_many(blocks,(capture,))
    return clean,links,spines[capture]


def expand(spine, active, image):
    """Expected settled voxel states including all moving wall arms."""
    flag=str(bool(active)).lower()
    for p,raw in spine.raw.items():
        k,d=anvil._parse(raw)
        props=d.copy()
        if k==WALL:
            props["up"]=flag
            if p==spine.head:
                props["west"]="low" if active else "none"
            else:
                props["north"]=props["south"]="tall"
                # The open door adds a west arm to the top wall. Its footprint
                # covers the matching arm of the four-way junction below it.
                if p[1]+1==spine.head[1] and active:
                    props["west"]="tall"
        elif k=="iron_trapdoor":
            props.update(powered=flag,open=flag)
        elif k==BULB:
            props.update(lit=flag,powered="false")
        elif k=="repeater":
            props.update(powered=flag,locked="false")
        image[p]=anvil._state(k,props)
    return image
