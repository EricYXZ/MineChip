"""Test programming. The golden machine is reconstructed from the independent
reference, never from the post-layout function being tested. Clock stages
are separated so changing the bus and sampling it are different events.
"""
from __future__ import annotations
import csv,json,random
from pathlib import Path
from collections import deque
from dataclasses import dataclass
from .. import gold,formal


class Bool:
    @staticmethod
    def And(*args):return all(args)
    @staticmethod
    def Or(*args):return any(args)
    @staticmethod
    def Not(v):return not v
    @staticmethod
    def If(sel,a,b):return a if sel else b


def word(i,n):
    return format(i,f'0{n}b')[::-1] if n else ''


@dataclass
class Program:
    vectors:list[tuple[str,str]]
    states:list[str]
    coverage:str
    edges:int=0
    exhaustive:int=0
    restore:bool=False
    label:str='generated'


class Oracle:
    def __init__(self,out,top,c):
        raw=json.loads((out/'formal/gold.json').read_text(encoding='utf8'))
        g=gold.decode(raw['modules'][top],c.state.keys())
        self.ins=[g.inputs[k] for k in c.inputs]
        self.states=[g.state[k] for k in c.state]
        self.initial=''.join(str(g.initial_state.get(k,0)) for k in c.state)
        self.out=[g.outputs[k] for k in c.outputs]
        self.d=[g.next_state[k] for k in c.state]
        self.ops=g.gates
        self.c=c
        self.n=len(c.inputs);self.m=len(c.state)
        self.clock=c.clock

    def step(self,d,q):
        v={'0':False,'1':True,'x':False,'z':False}
        v.update(zip(self.ins,(b=='1' for b in d),strict=True))
        v.update(zip(self.states,(b=='1' for b in q),strict=True))
        for net,op,pins in self.ops:
            v[net]=formal._gold_gate(Bool,op,[v[k] for k in pins])
        def bits(nets):return ''.join('1' if v[k] else '0' for k in nets)
        return bits(self.out),bits(self.d)

    def active_inputs(self):
        from ..synth.stimulus import active_word
        return active_word(self.c)

    def reset_inputs(self):
        # A sampled reset may preserve the contents of a storage array.
        # This never constrains the source/physical equivalence miter.
        if not self.m or self.n > 64 or self.m > 512:
            return []
        from ..synth.stimulus import reset_indices
        return [list(self.c.inputs)[i] for i in reset_indices(self.n, self.initial, self.step)]

    def drive(self,words):
        q=self.initial;clk='0';vectors=[];states=[];edges=0;last=None
        for a in words:
            if len(a)!=self.n+int(bool(self.clock)) or set(a)-set('01'):
                raise ValueError(f'invalid input vector {a!r}, expected {self.n+bool(self.clock)} binary digits')
            data=a[:self.n]
            b,nq=self.step(data,q)
            if self.clock:
                now=a[-1]
                if clk=='0' and now=='1':
                    if last!=data:raise ValueError('rising clock edge needs a separate setup sample')
                    q=nq;edges+=1
                    b,_=self.step(data,q)
                clk=now
            vectors.append((a,b));states.append(q);last=data
        if not vectors:raise ValueError('empty test sequence')
        return Program(vectors,states,'trace',edges)

    def walk(self,limit):
        n=self.n
        actions=[word(i,n) for i in range(1<<n)]
        q=self.initial
        words=['0'*(n+1)]
        table={};queue=deque([self.initial])
        while queue:
            s=queue.popleft()
            if s in table:continue
            table[s]={a:self.step(a,s)[1] for a in actions}
            for v in table[s].values():
                if v not in table:queue.append(v)
        pending={(s,a) for s in table for a in actions}
        count=len(pending)
        def path_to(predicate):
            todo=deque([(q,[])]);visited=set()
            while todo:
                s,path=todo.popleft()
                if s in visited:continue
                if predicate(s):return path
                visited.add(s)
                for a,t in table[s].items():
                    if t not in visited:todo.append((t,[*path,a]))
            return None
        def advance(a):
            nonlocal q
            pending.discard((q,a));q=table[q][a]
            inv=''.join('0' if v=='1' else '1' for v in a)
            words.extend((a+'0',a+'1',inv+'1',inv+'0'))
        # Stable enumeration gives a repeatable trace and comparable activity.
        for s in sorted(table):
            for a in actions:
                if (s,a) not in pending:continue
                path=path_to(lambda v:v==s)
                if path is None:return None
                for b in path:advance(b)
                advance(a)
                if len(words)>5*limit:return None
        for a in path_to(lambda v:v==self.initial) or []:advance(a)
        t=self.drive(words)
        t.coverage='reachable transitions'
        t.exhaustive=count
        t.restore=q==self.initial
        return t

    def generate(self,limit,trace=None,cycles=None):
        if not self.clock:
            if trace:
                rows=list(csv.DictReader(Path(trace).read_text(encoding='utf-8-sig').splitlines()))
                t=self.drive([row['inputs'] for row in rows]);t.label=Path(trace).name;return t
            n=self.n
            count=min(limit,1<<n)
            if count==1<<n:
                inputs=range(count)
            else:
                rng=random.Random(2604)
                inputs=dict.fromkeys([0,(1<<n)-1,*[rng.getrandbits(n) for _ in range(count-2)]])
                while len(inputs)<count:inputs[rng.getrandbits(n)]=None
            t=self.drive([word(i,n) for i in inputs])
            t.coverage='exhaustive' if count==1<<n else 'sampled'
            t.exhaustive=count if count==1<<n else 0
            t.restore=True
            return t
        if trace:
            path=Path(trace)
            if path.is_dir():path=path/'edges.json'
            if path.suffix=='.json':
                m=json.loads((path.parent/'summary.json').read_text())
                records=json.loads(path.read_text())[:cycles]
                def select(keys,bits,order):
                    values=dict(zip(keys,bits,strict=True))
                    return ''.join(values[k] for k in order)
                words=[];golden=[];states=[]
                for row in records:
                    data=select(m['input_order'],row['input_bits'],self.c.inputs)
                    for clk,key,sk in [('0','before_bits','q_before'),('1','expected_bits','q_after'),('0','expected_bits','q_after')]:
                        words.append(data+clk)
                        golden.append(select(m['output_order'],row[key],self.c.outputs))
                        states.append(select(m['q_order'],row[sk],self.c.state))
                t=self.drive(words)
                if [b for a,b in t.vectors]!=golden or states!=t.states:
                    raise ValueError('bus program differs from independent RTL oracle')
                t.label=m.get('program',path.name)
                return t
            rows=list(csv.DictReader(path.read_text(encoding='utf-8-sig').splitlines()))[:cycles]
            if not rows:raise ValueError('empty clock program')
            if 'drive' in rows[0]:
                t=self.drive([r['drive'] for r in rows])
            else:
                words=['0'*(self.n+1)]
                for row in rows:
                    a=row['inputs']
                    words.extend((a+'0',a+'1',a+'0'))
                t=self.drive(words)
                for i,row in enumerate(rows):
                    if row.get('expected') and t.vectors[3*i+2][1]!=row['expected']:
                        raise ValueError(f'RTL disagrees with supplied trace at edge {i+1}')
                t.restore=t.states[-1]==self.initial
            t.label=path.name
            return t
        if cycles is None and 1<<(self.n+self.m)<=min(512,limit):
            t=self.walk(limit)
            if t:return t
        # A sampled game run does not weaken the all-input/all-state miter.
        rng=random.Random(2604)
        reset=[list(self.c.inputs).index(name) for name in self.reset_inputs()]
        actions=['0'*(self.n+1)]
        ncy=cycles or min(64,limit)
        for j in range(ncy):
            data=list(word(rng.getrandbits(self.n),self.n))
            for i in reset:data[i]='1' if j in (0,ncy-1) else '0'
            a=''.join(data)
            actions.extend([a+'0',a+'1',a+'0'])
        t=self.drive(actions)
        t.coverage='sampled transitions'
        t.restore=t.states[-1]==self.initial
        return t
