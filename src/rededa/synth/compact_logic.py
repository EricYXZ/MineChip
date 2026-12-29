"""Bounded, phase-aware resynthesis for the native Weave collectors.

Keep the RTL clock cut and all Qs. Reassemble carry prefixes, reduce explicit
constant tables and expose short alternatives to cascaded muxes. Share their
repeated control products only within combinational timing slack. No test
vectors, state-reachability assumptions or external netlist are used.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from copy import copy
from itertools import combinations

from . import fabric, selection


def _prefixes(g):
    """Recover ordered generate/propagate pairs from signed OR/XOR nodes.

    A generate alone is insufficient to identify a reusable high group. Match
    *both* G and P at every join. The low end may be any carry-in expression.
    A size bound also handles DAGs that reuse one group at several positions.
    """
    groups = defaultdict(dict)
    chains = {}

    def conjunction(x, y):
        node = g.cache.get(("OR", tuple(sorted((-x, -y)))))
        return -node if node else None

    for n, (op, args) in g.nodes.items():
        if op != "XOR":
            continue
        a, b = args
        # Inverted operands catch subtraction and signed/unsigned comparison.
        for p, x, y in ((n, a, b), (n, -a, -b), (-n, -a, b), (-n, a, -b)):
            if gen := conjunction(x, y):
                groups[gen][p] = ((gen, p),)

    for n, (op, args) in g.nodes.items():
        if op != "OR" or len(args) != 2:
            continue
        for high, branch in (args, args[::-1]):
            if high not in groups or branch >= 0:
                continue
            kind, product = g.nodes[-branch]
            if kind != "OR" or len(product) != 2:
                continue
            # G = Gh | (Ph & Gl), P = Ph & Pl, in either operand order.
            for a, b in (product, product[::-1]):
                ph, low = -a, -b
                if ph not in groups[high]:
                    continue
                top = groups[high][ph]
                tail = chains.get(low, ((low, None),))
                if len(chains.get(n, ())) < len(top) + len(tail) <= 256:
                    chains[n] = top + tail
                for pl, bottom in groups.get(low, {}).items():
                    if len(top) + len(bottom) <= 256 and (p := conjunction(ph, pl)):
                        groups[n][p] = top + bottom
    return chains


def _carry(g, word, radix):
    """Share aligned low groups across successive sums and keep a short head."""

    def combine(group):
        propagate, terms = [], []
        for gen, p in group:
            terms.append(g.make("AND", *propagate, gen))
            propagate.append(p)
        return (
            g.make("OR", *terms),
            g.make("AND", *propagate) if propagate[-1] is not None else None,
        )

    # Word order is most to least significant. Generate the same low group
    # for every sum bit, regardless of how many high positions precede it.
    head = len(word) % radix if len(word) > radix else 0
    high, word = word[:head], word[head:]
    while len(word) > radix:
        word = [combine(word[max(0, i - radix) : i]) for i in reversed(range(len(word), 0, -radix))]
    low = combine(word)[0]
    return combine((*high, (low, None)))[0] if high else low


def _merge_cubes(rows):
    """Replace adjacent complete cubes A.x and A.!x by their common product A."""
    terms = {frozenset(row) for row in rows}
    while terms:
        merged, shorter = set(), set()
        for term in terms:
            for x in term:
                rest = term - {x}
                if rest | {-x} in terms:
                    merged.add(term)
                    shorter.add(rest)
        if not merged:
            break
        terms = (terms - merged) | shorter
    return sorted(tuple(sorted(row)) for row in terms)


def _table(g, root, leaves):
    """Enumerate the entire small address space, including default entries."""
    width = 1 << len(leaves)
    mask = (1 << width) - 1
    # Lane k assigns zero to input j if bit j of k is set.
    patterns = {1: mask, **{x: mask // ((1 << (1 << j)) + 1) for j, x in enumerate(leaves)}}
    todo, cone = [root], set()
    while todo:
        i = todo.pop()
        if i in cone or i in patterns:
            continue
        if len(cone) == 256:
            return None
        cone.add(i)
        todo.extend(map(abs, g.nodes[i][1]))
    for i in sorted(cone):
        op, args = g.nodes[i]
        value = 0
        for p in args:
            bits = patterns[abs(p)] ^ (mask if p < 0 else 0)
            value = value | bits if op == "OR" else value ^ bits
        patterns[i] = value
    word = patterns[root]
    invert = word.bit_count() > width // 2
    if invert:
        word ^= mask
    if word.bit_count() >= len(g.nodes[root][1]):
        return None
    return invert, _merge_cubes(
        tuple(-p if k >> j & 1 else p for j, p in enumerate(leaves))
        for k in range(width)
        if word >> k & 1
    )


def _sparse_tables(g):
    """Look for wide sums of minterms with at most six distinct address bits."""
    supports, replacements = {}, {}
    for n, (op, args) in g.nodes.items():
        if op == "TRUE":
            supports[n] = set()
            continue
        if op == "IN":
            supports[n] = {n}
            continue
        if op not in ("OR", "XOR"):
            raise ValueError(f"unsupported compact mapper operation {op!r}")
        leaves = set()
        for v in args:
            if abs(v) not in supports:
                break
            leaves.update(supports[abs(v)])
            if len(leaves) > 6:
                break
        else:
            supports[n] = leaves
            if len(args) > 6 and len(leaves) > 1 and (table := _table(g, n, sorted(leaves))):
                replacements[n] = table
    return replacements


def _interfaces(g):
    """Retain named top-level wiring and aliases shared across RTL scopes."""
    scopes = defaultdict(set)
    for table in (g.net_names, g.inputs, g.state_bits):
        for name, n in table.items():
            scopes[abs(n)].add(name.rpartition(".")[0])
    return {n for n, paths in scopes.items() if n != 1 and (len(paths) > 1 or "" in paths)}


def _inverted_mux(g, v):
    """Return select, low and high literals for !v, if v is a two-arm mux."""
    op, args = g.nodes[abs(v)]
    if op != "OR" or len(args) != 2 or max(args) >= 0:
        return None
    (a, left), (b, right) = (g.nodes[-x] for x in args)
    if a != "OR" or b != "OR" or len(left) != 2 or len(right) != 2:
        return None
    for select, low in (left, left[::-1]):
        if -select in right:
            high = right[1 - right.index(-select)]
            if select < 0:
                low, high = high, low
            return abs(select), low if v > 0 else -low, high if v > 0 else -high
    return None


def _decode(original, g, args, mapping, boundary):
    """Predecode muxed addresses or absorb redundant tests on a word select."""
    if 3 <= len(args) <= 6:
        cols = [_inverted_mux(original, x) for x in args]
        if not all(cols) or len({col[0] for col in cols}) != 1:
            return None
        # Decode each possible address in parallel with the select. Splitting
        # low and high bits lets many words share the same partial decoders.
        select = mapping[cols[0][0]]
        half = len(cols) // 2
        arms = []
        for lane, enable in ((1, -select), (2, select)):
            if any(original.nodes[abs(col[lane])][0] != "IN" for col in cols):
                return None
            pins = sorted((mapping[col[lane]] for col in cols), key=abs)
            lo, hi = g.make("AND", *pins[:half]), g.make("AND", *pins[half:])
            arms.append(g.make("AND", enable, lo, hi))
        return -g.make("OR", *arms)
    if len(args) != 2 or min(args) < 0:
        return None
    for address, guard in (args, args[::-1]):
        op, bits = original.nodes[address]
        if op != "OR" or not 3 <= len(bits) <= 6:
            continue
        if any(original.nodes[abs(x)][0] != "IN" for x in bits):
            continue
        # In a mismatch OR, !x already covers !(x | y). For example a
        # nonzero word address itself implies the nonzero-address guard.
        todo, seen, controls = [guard], set(), set()
        removed = False
        while todo:
            x = todo.pop()
            if x in seen:
                continue
            seen.add(x)
            if len(seen) > 256:
                return None
            kind, pins = original.nodes[abs(x)]
            if x > 0 and x not in boundary and kind == "OR":
                todo.extend(pins)
            elif x < 0 and kind == "OR" and any(-p in bits for p in pins):
                removed = True
            else:
                controls.add(x)
        if removed:
            control = g.make("OR", *(mapping[x] for x in sorted(controls)))
            return g.make("OR", control, mapping[address])
    return None


def _rewrite(original, fanin, boundary):
    # Hash into a private overlay. Original names, PI/Q IDs and proof inputs
    # stay valid, including for callers comparing several mapping options.
    g = copy(original)
    g.nodes, g.cache = original.nodes.copy(), original.cache.copy()
    tables = _sparse_tables(original)
    chains = _prefixes(original)
    parity_inputs = {abs(x) for op, args in original.nodes.values() if op == "XOR" for x in args}
    loads = Counter(
        abs(x) for op, args in original.nodes.values() if op in ("OR", "XOR") for x in args
    )
    flat, mapping = {}, {}

    def propagate(gen, p):
        if p is None:
            return None
        # Every atom was matched as G = a.b and P = a xor b. G already
        # covers a=b=1, so G | P.c also accepts the shorter P = a | b.
        return g.make("OR", *(-mapping[x] for x in original.nodes[-gen][1]))

    for n, (op, args) in original.nodes.items():
        if op in ("IN", "TRUE"):
            v = n
        elif (
            op == "OR"
            and loads[n] >= 8
            and (decoded := _decode(original, g, args, mapping, boundary))
        ):
            v = decoded
        elif n in tables:
            invert, rows = tables[n]
            v = g.make("OR", *(g.make("AND", *(mapping[p] for p in row)) for row in rows))
            if invert:
                v = -v
        elif n in chains and len(chains[n]) >= 3:
            word = [(mapping[t], propagate(t, p)) for t, p in chains[n]]
            v = _carry(g, word, fanin)
        elif op == "OR":
            # Constant addends leave associative reductions feeding sum XORs.
            # Partition by stable leaf order so nearby sum bits reuse groups.
            terms = {z for p in args for z in flat.get(p, (p,))}
            if n not in boundary and len(terms) <= 64:
                flat[n] = terms
            if len(terms) >= 4 and n in parity_inputs:
                pins = [mapping[p] for p in sorted(terms, key=abs)]
                v = g.make(
                    "OR", *(g.make("OR", *pins[j : j + fanin]) for j in range(0, len(pins), fanin))
                )
            else:
                v = g.make(op, *(mapping[x] for x in args))
        else:
            v = g.make(op, *(mapping[x] for x in args))
        mapping[n], mapping[-n] = v, -v
    g.outputs = {k: mapping[v] for k, v in g.outputs.items()}
    g.next_bits = {k: mapping[v] for k, v in g.next_bits.items()}
    return g, mapping


class _Collectors(fabric.Products):
    """Price both phases of bounded distributive rewrites by arrival and area flow."""

    def __init__(self, g, fanin):
        super().__init__(g, fanin)
        self.depth = {1: 0, -1: 0}
        for i in (*g.inputs.values(), *g.state_bits.values()):
            self.depth[i], self.depth[-i] = 0, 1
        self.refs = Counter()
        self.cost = defaultdict(float)

    def product(self, *args):
        pins = set(args) - {1}
        if -1 in pins or any(-x in pins for x in pins):
            return -1
        if len(pins) < 2:
            return next(iter(pins), 1)
        if len(pins) > self.fanin:
            # Combine early inputs first. A late signal need not wait behind
            # a full extra level merely because it sorted first by ID.
            ordered = sorted(pins, key=lambda x: (self.depth[x], x))
            while len(ordered) > self.fanin:
                count = min(self.fanin, len(ordered) - self.fanin + 1)
                sub = self.product(*ordered[:count])
                ordered = sorted([sub, *ordered[count:]], key=lambda x: (self.depth[x], x))
            return self.product(*ordered)
        v = super().product(*pins)
        if v not in self.depth:
            ins = self.terms[v]
            self.depth[v] = self.depth[-v] = 1 + max(self.depth[p] for p in ins)
            self.cost[v] = self.cost[-v] = (
                1 + 0.55 * len(ins) + sum(self.cost[p] / max(1, self.refs[p]) for p in ins)
            )
        return v

    def rank(self, v):
        score = 2 * self.depth[v] + self.cost[v] / max(1, self.refs[v])
        return score, self.depth[v], self.cost[v], v

    def flatten(self, pins):
        out = list(pins)
        for _ in range(self.fanin):
            eligible = [
                x
                for x in out
                if x in self.terms
                and self.refs[x] < 2
                and len(out) + len(self.terms[x]) <= self.fanin + 1
            ]
            if not eligible:
                break
            x = max(eligible, key=lambda x: (self.depth[x], -self.refs[x]))
            out.remove(x)
            out.extend(self.terms[x])
        return tuple(sorted(set(out)))

    def distribute(self, pins):
        # Represent the complement of the target as a sum of products.
        # Expanding A.(B+C) to A.B + A.C trades depth for input contacts.
        terms = [self.flatten((-v,)) for v in pins]
        best = self.product(*pins)
        while True:
            candidate = self.product(*(-self.product(*term) for term in terms))
            if self.rank(candidate) < self.rank(best):
                best = candidate
            if len(terms) >= self.fanin:
                break
            choices = [
                (self.depth[x], -self.refs[x], x, i)
                for i, term in enumerate(terms)
                for x in term
                if -x in self.terms
                and self.refs[x] < 2
                and len(self.terms[-x]) + len(terms) <= self.fanin + 1
            ]
            if not choices:
                break
            _, _, x, i = max(choices)
            common = tuple(p for p in terms.pop(i) if p != x)
            terms.extend(self.flatten((*common, -p)) for p in self.terms[-x])
        return best

    def map_terms(self, original, outputs, ds, guards):
        todo = [*outputs.values(), *ds.values()]
        refs, live = Counter(todo), set()
        while todo:
            n = abs(todo.pop())
            if n in live or n not in original.terms:
                continue
            live.add(n)
            todo.extend(original.terms[n])
            refs.update(original.terms[n])

        mapped = {v: v for v in self.depth}
        self.refs.update({x: refs[x] for x in self.depth})
        for n in sorted(live):
            pins = tuple(mapped[v] for v in original.terms[n])
            v = self.product(*pins)
            if v in self.terms:
                v = self.distribute(pins)
                if v in self.terms:
                    v = min(v, -self.distribute((-v,)), key=self.rank)
            mapped[n], mapped[-n] = v, -v
            # Count named interfaces as shared in both phases, even when
            # only one consumer is present in this particular configuration.
            self.refs[v] += refs[n] + (2 if n in guards else 0)
            self.refs[-v] += refs[-n] + (2 if n in guards else 0)
        return mapped


def _restore_order(c, gates, edited, latest):
    """Recheck simultaneous substitutions using actual downstream arrivals."""
    levels = dict.fromkeys(c.sources, 0)
    ordered = {}
    todo = list(reversed(c.endpoints))
    while todo:
        n = todo[-1]
        if n in levels:
            todo.pop()
            continue
        gate = gates[n]
        missing = [v for v in gate.args if v not in levels]
        if missing:
            todo.extend(reversed(missing))
            continue
        arrival = 1 + max(levels[v] for v in gate.args)
        if n in edited and arrival > latest[n]:
            # All original pins were reached, either directly or through
            # the newly factored product. Undo just this late substitution.
            gate = c.gates[n]
            arrival = 1 + max(levels[v] for v in gate.args)
        levels[n] = arrival
        ordered[n] = gate
        todo.pop()
    keep = set(c.endpoints)
    for n, gate in reversed(ordered.items()):
        if n in keep:
            keep.update(gate.args)
    c.gates = {n: gate for n, gate in ordered.items() if n in keep}


def _share_controls(c, minimum=8):
    """Factor repeated control products across bus bits, retaining timing slack."""
    for _ in range(2):
        gates = c.gates.copy()
        depth = dict.fromkeys(c.sources, 0)
        for n, gate in gates.items():
            depth[n] = 1 + max(depth[x] for x in gate.args)
        latest = dict.fromkeys(gates, max(depth.values(), default=0))
        # Adding a level on a shared Q selector delays every read/hold arm
        # of that word. Reserve its early arrival before propagating slack.
        regs = set(c.state.values())
        taps = Counter(
            v
            for g in gates.values()
            if len(g.args) == 2 and any(x in regs for x in g.args)
            for v in g.args
        )
        for n, count in taps.items():
            if count >= minimum and n in gates:
                latest[n] = depth[n]
        for n, gate in reversed(gates.items()):
            for v in gate.args:
                if v in gates:
                    latest[v] = min(latest[v], latest[n] - 1)

        uses = defaultdict(list)
        existing = {tuple(sorted(g.args)): n for n, g in gates.items() if not g.inv}
        for n, gate in gates.items():
            # Weave has at most eight inputs. A proper subproduct leaves
            # at least one data pin on the individual bit's collector.
            for size in range(2, len(gate.args)):
                for key in combinations(sorted(gate.args), size):
                    if latest[n] == depth[n] and any(depth[x] + 1 == depth[n] for x in key):
                        continue
                    uses[key].append(n)
        fresh = max([*gates, *c.sources], default=1) + 1
        locked, edited = set(), set()
        choices = (pins for pins, users in uses.items() if len(users) >= minimum)
        for key in sorted(choices, key=lambda k: (-len(uses[k]) * (len(k) - 1), -len(k), k)):
            ready = [n for n in uses[key] if n not in locked and n not in edited]
            if len(ready) < minimum:
                continue
            term = existing.get(key)
            if term is None or term in edited:
                term = fresh
                fresh += 1
                gates[term] = fabric.Gate(key)
            for n in ready:
                gate = gates[n]
                args = tuple(dict.fromkeys(term if x in key else x for x in gate.args))
                gates[n] = fabric.Gate(args, gate.inv)
                edited.add(n)
            locked.add(term)
        if not edited:
            break
        _restore_order(c, gates, edited, latest)


def cover(g, fanin=6) -> fabric.Circuit:
    """Map a signed RTL DAG to legal static Weave gates without changing the clock cut.

    boundary_nodes maps each surviving original absolute RTL node ID to its
    materialized physical IDs, including both phases if both actually exist.
    Optimized-away wires do not create extra gates for inspection.
    """
    if type(fanin) is not int or not 2 <= fanin <= 8:
        raise ValueError("compact mapping requires fanin in [2, 8]")
    boundary = _interfaces(g)
    work, rewritten = _rewrite(g, fanin, boundary)
    # Temporary extra references prevent single-use inlining across module
    # ports. Only real output and D roots are bound below.
    marks = {object(): rewritten[n] for n in sorted(boundary)}
    work.outputs.update(marks)
    seed = fabric.Products(work, fanin)
    outputs, ds = seed.translate("parity")
    guards = {abs(outputs.pop(key)) for key in marks}
    mapper = _Collectors(work, fanin)
    mapped = mapper.map_terms(seed, outputs, ds, guards)
    circuit = selection._bind(
        mapper,
        {k: mapped[v] for k, v in outputs.items()},
        {k: mapped[v] for k, v in ds.items()},
    )
    _share_controls(circuit)
    physical = set(circuit.sources) | set(circuit.gates)
    circuit.boundary_nodes = {}
    for n in g.nodes:
        term = abs(seed.table.get(abs(rewritten[n]), 0))
        v = abs(mapped.get(term, 0))
        contacts = [mapper.fixed[x] for x in (v, -v) if mapper.fixed.get(x) in physical]
        if contacts:
            circuit.boundary_nodes[n] = contacts
    return circuit
