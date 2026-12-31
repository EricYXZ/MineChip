"""Independent full-endpoint RedProof for the mixed-strength ALU."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from rededa import logic, redproof, rtl
from rededa.synth import cluster_logic
from rededa.verify.hex import _logic
from tools.weave3_micro.meter import digest, require, save
from .extract import Extracted
from .verify_alu import integer_check

_CLOCK = "stable_phase"
_ZERO = (-1,)*4


def _pins(width):
    return [f"{port}{i}" for port in ("a","b") for i in range(width)] + ["sub","cin","capture"]


def _state(width):
    return [f"saved{i}" for i in range(width+4)]


def _tap_ports(words):
    ports = {}
    for index, key in enumerate(sorted(words, key=repr)):
        for bit, value in enumerate(words[key]):
            ports[f"tap{index}_{bit}"] = value
    return ports


def _ports(words, raw, locks, lights):
    ports = _tap_ports(words)
    for role, signals in (("data",raw), ("hold",locks), ("lamp",lights)):
        ports.update({f"{role}{i}":bit for i,bit in enumerate(signals)})
    return ports


def _entry(g, role, names):
    leaves = {}
    for name in names:
        n = len(g.nodes)+1
        g.nodes[n] = (role, ())
        leaves[name] = n
    return leaves


def _blast(g, arithmetic, op, words, arg, last=None):
    if op == "lock":
        control = arithmetic.fold("OR",words[1])
        value = arithmetic.fold("OR",words[0])
        return (arithmetic.mux(control,last,value),)*4
    if op in ("max","lamp","compare","subtract") and len(words)==1:
        return words[0]
    if op == "subtract" and len(words)==2 and len(set(words[1]))==1:
        return tuple(g.make("AND",v,-words[1][0]) for v in words[0])
    if op == "max" and all(len(set(row))==1 for row in words):
        return (g.make("OR",*(row[0] for row in words)),)*4
    return _logic(op,words,arg,arithmetic)


def bitblast(e):
    """Lower the contact graph, using no operand or carry roles in equations."""
    g = rtl.Graph()
    arithmetic = logic.Logic(g,"ripple")
    inputs = _entry(g,"IN",_pins(e.width))
    saved = _entry(g,"STATE",_state(e.width))
    old = dict(zip(e.locks, saved.values(), strict=True))
    values = {p:(bit,)*4 for p, bit in zip(e.inputs,inputs.values(),strict=True)}
    for p in e.order:
        if p in values:
            continue
        op, src, arg, _ = e.eq[p]
        values[p] = _blast(g, arithmetic, op, [values[q] for q in src], arg, old.get(p))
    raw = [arithmetic.fold("OR",values[eq[1][0]]) for eq in e.locks.values()]
    locks = [arithmetic.fold("OR",values[eq[1][1]]) for eq in e.locks.values()]
    lights = [values[p][0] for p in e.outputs]
    words = {k:values[p] for k,p in e.probes.items()}
    return dict(inputs=inputs, outputs=_ports(words,raw,locks,lights), nodes=g.nodes,
                clock=_CLOCK, state=saved, next=dict(zip(saved, (values[p][0] for p in e.locks),
                                                        strict=True)), initial_state=dict.fromkeys(saved,0))


def _positive(g, a, b):
    diff = g.add([*a,-1],[*b,-1],sub=True)
    return tuple(g.make("AND",-diff[-1],val) for val in diff[:4])


def _reference_words(g, a, b, sub, cin, *, precombined=False):
    """Specify one two's-complement word. Intermediate taps are separate goals."""
    op = logic.Logic(g,"ripple")
    width = len(a)
    flip = tuple(g.make("XOR",bit,sub) for bit in b)
    h = g.make("XOR",cin,sub)
    result = []
    taps = {}
    for port, bits in (("a",a), ("b",b)):
        for k, bit in enumerate(bits):
            taps["weight",port,k] = tuple(-bit if r==k%4 else -1 for r in range(4))
    for j in range(width//4):
        part = slice(4*j,4*j+4)
        x,y = a[part],b[part]
        threshold = tuple(-bit for bit in flip[part])
        extended = op.add((*x,-1),(*flip[part],-1),cin=h)
        z, carry = extended[:4],extended[4]
        result.extend(z)
        p = _positive(g,x,threshold)
        q = _positive(g,threshold,x)
        prop = g.make("AND",h,-g.make("OR",*q))
        unit = (h,-1,-1,-1)
        terms = {
            "a": x, "b": y, "cin": (h,)*4, "raw": op.choose(sub,y,_ZERO),
            "complement": op.choose(sub,_ZERO,tuple(-v for v in y)), "threshold": threshold,
            "p":p, "q":q, "unit-1":(-h,-1,-1,-1), "unit1":unit,
            "propagate":(prop,)*4, "local_prop":(prop,)*4, "cout":(carry,)*4,
            "local_carry":(carry,)*4, "low":op.choose(carry,z,_ZERO),
            "high":op.choose(carry,_ZERO,z), "sum":z, "residue":_positive(g,q,unit),
            "adc8":z[:3]+(-1,), "adc4":z[:2]+(-1,-1), "adc2":z[:1]+(-1,-1,-1),
            "nonzero":(g.make("OR",*result),)*4,
        }
        taps.update({(j,k):val for k,val in terms.items()})
        h = carry
    co = g.make("XOR",h,sub)
    zero = -g.make("OR",*result)
    negative = result[-1]
    sign_changed = g.make("XOR",negative,a[-1])
    overflow = g.make("AND",sign_changed,-g.make("XOR",a[-1],flip[-1]))
    taps.update(borrow_or_carry=(co,)*4, overflow=(overflow,)*4)
    if precombined:
        parity = g.make("XOR",a[-1],b[-1])
        taps.update(a_xor_b=(parity,)*4, sign_mask=(g.make("XOR",parity,co),)*4)
    else:
        taps.update(r_xor_a=(sign_changed,)*4, b_xor_c=(g.make("XOR",b[-1],co),)*4)
    return taps, [*result,co,zero,negative,overflow]


def reference(width, *, precombined=False):
    g = rtl.Graph()
    g.inputs = {key:g.make("IN",key) for key in _pins(width)}
    g.clock = _CLOCK
    g.state_bits = {key:g.make("IN",key) for key in _state(width)}
    g.initial_state = dict.fromkeys(g.state_bits,0)
    data = tuple(g.inputs.values())
    words, raw = _reference_words(g, data[:width], data[width:2*width], data[-3], data[-2],
                                  precombined=precombined)
    locks = [-data[-1]]*len(raw)
    lights = logic.Logic(g,"ripple").choose(data[-1],raw,tuple(g.state_bits.values()))
    g.next_bits = dict(zip(g.state_bits,lights,strict=True))
    g.outputs = _ports(words,raw,locks,lights)
    return cluster_logic._reference(g)


def prove(e, folder, *, replay=False, timeout_ms=120_000):
    folder = Path(folder)
    gold = reference(e.width,precombined="a_xor_b" in e.probes)
    physical = bitblast(e)
    if not replay:
        report = redproof.prove(gold, physical, folder, timeout_ms=timeout_ms, lemmas=True)
        require(report["status"] == "PROVED", str((report["status"],report.get("reason"))))
    report = redproof.replay(gold,physical,folder,timeout_ms=timeout_ms)
    expected = 4*len(e.probes)+4*len(e.outputs)
    require(report["status"] == "PROVED" and report["checked_bits"] == expected,
            "incomplete mixed-signal proof")
    return report


def image(board, drive, held):
    return Extracted(board).image(drive,held)


def imager(board):
    """Extract once for repeated Java readback checks."""
    return Extracted(board).image


def probes(board):
    """Balance the number of internal reads against the binary control."""
    e = Extracted(board)
    keys = [(j,k) for j in range(e.width//4)
            for k in ("a","b","raw","complement","low","high","sum","local_carry")]
    keys.extend((e.width//4-1,k) for k in
                ("threshold","p","q","residue","propagate","adc8","adc4","adc2"))
    points = [e.probes[key] for key in keys]
    require(len(points) == len(set(points)) == 2*len(e.outputs)
            and all(e.eq[p][0] in ("subtract","compare","repeater") for p in points),
            "unreadable or repeated meter probe")

    def expected(drive, held):
        w = e.width
        require(len(drive)==2*w+3 and len(held)==w+4 and not set(drive+held)-{"0","1"},
                "invalid meter drive")
        a,b = int(drive[:w][::-1],2),int(drive[w:2*w][::-1],2)
        sub,c,aperture = map(int,drive[-3:])
        answer = a-b-c if sub else a+b+c
        word = answer % (1<<w)
        if aperture:
            sign = 1 << (w-1)
            signed = (a ^ sign)-sign + (1-2*sub)*((b ^ sign)-sign+c)
            flags = (word!=answer,word==0,bool(sign&word),not -sign<=signed<sign)
            bits = f"{word:0{w}b}"[::-1] + "".join(str(int(v)) for v in flags)
            require(held==bits, "captured output violates the arithmetic contract")
        samples=[]
        h=c^sub
        for j in range(w//4):
            x,y,z = (u>>(4*j)&15 for u in (a,b,word))
            threshold = y if sub else 15-y
            cout = int(x + 15-threshold + h >= 16)
            samples.extend((x,y,sub*y,(1-sub)*(15-y),z*cout,z*(1-cout),z,15*cout))
            if j+1 == w//4:
                samples.extend((threshold,max(0,x-threshold),max(0,threshold-x),
                                max(0,threshold-x-h),15*h*int(x>=threshold),z%8,z%4,z%2))
            h=cout
        return "".join(format(level,"x") for level in samples)

    return points,expected


def _payload(board,e):
    from dataclasses import asdict
    require(len(set(board.late))==len(board.late)
            and set(e.locks) <= set(board.late) <= board.blocks.keys(),
            "capture must be installed after the control tree settles")
    return {
        "geometry.json": [[*p,raw] for p,raw in sorted(board.blocks.items())],
        "pins.json": dict(width=e.width, inputs=e.inputs, outputs=e.outputs, late=board.late,
                          probes=sorted(e.probes.items(), key=lambda item:repr(item[0]))),
        "contacts.json": [[p,*eq,e.arr[p]] for p,eq in sorted(e.eq.items())],
        "physical.json": bitblast(e),
        "reference.json": asdict(reference(e.width,precombined="a_xor_b" in e.probes)),
    }


def certify(board, folder, *, replay=False):
    folder=Path(folder)
    if not replay:
        folder.mkdir(parents=True,exist_ok=True)
        require(not any(folder.iterdir()), "certificate target must be empty")
    e = Extracted(board)
    records = _payload(board,e)
    for key,data in records.items():
        if not replay:
            save(folder/key,data)
        require(redproof._read(folder/key)==json.loads(json.dumps(data)),
                f"changed mixed certificate {key}")
    comparison = integer_check(e)
    report = prove(e,folder,replay=replay)
    result = dict(format="minechip/hybrid4-mixed-1",width=e.width,blocks=len(board.blocks),
                  status=report["status"],lvs="PASS",checked_bits=report["checked_bits"],
                  internal_bits=4*len(e.probes),unique_tap_sites=len(set(e.probes.values())),
                  data_bits=len(e.outputs),control_bits=len(e.locks),lamp_bits=len(e.outputs),
                  next_bits=len(e.locks),capture_rt=e.capture_rt,delay_rt=e.delay,
                  contacts_sha256=e.digest,integer=comparison,
                  **{k:report[k] for k in ("physical_graph_sha256","miter_sha256",
                                            "reference_sha256","evidence_sha256")})
    result["hashes"] = {k:digest(folder/k) for k in (*records,"redproof.json","redproof.trace")}
    if not replay:
        save(folder/"summary.json",result)
    require(redproof._read(folder/"summary.json")==result, "changed mixed certificate summary")
    return result


def load_board(folder):
    """Reconstruct the physical inputs from the receipt without invoking a placer."""
    folder = Path(folder)
    p = redproof._read(folder/"pins.json")
    rows = redproof._read(folder/"geometry.json")
    blocks = {tuple(xyz):raw for *xyz,raw in rows}
    require(len(rows)==len(blocks), "repeated board coordinate")
    return SimpleNamespace(blocks=blocks,width=p["width"],inputs=list(map(tuple,p["inputs"])),
                           outputs=list(map(tuple,p["outputs"])),late=list(map(tuple,p["late"])),
                           probes={(tuple(k) if type(k) is list else k):tuple(q)
                                   for k,q in p["probes"]})
