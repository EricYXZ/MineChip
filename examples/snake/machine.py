"""Compile portable signed Boolean operations for the interactive desktop board.

There is no movement algorithm here. The 8 pins and the physical ROM port
are the only inputs of the compiled RTL. All probes refer to original nets.
"""
from __future__ import annotations

from argparse import ArgumentParser
from pathlib import Path
import hashlib
import json

from examples.snake import build, cpu
from rededa import open_program

HERE = Path(__file__).resolve().parent
MACHINE = HERE/"evidence"/"snake-machine.json"
FORMAT = "minechip/snake-rtl-1"


def generate():
    g=open_program.original(build.sources(),build.TOP,cpu.DEFINES)
    open_program.check_interface(g,cpu.ADDRESS_Q)
    if list(g.inputs)!=build.PINS or list(g.state_bits)!=list(g.next_bits):
        raise ValueError("board IO or Q/D order changed")
    n=g.net_names
    def vec(name,count):
        return [n[f"{name}[{i}]"] for i in range(count)]
    taps={k:[n[k]] for k in ("started","dead","won","alive","growing","fetch","write","transfer","sample","advance","boot","die","plant")}
    for k,width in (("head",8),("tail",8),("food",8),("span",5),("trail",2),("pc_word",6),
                    ("db_data",8),("data_in",8),("db_addr",9),("led",256)):
        taps[k]=vec(k,width)
    if taps["pc_word"]!=[g.state_bits[k] for k in cpu.ADDRESS_Q]:
        raise ValueError("instruction bus must use the retained PC outputs")
    gates=[]
    for dest,(op,args) in g.nodes.items():
        if op in ("TRUE","IN"):
            continue
        if op not in ("OR","XOR") or len(args)<2 or (op=="XOR" and len(args)!=2) or not all(0<abs(x)<dest for x in args):
            raise ValueError("expected a topologically ordered signed OR/XOR DAG")
        gates.append([dest if op=="OR" else -dest,*args])
    image=cpu.image()
    return dict(format=FORMAT,top=cpu.TOP,width=16,height=16,goal=32,inputs=list(g.inputs.values()),
                controls=list(build.CONTROLS),slots=max(g.nodes)+1,q=list(g.state_bits.values()),
                d=list(g.next_bits.values()),taps=taps, gates=gates,
                sources={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in build.sources()},
                program_sha256=hashlib.sha256(image.hex().encode()).hexdigest(),
                words=[f"{v:08x}" for v in image.words])


def encoded():
    return (json.dumps(generate(),ensure_ascii=True,separators=(",",":"))+"\n").encode("ascii")


class Board:
    """Execute the portable board netlist, simultaneously capturing all flip-flops."""

    def __init__(self, payload=None, words=None):
        m=self.m=payload or json.loads(MACHINE.read_bytes())
        self.words=[int(x,16) for x in m["words"]] if words is None else list(words)
        self.v=v=[0]*m["slots"]
        v[1]=1
        self.edges=0
        self.bus=[]
        self.fetches=[]
        # Generate straight-line Python only from strictly checked integer
        # indices of our local synthesis result, never from Verilog text.
        def expr(i):
            if type(i) is not int or not 0<abs(i)<len(v):
                raise ValueError("invalid logic handle")
            return f"v[{i}]" if i>0 else f"(v[{-i}]^1)"
        statements=[]
        for target,*args in m["gates"]:
            if type(target) is not int or max(map(abs,args))>=abs(target) or abs(target)>=len(v):
                raise ValueError("invalid signed expression")
            expression=("|" if target>0 else "^").join(map(expr,args))
            statements.append(f" v[{abs(target)}]={expression}")
        for dest,src in zip(m["q"],m["d"],strict=True):
            if dest<=0:
                raise ValueError("nonpositive state")
            expr(dest)
            expr(src)
        scope={}
        exec("def evaluate(v):\n"+"\n".join(statements), {"__builtins__":{}}, scope)
        self.evaluate=scope["evaluate"]

    def read(self,key):
        v=self.v
        return sum((v[abs(p)]^(p<0))<<i for i,p in enumerate(self.m["taps"][key]))

    def edge(self,controls):
        m=self.m
        v=self.v
        pc=self.read("pc_word")
        word=self.words[pc]
        data=controls|(word<<8)
        for i,k in enumerate(m["inputs"]):
            v[k]=data>>i&1
        self.evaluate(v)
        self.edges+=1
        if self.read("fetch"):
            self.fetches.append((self.edges,pc*4,word))
        if self.read("transfer"):
            wr=self.read("write")
            self.bus.append((self.edges,wr,self.read("db_addr"),self.read("db_data" if wr else "data_in")))
        after=[v[abs(i)]^(i<0) for i in m["d"]]
        for pin,value in zip(m["q"],after,strict=True):
            v[pin]=value
        return self.read("led")

    def bits(self):
        return "".join(str(self.v[i]) for i in self.m["q"])


def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument("--check",action="store_true")
    p.add_argument("--out",type=Path,default=MACHINE)
    args=p.parse_args()
    contents=encoded()
    if args.check:
        if args.out.read_bytes()!=contents:
            raise ValueError("desktop netlist differs from the new RTL elaboration")
    else:
        args.out.parent.mkdir(parents=True,exist_ok=True)
        args.out.write_bytes(contents)
    b=Board(json.loads(contents))
    previous=0
    for cycle in range(96):
        now=b.edge(0)
        if now!=previous or b.read("dead"):
            print(b.edges,hex(now),{k:b.read(k) for k in ("head","tail","food","span","growing","dead")})
        previous=now
        if b.read("dead"):
            break
    print(b.bus)
    print(len(contents),hashlib.sha256(contents).hexdigest())


if __name__=="__main__":
    main()
