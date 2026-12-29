"""Native resynthesis and PDK-directed candidate filtering for signed RTL DAGs."""

from __future__ import annotations

import copy
from collections import Counter
from functools import lru_cache
from itertools import combinations

from .. import fabric, rtl
from ..frontend.rtl import trim as _trim_graph


def _trim(g):
    """Remove dead logic without eliminating a state port at a mapping boundary."""
    guards = {object(): v for v in g.state_bits.values()}
    g.outputs.update(guards)
    _trim_graph(g)
    for key in guards:
        del g.outputs[key]
    return g


def _lanes(g):
    n = len(g.inputs) + len(g.state_bits)
    if n > 17 or (len(g.nodes) << n) > 64 * 1024 * 1024:
        return None
    allbits = (1 << (1 << n)) - 1
    v = {1: allbits}
    for i, node in enumerate([*g.inputs.values(), *g.state_bits.values()]):
        step = 1 << i
        v[node] = (allbits // ((1 << step) + 1)) << step
        v[-node] = allbits ^ v[node]
    v[-1] = 0
    for node, (op, args) in g.nodes.items():
        if op in ("IN", "TRUE"):
            continue
        if op == "XOR":
            value = v[args[0]] ^ v[args[1]]
        else:
            value = 0
            for pin in args:
                value |= v[pin]
        v[node] = value
        v[-node] = allbits ^ value
    return v


def _mux_xor(out, args):
    if len(args) != 2 or max(args) > 0:
        return None
    (op, left), (op2, right) = (out.nodes[-x] for x in args)
    if op != "OR" or op2 != "OR" or len(left) != 2 or len(right) != 2:
        return None
    for selector in left:
        if -selector not in right:
            continue
        a = -left[1 - left.index(selector)]
        b = -right[1 - right.index(-selector)]

        def terms(v):
            op, pins = out.nodes[abs(v)]
            return set(pins) if op == "XOR" else {abs(v)}

        l, r = terms(a), terms(b)
        joint = l & r
        if len(joint) != 1:
            continue
        common = next(iter(joint))

        def rest(v, terms, common=common):
            x = next(iter(terms - {common}), -1)
            return x if v > 0 else -x

        x, y = rest(a, l), rest(b, r)
        branch = out.make(
            "OR", out.make("AND", -selector, x), out.make("AND", selector, y)
        )
        return out.make("XOR", common, branch)
    return None


def _normalize(g):
    """Hash exact small functions, canonicalize parity phase and factor muxed XORs."""
    if any(op not in ("IN", "TRUE", "XOR", "OR") for op, _ in g.nodes.values()):
        raise ValueError("selection expects a signed OR/XOR RTL graph")
    words = _lanes(g)
    out = rtl.Graph()
    out.clock = g.clock
    out.ports = dict(g.ports)
    rep = {1: 1}
    same = {}
    simple = {}
    leaves = [*g.inputs.values(), *g.state_bits.values()]
    if words and len(leaves) <= 12:
        for x, y in combinations(leaves, 2):
            for op, args, t in [
                ("OR", (sx, sy), words[sx] | words[sy])
                for sx in (x, -x)
                for sy in (y, -y)
            ] + [("XOR", (x, y), words[x] ^ words[y])]:
                simple[t] = (op, args, 1)
                simple[t ^ words[1]] = (op, args, -1)
    for old, (op, pins) in g.nodes.items():
        if op == "IN":
            new = out.make("IN", pins[0])
        elif op == "TRUE":
            new = 1
        elif words and words[old] in same:
            new = same[words[old]]
        elif simple and words[old] in simple:
            primitive, original, s = simple[words[old]]
            new = s * out.make(
                primitive, *(rep[x] if x > 0 else -rep[-x] for x in original)
            )
        else:
            args = [rep[k] if k > 0 else -rep[-k] for k in pins]
            if op == "XOR":
                a, b = args
                new = out.make(op, abs(a), abs(b))
                if (a < 0) != (b < 0):
                    new = -new
            else:
                new = _mux_xor(out, args) or out.make(op, *args)
        if words is not None:
            same[words[old]] = new
            same[words[-old]] = -new
        rep[old] = new
    for table in ["inputs", "state_bits", "next_bits", "outputs"]:
        setattr(
            out,
            table,
            {k: (rep[v] if v > 0 else -rep[-v]) for k, v in getattr(g, table).items()},
        )
    return _trim(out)


def _absorb(terms):
    work = set()
    for cube in terms:
        c = frozenset(cube) - {1}
        if -1 in c or any(-i in c for i in c):
            continue
        work.add(c)
    while True:
        # Adjacent cubes differing in a single variable can share their cofactor.
        merged = set()
        for term in work:
            for v in term:
                if v > 0 and (term - {v}) | {-v} in work:
                    merged.add(term - {v})
        nxt = work | merged
        keep = {c for c in nxt if not any(t < c for t in nxt)}
        if keep == work:
            return sorted(keep, key=lambda c: (len(c), sorted(c)))
        work = keep


def _dnf(g, limit=12, span=10):
    @lru_cache(maxsize=4096)
    def expand(v, depth=0):
        op, args = g.nodes[abs(v)]
        stop = (frozenset([v]),)
        if op != "OR" or depth >= 16:
            return stop
        if v > 0:
            terms = []
            for x in args:
                terms.extend(expand(x, depth + 1))
                if len(terms) > limit:
                    return stop
        else:
            terms = [frozenset()]
            for x in args:
                branch = expand(-x, depth + 1)
                if len(terms) * len(branch) > limit:
                    return stop
                terms = [a | b for a in terms for b in branch]
                if any(len(t) > span for t in terms):
                    return stop
        return tuple(_absorb(terms))

    return expand


def _share(g, cubes, threshold=2):
    """Extract common products once across all output and D cones."""
    rows = [set(t) for group in cubes for t in group]
    # A bounded number of extractions keeps wide decoded buses predictable.
    for _ in range(min(128, 1 + 65536 // max(1, len(rows)))):
        pairs = Counter(pair for row in rows for pair in combinations(sorted(row), 2))
        if not pairs:
            break
        pair, uses = max(
            pairs.items(), key=lambda item: (item[1], min(item[0]), max(item[0]))
        )
        if uses < threshold:
            break
        a, b = pair
        net = g.make("AND", a, b)
        for row in rows:
            if a in row and b in row:
                row.remove(a)
                row.remove(b)
                row.add(net)
    it = iter(rows)
    return [[next(it) for _ in group] for group in cubes]


def _rewrite(norm, phase=1):
    g = copy.deepcopy(norm)
    expand = _dnf(g)
    drivers = [*g.outputs.values(), *g.next_bits.values()]
    groups = _share(g, [expand(phase * v) for v in drivers])
    gates = [
        phase * g.make("OR", *(g.make("AND", *sorted(t)) for t in group))
        for group in groups
    ]
    outputs = len(g.outputs)
    g.outputs = dict(zip(g.outputs, gates[:outputs], strict=True))
    g.next_bits = dict(zip(g.next_bits, gates[outputs:], strict=True))
    return _trim(g)


class _Collectors(fabric.Products):
    """Retain shared NAND guards like x & !(x & y), including both exits."""

    def product(self, *args):
        xs = set(args) - {1}
        if -1 in xs or any(-u in xs for u in xs):
            return -1
        if len(xs) < 2:
            return next(iter(xs), 1)
        key = tuple(sorted(xs))
        if len(key) > self.fanin:
            return self.product(
                *(
                    self.product(*key[i : i + self.fanin])
                    for i in range(0, len(key), self.fanin)
                )
            )
        if key not in self.cache:
            node = self.start + len(self.terms)
            self.cache[key] = node
            self.terms[node] = key
        return self.cache[key]


def _bind(mapper, outputs, next_bits):
    """Materialize exceptionally deep products without changing Python's stack limit."""
    try:
        return mapper.bind(outputs, next_bits)
    except RecursionError:
        # Product IDs increase topologically. Pre-bind every *live phase* as
        # a temporary endpoint so normal bind() only has one level to visit.
        todo = [*outputs.values(), *next_bits.values()]
        live = set()
        while todo:
            v = todo.pop()
            if v not in live:
                live.add(v)
                todo.extend(mapper.terms.get(abs(v), ()))
        ordered = sorted(live, key=lambda v: (abs(v), v))
        c = mapper.bind({v: v for v in ordered}, {})
        resolved = c.outputs
        c.outputs = {k: resolved[v] for k, v in outputs.items()}
        c.next = {k: resolved[v] for k, v in next_bits.items()}
        return _clean(c)


def _native(g, mode, fanin):
    # fabric reserves "$D." for internal sinks in its cut implementation.
    # An escaped user output may legally have the same spelling.
    names = g.outputs
    if mode.startswith("cut") and any("$D." + q in names for q in g.next_bits):
        g = copy.copy(g)
        g.outputs = {f"o{i}": v for i, v in enumerate(names.values())}
    mapper = fabric.Products(g, fanin)
    c = _bind(mapper, *mapper.translate(mode))
    if names is not g.outputs:
        c.outputs = dict(zip(names, c.outputs.values(), strict=True))
    return c


def _coupled(g):
    """Find a reconvergent XOR/majority pair, allowing inverted data inputs."""
    matched = {}
    for i, (op, pins) in g.nodes.items():
        if op != "OR" or len(pins) != 2:
            continue
        for x, y in [pins, pins[::-1]]:
            oa, ap = g.nodes[abs(x)]
            ob, bp = g.nodes[abs(y)]
            if (
                x > 0
                or y > 0
                or oa != "OR"
                or ob != "OR"
                or len(ap) != 2
                or len(bp) != 2
            ):
                continue
            a, b = (-v for v in ap)
            prop = g.cache.get(("XOR", tuple(sorted((abs(a), abs(b))))))
            if prop is None:
                continue
            if (a < 0) != (b < 0):
                prop = -prop
            if -prop not in bp:
                continue
            c = -bp[1 - bp.index(-prop)]
            s = g.cache.get(("XOR", tuple(sorted((abs(prop), abs(c))))))
            matched[i] = ("majority", (a, b, c), 1)
            if s is not None:
                matched[s] = ("parity", (a, b, c), 1 if (prop < 0) == (c < 0) else -1)
            break
    return matched


def _collectors(g, fanin, style):
    """Map sum/carry jointly or keep mixed-polarity predicates factored."""
    predicate = style == "predicate"
    mapper = _Collectors(g, fanin)
    mapped = {p: p for p in [1, *g.inputs.values(), *g.state_bits.values()]}

    def wire(v):
        return mapped[abs(v)] if v > 0 else -mapped[-v]

    def nand(*v):
        return -mapper.product(*v)

    def xor(a, b):
        if not predicate:
            return mapper.product(nand(a, b), nand(-a, -b))
        n = nand(a, b)
        return nand(nand(a, n), nand(b, n))

    full = {} if predicate else _coupled(g)
    pairs = {tuple(sorted(map(abs, v))) for k, v in g.nodes.values() if k == "XOR"}
    for node, (op, pins) in g.nodes.items():
        if node in mapped:
            continue
        if node in full:
            kind, xyz, sign = full[node]
            a, b, c = map(wire, xyz)
            if style == "outer" and all(g.nodes[abs(v)][0] == "IN" for v in xyz):
                # Choose a different association of equal-arrival operands.
                a, c, b = sorted((a, b, c), key=abs)
            if kind == "parity":
                v = xor(xor(a, b), c)
            elif style == "unate":
                # The case a=b=1 already generates carry. Its propagate
                # term can therefore use a positive OR instead of an XOR.
                v = nand(nand(a, b), nand(nand(-a, -b), c))
            else:
                v = nand(nand(a, b), nand(xor(a, b), c))
            mapped[node] = sign * v
        elif op == "XOR":
            mapped[node] = xor(*map(wire, pins))
        else:
            args = [-wire(x) for x in pins]
            # Share x&y between both complementary predicates x&!y and y&!x.
            if len(pins) <= 2 * fanin:
                for i, y in enumerate(pins):
                    if y < 0:
                        continue
                    for x in pins:
                        if x >= 0 or tuple(sorted((-x, y))) not in pairs:
                            continue
                        args[i] = nand(-wire(x), wire(y))
                        break
            if predicate:
                expanded = []
                for term in args:
                    if term in mapper.terms:
                        expanded.extend(mapper.terms[term])
                    else:
                        expanded.append(term)
                args = expanded
            mapped[node] = nand(*args)
    return _bind(
        mapper,
        {k: wire(v) for k, v in g.outputs.items()},
        {k: wire(v) for k, v in g.next_bits.items()},
    )


def _partitions(g):
    if not 2 < len(g.outputs) <= 12:
        return
    words = _lanes(g)
    if words is None:
        return
    mask = words[1]
    for k, target in g.outputs.items():
        rest = [v for name, v in g.outputs.items() if name != k]
        up = 0
        for v in rest:
            up |= words[v]
        if up != mask ^ words[target]:
            continue
        sub = copy.deepcopy(g)
        sub.outputs[k] = -sub.make("OR", *rest)
        yield _trim(sub)


def _clean(c):
    # Remove buffers and dead cones; rebuild real egress for repeated D sinks.
    new = fabric.Circuit(c.inputs.copy(), c.state.copy(), c.clock)
    ref = {k: k for k in c.sources}
    cache = {}
    gates = {}
    for n, cell in c.gates.items():
        args = tuple(sorted({ref[i] for i in cell.args}))
        if len(args) == 1 and not cell.inv:
            ref[n] = args[0]
            continue
        candidate = fabric.Gate(args, cell.inv)
        if candidate not in cache:
            gates[n] = candidate
            cache[candidate] = n
        ref[n] = cache[candidate]
    new.outputs = {k: ref[v] for k, v in c.outputs.items()}
    new.next = {k: ref[v] for k, v in c.next.items()}
    live = set(new.endpoints)
    for n in reversed(gates):
        if n in live:
            live.update(gates[n].args)
    new.gates = {n: gate for n, gate in gates.items() if n in live}
    new.ties = {i: b for i, b in c.ties.items() if i in live}
    used = set(new.outputs.values())
    node = max([*c.sources, *c.gates], default=1)
    for key, v in new.next.items():
        if v in used:
            node += 1
            new.gates[node] = fabric.Gate((v,))
            new.next[key] = node
        used.add(v)
    return new


def _table(leaves):
    full = (1 << (1 << len(leaves))) - 1
    values = {1: full, 0: 0}
    for i, v in enumerate(leaves):
        step = 1 << i
        values[v] = (full // ((1 << step) + 1)) << step
    return full, values


def _window(c, target, levels, users, budget=9):
    """Expose a bounded reconvergent cone and a subset of fanout guards.

    Treating cut signals as free inputs and any omitted guard as true
    conservatively *enlarges* the set of assignments checked at a rewrite.
    """
    roots = set(c.gates[target].args)
    if len(users[target]) <= 16:
        for use in sorted(users[target]):
            for other in c.gates[use].args:
                if len(roots) < budget and levels[other] < levels[target]:
                    roots.add(other)
    inner = set()
    for _ in range(16):
        choices = []
        for v in roots:
            if v not in c.gates:
                continue
            pins = set(c.gates[v].args) - inner
            amount = len(pins - roots)
            if len(roots) + amount - 1 <= budget:
                choices.append((amount, -levels[v], v))
        if not choices:
            break
        v = min(choices)[2]
        inner.add(v)
        roots.remove(v)
        roots.update(set(c.gates[v].args) - inner)
    full, values = _table(sorted(roots - set(c.ties)))
    for v in [*sorted(inner, key=levels.get), target]:
        gate = c.gates[v]
        out = full
        for x in gate.args:
            out &= values[x]
        values[v] = out ^ (full if gate.inv else 0)
    return full, values


def _resub(c, fanin, style="care"):
    """Re-cover local AND/NAND nodes using the sensitivity of their real fanout."""
    leaves = [*c.inputs.values(), *c.state.values()]
    local = len(leaves) > 14 or len(c.gates) > 320
    full, values = _table([] if local else leaves)
    levels = dict.fromkeys(c.sources, 0)
    users = {v: set() for v in [*c.sources, *c.gates]}

    def product(args):
        word = full
        for p in args:
            word &= values[p]
        return word

    for i, gate in c.gates.items():
        if not local:
            values[i] = product(gate.args) ^ (full if gate.inv else 0)
        levels[i] = 1 + max(levels[p] for p in gate.args)
        for p in gate.args:
            users[p].add(i)
    sinks = set(c.endpoints)
    # High-fanout control nets would otherwise require a full consumer scan
    # for every attempted substitution. Their span is only a cost estimate.
    long_spans = {
        v: max(levels[u] - 1 for u in uses)
        for v, uses in users.items()
        if len(uses) > 16
    }
    c = copy.copy(c)
    c.gates = c.gates.copy()
    # Every replacement may only use strictly earlier layers. Visit levels
    # in reverse so a newly added user is seen when its divisor is processed.
    for n in sorted(c.gates, key=lambda i: (levels[i], i), reverse=True):
        gate = c.gates[n]
        if local:
            full, values = _window(c, n, levels, users, max(fanin, 9))
        care = full if n in sinks or len(users[n]) > 16 else 0
        if not care:
            for use in users[n]:
                care |= product(p for p in c.gates[use].args if p != n and p in values)
        if not care:
            continue

        def price(terms, inv, gate=gate, n=n):
            layer = max(levels[p] for p in terms)
            bypass = len(terms) == 1 and not inv
            layer += int(not bypass)
            saved = sum(
                len(c.gates[p].args) + 1
                for p in gate.args
                if p in c.gates
                and p not in terms
                and p not in sinks
                and len(users[p]) == 1
            )
            rent = sum(
                max(
                    0,
                    layer
                    - 1
                    - (
                        long_spans[p]
                        if p in long_spans
                        else max(
                            [levels[p], *(levels[u] - 1 for u in users[p] if u != n)]
                        )
                    ),
                )
                for p in terms
            )
            return (
                layer * 5 + 2 * len(terms) + rent + int(inv) - saved - 3 * bypass,
                len(terms),
                layer,
                inv,
                terms,
            )

        best = price(gate.args, gate.inv)
        for inv in [gate.inv] if style == "drop" else (False, True):
            onset = care & (values[n] ^ (full if inv else 0))
            bad = care ^ onset
            if not onset or not bad:
                continue
            if style == "drop":
                pins = list(gate.args)
                for v in gate.args:
                    if len(pins) > 1 and not product(a for a in pins if a != v) & bad:
                        pins.remove(v)
                best = min(best, price(tuple(pins), inv))
                continue
            allowed = [
                v
                for v in (values if local else levels)
                if v in levels
                and levels[v] < levels[n]
                and not onset & ~values[v]
                and bad & ~values[v]
            ]
            # Successively intersect the off-set with each candidate divisor.
            # All accepted leaves cover the on-set by construction.
            if len(allowed) > 24:
                allowed = sorted(
                    allowed, key=lambda p: ((bad & values[p]).bit_count(), levels[p], p)
                )[:24]
            beam = {bad: ()}
            for _j in range(min(fanin, len(gate.args) + 1)):
                nxt = {}
                for remaining, pins in beam.items():
                    for v in allowed:
                        rest = remaining & values[v]
                        if rest == remaining:
                            continue
                        terms = tuple(sorted((*pins, v)))
                        if not rest:
                            best = min(best, price(terms, inv))
                        elif rest not in nxt or terms < nxt[rest]:
                            nxt[rest] = terms
                if not nxt:
                    break
                beam = dict(
                    sorted(
                        nxt.items(), key=lambda item: (item[0].bit_count(), item[1])
                    )[:6]
                )
        _, _, _, inv, terms = best
        if (terms, inv) == (gate.args, gate.inv):
            continue
        for p in gate.args:
            users[p].discard(n)
        for p in terms:
            users[p].add(n)
        c.gates[n] = fabric.Gate(terms, inv)
        values[n] = product(terms) ^ (full if inv else 0)
    # Divisors are earlier by level but their original IDs need not be.
    c.gates = {k: c.gates[k] for k in sorted(c.gates, key=levels.get)}
    return _clean(c)


MODES = (
    "select-parity",
    "select-guard",
    "select-outer",
    "select-unate",
    "select-kernel",
    "select-kernel-care",
    "select-exclusive",
    "select-cut",
    "select-sop",
    "select-factor",
    "select-dual",
    "select-binary",
)


class _Portfolio:
    def __init__(self, g, fanin):
        if type(fanin) is not int or not 2 <= fanin <= 8:
            raise ValueError("selection expects fanin in [2, 8]")
        self.g = _normalize(g)
        self.fanin = fanin
        self.cache = {}

    def build(self, mode):
        if mode in self.cache:
            return self.cache[mode]
        g, k = self.g, self.fanin
        if mode == "select-guard":
            c = _resub(self.build("select-unate"), k)
        elif mode in ("select-unate", "select-outer"):
            c = _collectors(g, k, mode[7:])
        elif mode == "select-kernel":
            c = _native(_rewrite(g), "factor", k)
        elif mode == "select-dual":
            c = _native(_rewrite(g, -1), "factor", k)
        elif mode == "select-binary":
            c = _native(g, "binary", k)
        elif mode == "select-kernel-care":
            c = _resub(self.build("select-kernel"), k)
        elif mode == "select-exclusive":
            # Prefer the largest disappearing output cone. Reversing the
            # output order breaks ties deterministically without names.
            choices = list(_partitions(g))
            if not choices:
                return None
            reduced = min(reversed(choices), key=lambda x: len(x.nodes))
            c = _resub(_collectors(reduced, k, "predicate"), k, "drop")
        elif mode == "select-cut":
            try:
                c = _resub(_native(g, "cut3", k), k)
            except RecursionError:
                # The legacy cut enumerator recursively visits cone depth.
                # Other portfolio members bind the same graph iteratively.
                return None
        elif mode in ("select-parity", "select-factor", "select-sop"):
            c = _resub(_native(g, mode[7:], k), k)
        else:
            raise ValueError(f"unknown selection mode {mode!r}")
        self.cache[mode] = c
        return c

    def proposals(self):
        # Cover complementary search directions before trying another
        # phase of the same topology. No design names or vectors are used.
        yield "select-parity"
        yield "select-guard"
        paired = any(kind == "parity" for kind, _, _ in _coupled(self.g).values())
        if paired:
            yield "select-unate"
            yield "select-outer"
        else:
            yield "select-kernel"
            yield "select-kernel-care"
        yield "select-exclusive"
        # The legacy cut enumerator scans all existing phase consumers.
        # Keep its quadratic search out of very large portfolios.
        if len(self.g.nodes) <= 2048:
            yield "select-cut"
        yield "select-sop"
        yield "select-factor"
        yield "select-dual"
        yield "select-binary"


def _shape(c, intern):
    # Shared intern table gives exact (collision-free) structural keys across
    # all candidates, without expanding reconvergent fanouts into trees.
    ids = {i: -j - 2 for j, i in enumerate([*c.inputs.values(), *c.state.values()])}
    ids.update({i: b - 1 for i, b in c.ties.items()})
    for i, gate in c.gates.items():
        key = (gate.inv, tuple(sorted(ids[v] for v in gate.args)))
        ids[i] = intern.setdefault(key, len(intern) + 1)
    return (
        tuple(sorted(ids[i] for i in c.gates)),
        tuple(ids[i] for i in c.outputs.values()),
        tuple(ids[i] for i in c.next.values()),
    )


def estimate(c: fabric.Circuit, objective="balanced") -> float:
    """Rank structures before routing. These unitless estimates are not timing."""
    from ..optimize import WEIGHTS, score

    if objective not in WEIGHTS:
        raise ValueError(f"unknown objective {objective!r}")
    level = dict.fromkeys(c.sources, 0)
    end = level.copy()
    pins = 0
    taps = Counter()
    for i, gate in c.gates.items():
        level[i] = end[i] = 1 + max(level[v] for v in gate.args)
        pins += len(gate.args)
        for v in gate.args:
            end[v] = max(end[v], level[i] - 1)
            taps[v, level[i]] += 1
    depth = max((level[v] for v in c.terminals), default=0)
    if c.next:
        depth = max(2, depth + depth % 2)
    for v in c.terminals:
        end[v] = depth
    # Exact early-schedule relay count and maximum number of live signals.
    # A difference array avoids allocating a grid for tall carry chains.
    spans = Counter()
    relays = 0
    for i, d in level.items():
        spans[d] += 1
        spans[end[i] + 1] -= 1
        relays += end[i] - d
    current = peak = 0
    for d in sorted(spans):
        current += spans[d]
        peak = max(peak, current)
    fanout = max(taps.values(), default=1)
    area = max(peak * 4, fanout * fanout, len(c.state) * 8)
    links = pins + relays
    cells = len(c.gates) + relays
    return score(
        {
            "area": area,
            "volume": area * (depth + 1),
            "blocks": 5 * cells + 3 * links,
            "active": cells + links,
            "delay_rt": 4 * depth + fanout,
        },
        objective,
    )


def candidates(
    g: rtl.Graph, fanin=6, *, limit=5, objective="balanced"
) -> dict[str, fabric.Circuit]:
    """Return at most five structurally different candidates, cheapest estimate first.

    The caller should still route, extract and prove the winning implementation.
    Lower limits reduce physical trials, not the breadth of native resynthesis.
    """
    if type(limit) is not int or limit <= 0:
        raise ValueError("candidate limit must be a positive integer")
    portfolio = _Portfolio(g, fanin)
    seen = set()
    intern = {}
    choices = {}
    for mode in portfolio.proposals():
        c = portfolio.build(mode)
        if c is None:
            continue
        shape = _shape(c, intern)
        if shape in seen:
            continue
        seen.add(shape)
        choices[mode] = c
        if len(choices) == 5:
            break
    ordered = sorted(choices, key=lambda mode: estimate(choices[mode], objective))
    return {mode: choices[mode] for mode in ordered[:limit]}


def cover(
    g: rtl.Graph, mode="select", fanin=6, *, objective="balanced"
) -> fabric.Circuit:
    """Map the best static proposal or replay a named proposal without placement."""
    if mode == "select":
        return next(iter(candidates(g, fanin, limit=1, objective=objective).values()))
    c = _Portfolio(g, fanin).build(mode)
    if c is None:
        if mode == "select-cut":
            raise ValueError("select-cut exceeded the native cut enumeration depth")
        raise ValueError(f"{mode} needs an output implied by the remaining outputs")
    return c
