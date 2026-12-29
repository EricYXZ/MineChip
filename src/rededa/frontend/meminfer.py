"""Behavioral binding for single-port RAMs, independent of HDL identifiers.

A bit-parallel simulation assigns a binary tag to every Q. Reading every
address on those tags recovers a proposed row/bit permutation. A second
one-hot write experiment disambiguates buses of equal width. These probes
only nominate a candidate. The all-state RTL/physical miter is still required.
"""
from __future__ import annotations
from functools import reduce
from itertools import permutations
from operator import or_,xor
from .. import memrtl


def evaluate(g,mask,inputs,states):
    v={1:mask}
    v.update((g.inputs[k],n) for k,n in inputs.items())
    v.update((g.state_bits[k],n) for k,n in states.items())
    def read(lit):
        return v[lit] if lit>0 else mask^v[-lit]
    for i,(op,args) in g.nodes.items():
        if i in v:continue
        if op not in ('OR','XOR'):raise ValueError('unexpected RAM probe gate '+op)
        v[i]=reduce(or_ if op=='OR' else xor,map(read,args))
    return {k:read(i) for k,i in g.outputs.items()}, {k:read(i) for k,i in g.next_bits.items()}


def interface(depth,width):
    def bus(name,bits):
        return [f'{name}[{i}]' for i in range(bits)] if bits>1 else [name]
    return (['we',*bus('addr',(depth-1).bit_length()),*bus('din',width),'clk'],
            bus('dout',width),memrtl.state_names(depth,width))


def address_patterns(n,lanes):
    # Pack all addresses, L scenarios per address, in a single integer.
    full=(1<<(n*lanes))-1
    return [sum(((1<<(lanes<<k))-1)<<(i*lanes)
            for i in range(1<<k,n,2<<k))&full for k in range((n-1).bit_length())]


def bind(g):
    if not g.clock or not g.state_bits or not g.outputs:return None
    width=len(g.outputs)
    depth,extra=divmod(len(g.state_bits),width)
    if (depth<2 or extra or depth>1024 or width>256 or
        len(g.state_bits)>16384):return None
    inputs=[names for kind,names in g.ports.values() if kind=='In' and names!=[g.clock]]
    outputs=[names for kind,names in g.ports.values() if kind=='Out']
    if len(inputs)!=3 or len(outputs)!=1:return None
    out=outputs[0]
    if set(out)!=set(g.outputs) or set(g.inputs)!={k for group in inputs for k in group}:return None
    states=list(g.state_bits)
    aw=(depth-1).bit_length()
    tags=len(states).bit_length()
    mask=(1<<(tags*depth))-1
    repeat=mask//((1<<tags)-1)
    q={name:i*repeat for i,name in enumerate(states,1)}
    rd=address_patterns(depth,tags)
    for we,addr,din in permutations(inputs):
        if (len(we),len(addr),len(din))!=(1,aw,width):continue
        data=dict.fromkeys(g.inputs,0)
        data.update(zip(addr,rd,strict=True))
        y,d=evaluate(g,mask,data,q)
        if d!=q:continue
        numbers=[(y[pin]>>(row*tags))&((1<<tags)-1) for row in range(depth) for pin in out]
        if sorted(numbers)!=list(range(1,len(states)+1)):continue
        ordered=[states[i-1] for i in numbers]
        full=(1<<len(states))-1
        seq=full//((1<<width)-1)
        pins={we[0]:full,**dict(zip(addr,address_patterns(depth,width),strict=True)),
              **{n:seq<<i for i,n in enumerate(din)}}
        y,d=evaluate(g,full,pins,dict.fromkeys(states,0))
        if any(y.values()) or any(d[n]!=(1<<i) for i,n in enumerate(ordered)):continue
        return dict(depth=depth,width=width,inputs=[*we,*addr,*din,g.clock],outputs=out,state=ordered)
    return None


def relabel(chip,info,binding):
    """Retain RTL names all the way to the actual signs and sampled Q probes."""
    old=interface(info['depth'],info['width'])
    names=(binding['inputs'],binding['outputs'],binding['state'])
    if all(a==b for a,b in zip(old,names,strict=True)):return
    flat=[v for group in names for v in group]
    if len(set(flat))!=len(flat):raise ValueError('RAM binding is not a bijection')
    table={k:v for a,b in zip(old,names,strict=True) for k,v in zip(a,b,strict=True)}
    def rename(d):return {table[k]:v for k,v in d.items()}
    chip.inputs=rename(chip.inputs);chip.outputs=rename(chip.outputs)
    chip.registers=rename(chip.registers)
    chip.clock=binding['inputs'][-1]
    c=chip.plan.c
    c.clock=chip.clock;c.inputs=binding['inputs'][:-1];c.outputs=binding['outputs']
    c.state=dict.fromkeys(binding['state'])
    for p in chip.pads:p['name']=table[p['name']]
    for loc,label in chip.tags.items():
        head,sep,tail=label.partition('.')
        if sep and tail in table and head in ('BIT','IN','OUT'):
            chip.tags[loc]=head+'.'+table[tail]
    for via in chip.vias:
        for key in ('src','dst'):
            val=via.get(key)
            if val in table:via[key]=table[val]
    info.update(input_order=names[0],output_order=names[1],state_order=names[2],binding=table)
    chip.sram['binding']=table
