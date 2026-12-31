"""Exact 4-bit level lowering and packed replay on the production device DAG.

Every emitted Boolean primitive carries the coordinate of the device that
implements it. No auxiliary point is added to the voxel image. The ordinary
one-bit readback of a device is the disjunction of its four strength bits.
"""

from __future__ import annotations


class _Words:
    def choose(self, condition, yes, no):
        return tuple(
            self.either(self.both(condition, a), self.both(self.inv(condition), b))
            for a, b in zip(yes, no, strict=True)
        )

    def difference(self, a, b):
        borrow = self.zero
        bits = []
        for x, y in zip(a, b, strict=True):
            parity = self.xor(x, y)
            bits.append(self.xor(parity, borrow))
            borrow = self.either(self.both(self.inv(x), y), self.both(self.inv(parity), borrow))
        return tuple(bits), borrow

    def greatest(self, words):
        it = iter(words)
        value = next(it, (self.zero,) * 4)
        for other in it:
            if not all(type(a) is type(b) and a == b for a, b in zip(value, other, strict=True)):
                _, lower = self.difference(value, other)
                value = self.choose(lower, other, value)
        return value

    def evaluate(self, p, terms):
        self.pos = p
        kind, _, arg, _ = self.model.eq[p]
        rear, side = self.model.arcs[p]

        def read(q):
            if q in self.words:
                return self.words[q]
            return (terms[q],) * 4

        if kind == "constant":
            word = tuple(self.one if (arg >> i) & 1 else self.zero for i in range(4))
        else:
            a = self.greatest(map(read, rear))
            if kind in ("torch", "repeater"):
                v = self.either(*a)
                word = (self.inv(v) if kind == "torch" else v,) * 4
            elif not side:
                word = a
            else:
                b = self.greatest(map(read, side))
                diff, negative = self.difference(a, b)
                word = self.choose(negative, (self.zero,) * 4, diff if kind == "subtract" else a)
        self.words[p] = word
        return self.either(*word)


class Packed(_Words):
    """Scalar levels use a one-bit mask. Longer traces run one bit per vector."""

    def __init__(self, model, mask):
        self.model = model
        self.words = {}
        self.zero = 0
        self.one = mask

    def inv(self, v):
        return self.one ^ v

    @staticmethod
    def either(*args):
        value = 0
        for x in args:
            value |= x
        return value

    @staticmethod
    def both(a, b):
        return a & b

    @staticmethod
    def xor(a, b):
        return a ^ b


class Lower(_Words):
    """Use only the standard IN/STATE/BUF/NOT/OR/TRUE/FALSE proof vocabulary."""

    def __init__(self, model, alloc):
        self.model = model
        self.alloc = alloc
        self.words = {}
        self.zero = False
        self.one = True

    def inv(self, v):
        return not v if type(v) is bool else self.alloc(self.pos, "NOT", v)

    def either(self, *args):
        if any(x is True for x in args):
            return True
        live = tuple(dict.fromkeys(x for x in args if x is not False))
        if not live:
            return False
        return live[0] if len(live) == 1 else self.alloc(self.pos, "OR", *live)

    def both(self, a, b):
        if a is False or b is False:
            return False
        if a is True:
            return b
        if b is True or a == b:
            return a
        return self.inv(self.either(self.inv(a), self.inv(b)))

    def xor(self, a, b):
        if a is False:
            return b
        if b is False:
            return a
        if a is True:
            return self.inv(b)
        if b is True:
            return self.inv(a)
        if a == b:
            return False
        return self.either(self.both(a, self.inv(b)), self.both(self.inv(a), b))

    def node(self, p, ids):
        value = self.evaluate(p, ids)
        if type(value) is bool:
            return self.alloc(p, "TRUE" if value else "FALSE")
        return self.alloc(p, "BUF", value)
