"""Independent integer differential test for settled mixed-domain ALUs."""
from __future__ import annotations

from hashlib import sha256

import numpy as np

from tools.weave3_micro.meter import require


def _operands(width):
    """Exhaust all 8-bit stimuli, or each 4-bit limb with both input carries."""
    if width <= 8:
        rows = np.arange(1 << (2*width + 2), dtype=np.int64)
        return rows & ((1 << width) - 1), (rows >> width) & ((1 << width) - 1), (
            (rows >> (2*width)) & 1), rows >> (2*width + 1)
    require(width <= 32, "integer reference supports up to 32 bits")
    rows = np.arange(1024, dtype=np.int64)
    a, b, sub, c = rows & 15, (rows >> 4) & 15, (rows >> 8) & 1, rows >> 9
    cases = []
    for shift in range(0, width, 4):
        # Equal low digits propagate a subtraction borrow; complementary
        # low digits propagate an addition carry. Higher digits also vary.
        mask = (1 << shift) - 1
        upper = ((1 << width) - 1) ^ ((16 << shift) - 1)
        cases.append((a << shift | np.where(sub, 0, mask) | ((rows*0x7f4a7c15) & upper),
                      b << shift | ((rows*0x9e3779b9) & upper), sub, c))
    random = np.random.default_rng(9503)
    cases.append(tuple(random.integers(0, upper, 4096, dtype=np.int64)
                       for upper in (1 << width, 1 << width, 2, 2)))
    return tuple(np.concatenate(terms) for terms in zip(*cases, strict=True))


def expected(a, b, sub, c, width, *, precombined=False):
    """Word-level wrap, signed overflow and independent digit invariants."""
    mask = (1 << width) - 1
    total = a + (1-2*sub)*(b+c)
    word = total & mask
    co = ((total < 0) | (total > mask)).astype(np.int64)
    sign = 1 << (width-1)
    signed = ((a ^ sign)-sign) + (1-2*sub)*(((b ^ sign)-sign)+c)
    v = ((signed < -sign) | (signed >= sign)).astype(np.int64)
    n = word >> (width-1)
    probes = {"borrow_or_carry": co*15, "overflow": v*15}
    if precombined:
        parity = (a ^ b) >> (width-1)
        probes.update(a_xor_b=parity*15, sign_mask=(parity ^ co)*15)
    else:
        probes.update(r_xor_a=(n ^ (a >> (width-1)))*15, b_xor_c=((b >> (width-1)) ^ co)*15)
    for port, values in (("a", a), ("b", b)):
        for i in range(width):
            probes["weight", port, i] = (1-((values >> i) & 1)) << (i % 4)
    coverage = []
    for j in range(width//4):
        shift = 4*j
        lo = (1 << shift)-1
        x, y, z = (u >> shift & 15 for u in (a, b, word))
        low = (a & lo) + (1-2*sub)*((b & lo)+c)
        h = (1-sub)*(low > lo) + sub*(low >= 0)
        threshold = np.where(sub, y, 15-y)
        p = np.maximum(x-threshold, 0)
        q = np.maximum(threshold-x, 0)
        carry = (x + np.where(sub,15-y,y) + h) >> 4
        prop = 15*h*(q == 0)
        terms = {
            "a": x, "b": y, "cin": 15*h, "raw": y*sub, "complement": (15-y)*(1-sub),
            "threshold": threshold, "p": p, "q": q, "unit-1": 1-h, "unit1": h,
            "propagate": prop, "local_prop": prop, "cout": 15*carry, "local_carry": 15*carry,
            "low": z*carry, "high": z*(1-carry), "sum": z, "residue": np.maximum(q-h,0),
            "adc8": z%8, "adc4": z%4, "adc2": z%2,
            "nonzero": 15*((word & ((16 << shift)-1)) != 0),
        }
        probes.update({(j,k): val for k,val in terms.items()})
        coverage.append(np.unique(x | y << 4 | sub << 8 | h << 9).size)
    flags = [co, word == 0, n, v]
    pins = [(word >> i) & 1 for i in range(width)] + flags
    return probes, pins, coverage


def integer_check(e):
    a, b, sub, c = _operands(e.width)
    probes, pins, coverage = expected(a,b,sub,c,e.width,precombined="a_xor_b" in e.probes)
    require(probes.keys() == e.probes.keys(), "missing or unrecognized internal endpoint")
    require(set(coverage) == {1024}, "incomplete cross-limb carry coverage")
    values = {}
    inputs = [((u >> i) & 1) for u in (a,b) for i in range(e.width)]
    inputs.extend((sub,c,np.ones_like(sub)))
    for p, row in zip(e.inputs, inputs, strict=True):
        values[p] = (15*row).astype(np.int16)
    for p in e.order:
        if p in values:
            continue
        op, src, arg, _ = e.eq[p]
        xs = [values[t] for t in src]
        if op == "constant":
            result = np.int16(arg)
        elif op in ("max","lamp"):
            result = xs[0]
            for x in xs[1:]:
                result = np.maximum(result, x)
        elif op in ("torch","repeater","lock"):
            if op == "lock":
                require(not np.any(xs[1]), "capture did not open")
            result = 15*np.asarray((xs[0]==0 if op=="torch" else xs[0]>0), dtype=np.int16)
        else:
            require(op in ("compare","subtract") and arg < 0, "unhandled strength transfer")
            side = 0
            for x in xs[1:]:
                side = np.maximum(side,x)
            result = (np.maximum(xs[0]-side,0) if op=="subtract"
                      else np.where(xs[0]>=side,xs[0],0))
        values[p] = result
    fingerprint = sha256()
    def check(key, p, correct):
        wrong = np.flatnonzero(values[p] != correct)
        if len(wrong):
            k = wrong[0]
            level = np.broadcast_to(values[p],a.shape)[k]
            raise ValueError(f"wrong {key} at {p}, a={a[k]}, b={b[k]}, sub={sub[k]}, cin={c[k]}: "
                             f"{level} vs {correct[k]}")
        fingerprint.update(np.asarray(correct,dtype=np.uint8).tobytes())
    for key, levels in probes.items():
        check(key, e.probes[key], levels)
    for i, (p, bit) in enumerate(zip(e.outputs, pins, strict=True)):
        check(i, p, 15*bit)
    return dict(rows=a.size, exhaustive=e.width<=8, combinations_per_limb=coverage,
                digest_sha256=fingerprint.hexdigest(), status="PASS")
