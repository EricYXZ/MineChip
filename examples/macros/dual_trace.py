"""Generate concurrent, colliding and invalid address tests for dual_port_ram."""
from __future__ import annotations
import csv
from pathlib import Path


def bits(n,width):
    return f"{n:0{width}b}"[::-1]


def generate(out:Path,depth:int=5,width:int=3):
    if depth<2 or width<1:raise ValueError('expect at least two rows and one bit')
    out.mkdir(exist_ok=True,parents=True)
    aw=(depth-1).bit_length()
    domain=range(1<<aw)
    seq=[]
    cells=[0]*depth
    mask=(1<<width)-1
    def step(enable,write,read,value):
        seq.append((str(enable)+bits(write,aw)+bits(read,aw)+bits(value,width),
                    bits(value if read==write and enable and read<depth else cells[read] if read<depth else 0,width)))
        if enable and write<depth: cells[write]=value
    for w in domain:
        step(1,w,w,mask)
    for w in domain:
        step(1,w,w,0)
    for w in domain:
        for r in domain:
            step(1,w,r,(w*5+r*3+1)&mask)
            step(0,w,r,(~cells[w]&mask) if w<depth else mask)
    for w in range(depth):
        step(1,w,(w+1)%depth,(w+1)&mask)
    step(0,0,0,0)
    with (out/'dual_port_ram.csv').open('w',encoding='ascii',newline='') as f:
        table=csv.writer(f)
        table.writerow(('inputs','expected'))
        table.writerows(seq)
    with (out/'dual_port_ram.readback.csv').open('w',encoding='ascii',newline='') as f:
        table=csv.writer(f)
        table.writerow(('drive','expected','expected_q'))
        for r in [*domain,0]:
            drive='0'*(1+aw)+bits(r,aw)+'0'*(width+1)
            table.writerow((drive,bits(cells[r] if r<depth else 0,width),''.join(bits(n,width) for n in cells)))
    return len(seq),cells


if __name__=='__main__':print(generate(Path(__file__).parent/'traces'))
