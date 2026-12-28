"""Boolean word operations used by the RTL lowering pass.

All bit vectors are little-endian tuples of signed DAG literals. Literal 1
represents one; unary negation complements a wire without allocating a gate.
"""

from itertools import zip_longest

ZERO = -1
ONE = 1


def const(value, width):
    return tuple(ONE if value & (1 << i) else ZERO for i in range(width))


def as_int(bits, signed=False):
    if any(abs(b) != ONE for b in bits):
        return None
    n = sum((b == ONE) << i for i, b in enumerate(bits))
    return n - (1 << len(bits)) if signed and bits and bits[-1] == ONE else n


def resize(bits, width, signed=False):
    return bits[:width] + ((bits[-1] if signed and bits else ZERO),) * max(
        0, width - len(bits)
    )


class Logic:
    """Bit-blast arithmetic, sharing the caller's hash-consed gates."""

    ADDERS = ("ripple", "prefix", "brent-kung", "kogge-stone", "auto")

    def __init__(self, graph, adder):
        if adder not in self.ADDERS:
            raise ValueError(f"adder must be one of {self.ADDERS}")
        self.gate = graph.make
        self.adder = adder

    def mux(self, s, t, f):
        if s == ONE or t == f:
            return t
        if s == ZERO:
            return f
        if t == -f:
            return self.gate("XOR", s, f)
        if t == ONE or f == -s:
            return self.gate("OR", s, f) if t == ONE else self.gate("OR", -s, t)
        if f == ONE or t == s:
            return self.gate("OR", -s, t) if f == ONE else self.gate("OR", s, f)
        return self.gate("OR", self.gate("AND", s, t), self.gate("AND", -s, f))

    def choose(self, s, t, f):
        return tuple(self.mux(s, x, y) for x, y in zip(t, f, strict=True))

    def fold(self, op, xs):
        if op != "XOR":
            return self.gate(op, *xs)
        # A balanced parity tree avoids a linear chain of XORs.
        work = list(xs)
        while len(work) > 1:
            work = [
                self.gate("XOR", a, b)
                for a, b in zip_longest(work[::2], work[1::2], fillvalue=ZERO)
            ]
        return work[0] if work else ZERO

    def equal(self, a, b):
        return -self.gate(
            "OR", *(self.gate("XOR", x, y) for x, y in zip(a, b, strict=True))
        )

    def less(self, a, b, signed=False):
        # Each subtree carries (lt, eq); an unequal high half wins.
        if signed:
            a, b = a[:-1] + (-a[-1],), b[:-1] + (-b[-1],)
        pairs = [
            (self.gate("AND", -x, y), -self.gate("XOR", x, y))
            for x, y in zip(a, b, strict=True)
        ]
        while len(pairs) > 1:
            next_pairs = []
            for (l, e), (h, k) in zip(pairs[::2], pairs[1::2]):
                next_pairs.append(
                    (self.gate("OR", h, self.gate("AND", k, l)), self.gate("AND", k, e))
                )
            if len(pairs) % 2:
                next_pairs.append(pairs[-1])
            pairs = next_pairs
        return pairs[0][0]

    def _join(self, hi, lo):
        gh, ph = hi
        gl, pl = lo
        return self.gate("OR", gh, self.gate("AND", ph, gl)), self.gate("AND", ph, pl)

    def add(self, a, b, sub=False, cin=ZERO):
        if len(a) != len(b):
            raise ValueError("internal error: unbalanced adder widths")
        if not a:
            return ()
        if sub:
            b, cin = tuple(-x for x in b), ONE
        if cin == ZERO:
            if all(x == ZERO for x in b):
                return a
            if all(x == ZERO for x in a):
                return b
        p = [self.gate("XOR", x, y) for x, y in zip(a, b)]
        # Carry-out above the requested width is deliberately dropped.
        n = len(a) - 1
        g = [self.gate("AND", x, y) for x, y in zip(a[:n], b[:n])]
        policy = self.adder
        if policy == "auto":
            policy = "prefix" if len(a) >= 8 else "ripple"
        carry = [cin]
        if policy == "ripple":
            for i in range(n):
                carry.append(self.gate("OR", g[i], self.gate("AND", p[i], carry[-1])))
        elif n:
            g[0] = self.gate("OR", g[0], self.gate("AND", p[0], cin))
            groups = list(zip(g, p))
            step = 1
            if policy == "kogge-stone":
                while step < n:
                    for i in range(n - 1, step - 1, -1):
                        groups[i] = self._join(groups[i], groups[i - step])
                    step *= 2
            else:
                # Brent--Kung reduction then distribution. The bounds also
                # handle widths that are not a power of two without padding.
                while step < n:
                    for i in range(2 * step - 1, n, 2 * step):
                        groups[i] = self._join(groups[i], groups[i - step])
                    step *= 2
                step //= 2
                while step:
                    for i in range(3 * step - 1, n, 2 * step):
                        groups[i] = self._join(groups[i], groups[i - step])
                    step //= 2
            carry.extend(x for x, _ in groups)
        return tuple(self.gate("XOR", x, y) for x, y in zip(p, carry, strict=True))

    def compress(self, columns):
        """Wallace-style 3:2 counters, followed by one carry-propagate adder."""
        n = len(columns)
        while any(len(col) > 2 for col in columns):
            reduced = [[] for _ in columns]
            for i, col in enumerate(columns):
                for k in range(0, len(col) - 2, 3):
                    x, y, z = col[k : k + 3]
                    p = self.gate("XOR", x, y)
                    reduced[i].append(self.gate("XOR", p, z))
                    if i + 1 < n:
                        reduced[i + 1].append(
                            self.gate(
                                "OR", self.gate("AND", x, y), self.gate("AND", p, z)
                            )
                        )
                reduced[i].extend(col[len(col) // 3 * 3 :])
            columns = reduced
        a = tuple(col[0] if col else ZERO for col in columns)
        b = tuple(col[1] if len(col) > 1 else ZERO for col in columns)
        return self.add(a, b)

    def sum_words(self, words):
        if len(words) == 2:
            return self.add(*words)
        # Recognize a + b + cin even if cin was widened implicitly by Slang.
        if len(words) == 3:
            for i, v in enumerate(words):
                if all(x == ZERO for x in v[1:]):
                    a, b = words[:i] + words[i + 1 :]
                    return self.add(a, b, cin=v[0])
        return self.compress(
            [[x for x in col if x != ZERO] for col in zip(*words, strict=True)]
        )

    def multiply(self, a, b):
        n = len(a)
        cols = [[] for _ in a]
        for i, x in enumerate(a):
            if x == ZERO:
                continue
            for j, y in enumerate(b[: n - i]):
                if y != ZERO:
                    cols[i + j].append(self.gate("AND", x, y))
        return self.compress(cols)

    def shift(self, a, amount, left=False, arithmetic=False):
        # Saturate at the word width; a wide amount never allocates 2**k bits.
        n = len(a)
        fill = a[-1] if arithmetic and not left else ZERO
        for k, enable in enumerate(amount):
            if enable == ZERO:
                continue
            dist = min(n, 1 << k)
            vacated = (fill,) * dist
            shifted = (vacated + a[: n - dist]) if left else (a[dist:] + vacated)
            a = self.choose(enable, shifted, a)
        return a

    def select(self, words, index):
        """Compile an in-range zero-based array read as a balanced mux tree."""
        depth = (len(words) - 1).bit_length()
        if not words or len(words) != (1 << depth) or len(index) > depth:
            raise ValueError(
                "dynamic select must have a provably in-range binary index"
            )
        words = list(words[: 1 << len(index)])
        for s in index:
            words = [
                self.choose(s, b, a)
                for a, b in zip(words[::2], words[1::2], strict=True)
            ]
        return words[0]
