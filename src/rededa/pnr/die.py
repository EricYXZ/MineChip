"""Common die geometry, streamable operator records and physical floorplans."""
from __future__ import annotations
from collections import defaultdict
from types import SimpleNamespace
from minechip.paths import PROCESS
import json
from ..voxel import Chip
from .layout import TORCH
from ..clocktree import straight,SOUTH


def bounds(points):
    coordinates=list(zip(*points))
    if len(coordinates)!=3:raise ValueError('empty physical extent')
    return dict(low=tuple(map(min,coordinates)),high=tuple(map(max,coordinates)))


def use(name,kind='',clock='clk'):
    if name==clock or kind=='clock':return 'clock'
    if kind=='run':return 'control'
    return 'data'


def contacts(pads,clock=None):
    return [dict(name=d['name'],position=d['contact'],socket=d['socket'],face=d['facing'],
                 direction='output' if d['kind']=='output' else 'input',
                 use=d.get('use',use(d['name'],d['kind'],clock)))
            for d in pads]


def manifest(data):
    """Die is the electrical envelope including real pad drivers. Keep the
    decorative plate, aisle and signage out of silicon metrics."""
    outer=dict(low=data['low'],high=data['high'])
    # Hand-built Geometry may give every material the same generic route
    # class. The exposed lever or lamp is the port itself, not a core cell.
    # Keep every inward socket, conductor and other active load unless it
    # already has a dedicated peripheral role. Never alter a declared Core.
    terminal_sites={tuple(pin['contact']) for pin in data.get('pads', ())}
    points=[tuple(v[:3]) for v in data['blocks'] if v[5] not in
            ('pad_in','pad_out','pad_trim','input','output','oscillator','clock')
            and not (v[3].partition('[')[0] in ('lever','redstone_lamp')
                     and tuple(v[:3]) in terminal_sites)]
    # Clock distribution may extend beyond the cell rows. Include the data
    # pins and every storage device even when its local role is a clock.
    points.extend(tuple(v[k]) for v in data.get('registers',{}).values()
                  for k in ('master','slave','q','d') if k in v)
    inner=data.get('core') or (bounds(points) if points else outer)
    return dict(format='rededa/abstract-1',kind='chip',name=data['top'],**outer,
                **({'routing_frame':data['routing_frame']} if 'routing_frame' in data else {}),
                size=data['size'],die=outer,core=inner,pins=contacts(data.get('pads',[]),data.get('clock')),
                obstructions=data.get('keepouts',[]),instances=data.get('instances',[]),nets=data.get('nets',[]))


class Geometry(Chip):
    """Build a chip directly from primitive voxels or hard macro geometries."""
    def __init__(self,clock=None,base=68,pdk=None):
        self.pdk=pdk or json.loads(PROCESS.read_text(encoding='utf8'))
        self.palette=self.pdk['palette']
        self.base=base
        self.inputs={};self.outputs={};self.registers={};self.pads=[]
        self.events=[];self.cells=[];self.vias=[];self.stages=[]
        self.blocks={};self.tags={};self.classes={}
        self.oscillator=None;self.clock=clock
        self.plan=SimpleNamespace(c=SimpleNamespace(clock=clock,state={},inputs={},outputs={}))
        self.tag='CORE';self.role='x'
        self.nets=defaultdict(list)
        self.instances=[];self.keepouts=[]
        self.packed=False
        self.interconnect=[]

    def layout(self,name):
        self.refresh()
        keys=['clock','inputs','outputs','registers','stages','events','cells','vias','low','high','size','pads']
        data=dict(top=name,format='weave/3',**{k:getattr(self,k) for k in keys})
        data['blocks']=[[*q,b,self.tags[q],self.classes[q]] for q,b in self.blocks.items()]
        if getattr(self,'sram',None):data['sram']=self.sram
        return data

    def path(self,*pts,net=None):
        pts=[pos for i,pos in enumerate(pts) if not i or pos!=pts[i-1]]
        if len(pts)>1:self.nets[net or self.tag].append(pts)

    def up(self,src,height,material='gate',record=True):
        """Lift a restored level by an even number of inverters. The
        (vertical, wall) split solves 2*v+w=height and v+w even."""
        x,h,z=src
        if height<0:raise ValueError('downward DC lift requested')
        w=(-height)%4
        if height<w:raise ValueError('cannot preserve a level in a one-high lift')
        for _ in range((height-w)//2):
            self.put((x,h+1,z),TORCH)
            h+=2
            self.solid((x,h,z),material)
        mid=x,h,z
        for _ in range(w):
            z+=1
            self.wall_torch((x,h,z),SOUTH)
            h+=1
            self.solid((x,h,z),material)
        if record:self.path(src,mid,(x,h,z))
        return (x,h,z)

    def route(self,a,b,k='x',net=None):
        support={'x':'support_x','z':'support_z','input':'support_io','clock':'support_clock',
                 'register':'support_register'}.get(k,'support_io')
        if a!=b:straight(self,a,b,k,support)
        self.path(a,b,net=net)
