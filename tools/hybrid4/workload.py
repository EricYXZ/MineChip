"""Seeded ALU transactions. Arithmetic reference uses unbounded Python integers."""

from __future__ import annotations

from itertools import product
from random import Random

from tools.weave3_micro.meter import require

GROUP = 3
WARMUP = 32
SCORED = 1056
SEED = 406912


def bits(x, width):
    return f"{x:0{width}b}"[::-1]


def oracle(width, a, b, sub, cin):
    """Output bits, active-high unsigned carry or borrow, zero, negative, overflow."""
    sign = 1 << (width - 1)
    for word in (a, b):
        require(0 <= word < 2*sign, "operand too wide")
    require(sub in (0,1) and cin in (0,1), "non-bit ALU control")
    x = a - (b+cin) if sub else a + (b+cin)
    signed_a = a - (2*sign if a & sign else 0)
    signed_b = b - (2*sign if b & sign else 0)
    signed = signed_a + (1-2*sub)*(signed_b+cin)
    y = x % (2*sign)
    flags = (y != x, not y, bool(y & sign), not -sign <= signed < sign)
    return bits(y,width) + "".join(str(int(f)) for f in flags)


def schedule(width, seed=SEED):
    """Exactly one occurrence of each local (A,B,op,incoming carry/borrow).

    For each mode, equiprobable inputs and incoming carry produce exactly
    256 occurrences of either outgoing carry. Permute each next group alone.
    """
    rng = Random(seed)
    rows = [(0,0,s,c,c) for s,c in product(range(2), repeat=2) for _ in range(256)]
    for shift in range(0,width,4):
        bags = {}
        for key in product(range(2),repeat=2):
            bins = list(product(range(16),repeat=2))
            rng.shuffle(bins)
            bags[key] = bins
        new = []
        for a,b,s,c,k in rows:
            u,v = bags[s,k].pop()
            z = u-v-k if s else u+v+k
            new.append((a | (u << shift), b | (v << shift), s, c, int(z < 0 or z >= 16)))
        require(not any(bags.values()), "unbalanced incoming carries")
        rows = new
    rows = [row[:4] for row in rows]
    rng.shuffle(rows)
    return rows


def coverage(width, rows):
    visited = [set() for _ in range(width//4)]
    for a,b,s,c in rows:
        for i,bucket in enumerate(visited):
            x,y = a >> (4*i) & 15,b >> (4*i) & 15
            bucket.add((x,y,s,c))
            c = int(x < y+c if s else x+y+c >= 16)
    return [len(bucket) for bucket in visited]


def stress(width):
    mask = (1<<width)-1
    half = mask//2
    a5 = mask//15*10
    words = [(0,0),(mask,0),(half,0),(half+1,0),(half,1),(half+1,1),
             (a5,mask-a5),(mask,mask)]
    return [(a,b,s,c) for a,b in words for s,c in product(range(2),repeat=2)]


def phases(width, entries, initial=None):
    held = initial or '0'*(width+4)
    vectors = []
    for a,b,s,c in entries:
        setup = bits(a,width)+bits(b,width)+f"{s}{c}"
        vectors.append((setup+"0",held))
        held = oracle(width,a,b,s,c)
        vectors.extend(((setup+"1",held),(setup+"0",held)))
    return vectors


def vectors(width):
    require(width in (8,32), "unexpected M1 operand width")
    primary = schedule(width)
    require(coverage(width,primary) == [1024]*(width//4), "incomplete limb coverage")
    lead = schedule(width,SEED+1)[:WARMUP]
    result = phases(width, [*lead,*stress(width),*primary,(0,0,0,0)])
    require(len(result) == GROUP*(SCORED+WARMUP+1), "incorrect measurement size")
    return result


def cold_stages(width):
    """Vary every result bit and flag. Keep the captured word with all levers low."""
    drive = "0"*(2*width+3)
    held = "0"*(width+4)
    m = ((1<<width)-1)//15
    parks = [(10*m,0,0,0),(5*m,0,0,0),(0,0,1,1),(0,0,0,0)]
    result = []
    for n,last in enumerate(parks):
        head = [(drive,held)]*GROUP
        entries = [(m*((5*i+3*n)%16),0,0,0) for i in range(16)]
        entries += [(0,0,1,1),(m*15,0,0,1),((1<<(width-1))-1,0,0,1),
                    (1<<(width-1),1,1,0),last]
        live = phases(width,entries,held)
        held = live[-1][1]
        rows = [*head,*live,*([(drive,held)]*GROUP)]
        require(all(set(values)=={"0","1"} for values in zip(*(v for _,v in rows))),
                "unexercised cold state bit")
        result.append(rows)
    return result
