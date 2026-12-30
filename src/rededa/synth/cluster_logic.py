"""Factor word-wide mux controls before mapping a clustered compute grid.

Each local cone is represented as an OR of data terms qualified by
products of control literals. A repeated datum needs one physical branch
using the OR of its qualifying products. The same control expression can
then be shared across the bits of a word. An arbitrary expression, even
one depending on the datum itself, can serve as a control. No exclusivity
or reachability assumptions are made about selectors.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from copy import copy
from dataclasses import dataclass
from itertools import combinations

from .. import gold, redproof, rtl
from ..frontend.logic import Logic
from . import compact_logic, fabric, selection


@dataclass(frozen=True, slots=True)
class _Expansion:
    # Each entry denotes (signed data literal, AND of signed qualifiers).
    terms: tuple[tuple[int, tuple[int, ...]], ...]
    muxes: int = 0
    cost: int = 0


def _mux(g, node):
    """Recover s ? t : f in either order of both ANDs."""
    op, args = g.nodes[node]
    if op != "OR" or len(args) != 2 or max(args) >= 0:
        return None
    (a, left), (b, right) = (g.nodes[-x] for x in args)
    if a != "OR" or b != "OR" or len(left) != 2 or len(right) != 2:
        return None
    for s, t in (left, left[::-1]):
        if -s in right:
            return -s, -t, -right[1 - right.index(-s)]
    return None


def _vectors(g):
    """Use names only to discover word boundaries, never to assert a function."""
    seen = set()
    for table in (g.inputs, g.state_bits, g.net_names, g.outputs, g.next_bits):
        words = defaultdict(dict)
        for name, pin in table.items():
            if isinstance(name, str) and (m := re.fullmatch(r"(.+)\[(\d{1,3})\]", name)):
                words[m[1]][int(m[2])] = pin
        for group in words.values():
            if 8 <= len(group) <= 128 and max(group) == len(group) - 1:
                word = tuple(group[i] for i in range(len(group)))
                if word not in seen:
                    seen.add(word)
                    yield word


def _overlay(g):
    h = copy(g)
    h.nodes, h.cache = g.nodes.copy(), g.cache.copy()
    return h


def _references(g):
    # A prefix builder may retain unused high propagates. Count only the
    # cones of the actual D/output roots when checking for private sum bits.
    refs = Counter(map(abs, [*g.next_bits.values(), *g.outputs.values()]))
    for n, (op, pins) in reversed(g.nodes.items()):
        if n in refs and op in ("OR", "XOR"):
            refs.update(map(abs, pins))
    return refs


def _add_sub(g, word, operands, refs, logic):
    """Recognize a full prefix add/sub pair with exclusive final sum bits."""
    if min(word) <= 1 or len(set(word)) != len(word):
        return None
    if not (root := _mux(g, word[0])):
        return None
    sel, diff, plus = root
    if diff > 0:
        sel, diff, plus = -sel, plus, diff
    if diff >= 0 or plus <= 0 or abs(sel) >= min(word):
        return None
    # Bit zero is A xor B for addition and !(A xor !B) for subtraction.
    (op, left), (kind, right) = g.nodes[plus], g.nodes[-diff]
    if op != "XOR" or kind != "XOR":
        return None
    for a, b in (left, left[::-1]):
        if a not in right or -b not in right:
            continue
        xs = operands.get((len(word), a), ())
        ys = operands.get((len(word), b), ())
        if len(xs) * len(ys) > 16:
            continue
        for x in xs:
            for y in ys:
                add, sub = logic.add(x, y), logic.add(x, y, sub=True)
                # Confirm *every* original signed edge. An incomplete word,
                # another carry-in, or a different select at any bit fails.
                if logic.choose(sel, sub, add) != word:
                    continue
                if all(refs[abs(v)] == 1 for v in (*add[1:], *sub[1:])):
                    return sel, x, y
    return None


def _substitute(g, changes):
    """Rebuild just the live cone in topological order after substitutions."""
    out = rtl.Graph()
    out.clock = g.clock
    table = {1: 1}
    for n, (op, pins) in g.nodes.items():
        if op == "IN":
            table[n] = out.make("IN", *pins)

    def read(v):
        return table[v] if v > 0 else -table[-v]

    todo = list(reversed([*g.next_bits.values(), *g.outputs.values()]))
    active = set()
    while todo:
        n = abs(todo[-1])
        if n in table:
            todo.pop()
            continue
        op, pins = g.nodes[n]
        replace = n in changes and changes[n] != n
        if replace:
            pins = (changes[n],)
        missing = [pin for pin in pins if abs(pin) not in table]
        if missing:
            active.add(n)
            if any(abs(pin) in active for pin in missing):
                raise ValueError("cyclic cluster arithmetic substitution")
            todo.extend(reversed(missing))
            continue
        active.discard(n)
        table[n] = read(changes[n]) if replace else out.make(op, *map(read, pins))
        todo.pop()
    for name in ("inputs", "state_bits", "outputs", "next_bits", "net_names"):
        wires = {k: read(v) for k, v in getattr(g, name).items() if abs(v) in table}
        setattr(out, name, wires)
    return out, table


def _shared_carries(g, fanin):
    """Realize a conditional sum/difference using one carry/borrow prefix.

    For addition, C' = A.B | (A | B).C. For subtraction the same equation
    with !A generates the borrow. Both start at zero and give the result bit
    A xor B xor C. Selecting A's phase once per bit shares the whole prefix.
    """
    words = list(_vectors(g))
    operands = defaultdict(list)
    for word in words:
        if all(g.nodes[abs(pin)][0] == "IN" for pin in word):
            operands[len(word), word[0]].append(word)
    refs = _references(g)
    h = _overlay(g)
    logic = Logic(h, "prefix")
    changes = {}
    count = 0
    for word in words:
        if any(n in changes for n in word):
            continue
        if not (match := _add_sub(g, word, operands, refs, logic)):
            continue
        sel, a, b = match
        pairs = []
        for n, x, y in zip(word, a, b, strict=True):
            carry = compact_logic._carry(h, pairs[::-1], fanin) if pairs else -1
            changes[n] = h.make("XOR", h.make("XOR", x, y), carry)
            phase = h.make("XOR", x, sel)
            pairs.append((h.make("AND", phase, y), h.make("OR", phase, y)))
        count += 1
    if not changes:
        return g, None, 0
    out, table = _substitute(h, changes)
    return out, {n: abs(v) for n, v in table.items() if n in g.nodes}, count


def _sums(g, logic):
    """Find complete sums by their low parity, then rebuild every carry."""
    operands = defaultdict(list)
    for word in _vectors(g):
        operands[word[0]].append(word)
    for op, pins in g.nodes.values():
        if op != "XOR":
            continue
        a, b = (operands.get(v, ()) for v in pins)
        if len(a) * len(b) > 16:
            continue
        for x in a:
            for y in b:
                if len(x) != len(y):
                    continue
                word = logic.add(x, y)
                if (
                    min(word) > 1
                    and len(set(word)) == len(word)
                    and all(n in g.nodes for n in word)
                ):
                    yield word, x, y


def _selected_increment(g, logic, arms, refs, word, a, b):
    """Fold a variable stride and a second offset into a single modular sum.

    The stride may select between two adjacent powers of two. The actual
    stride selector can have either phase. No alignment is assumed of A.
    """
    if any(refs[n] != 1 for n in word):
        return None
    for x, y in ((a, b), (b, a)):
        for s, low in arms.get(word[0], {}).items():
            if low != [x[0]] or g.nodes[abs(s)][0] != "IN":
                continue
            branches = [arms.get(v, {}).get(s, ()) for v in word]
            if any(len(row) != 1 for row in branches):
                continue
            other = tuple(row[0] for row in branches)
            k = next((i for i, v in enumerate(other) if v != x[i]), None)
            if k is None or k + 1 >= len(x) or other[k] < 0:
                continue
            op, pins = g.nodes[other[k]]
            if op != "XOR" or x[k] not in pins:
                continue
            z = pins[1 - pins.index(x[k])]
            if g.nodes[abs(z)][0] != "IN" or any(refs[abs(v)] != 1 for v in other[k:]):
                continue
            stride = (-1,) * k + (z, -z) + (-1,) * (len(x) - k - 2)
            target = logic.choose(s, word, other)
            if logic.add(x, stride) == other and all(n in g.nodes for n in target):
                return target, x, logic.choose(s, y, stride)
    return None


def _requirements(g, blocked):
    """Find input literals necessary for each internal signal to affect any D/O.

    The possible edits are independent unknowns for the forward implication
    pass. An OR input can affect its output only if all other inputs are low.
    Intersect these requirements over *every* use, including direct endpoints.
    XOR adds no conditions. Missing facts only suppress a sharing opportunity.
    """
    forced = {}
    for n, (op, args) in g.nodes.items():
        if op == "IN":
            forced[n], forced[-n] = {n}, {-n}
        elif op == "OR" and n not in blocked:
            forced[n] = set.intersection(*(forced[v] for v in args))
            forced[-n] = set.union(*(forced[-v] for v in args))
        else:
            forced[n] = forced[-n] = set()
    required = {abs(v): set() for v in (*g.next_bits.values(), *g.outputs.values())}
    for n, (op, args) in reversed(g.nodes.items()):
        if n not in required or op not in ("OR", "XOR"):
            continue
        for pin in args:
            need = required[n].copy()
            if op == "OR" and len(args) <= 32:
                for other in args:
                    if other != pin:
                        need.update(forced[-other])
            if abs(pin) in required:
                required[abs(pin)].intersection_update(need)
            else:
                required[abs(pin)] = need
    return required


def _fanout(g, seeds):
    touched = set(seeds)
    for n, (op, pins) in g.nodes.items():
        if op in ("OR", "XOR") and any(abs(v) in touched for v in pins):
            touched.add(n)
    return touched


def _shared_addends(g, groups=False):
    """Combine adders behind a common mux or provably disjoint demand guards."""
    h = _overlay(g)
    logic = Logic(h, "prefix")
    refs = _references(g)
    arms = defaultdict(lambda: defaultdict(list))
    for n in g.nodes:
        if root := _mux(g, n):
            s, t, f = root
            arms[t][s].append(f)
            arms[f][-s].append(t)
    sums, selected, changes, conditional = [], [], {}, set()
    count = 0
    for word, a, b in _sums(g, logic):
        match = _selected_increment(g, logic, arms, refs, word, a, b)
        if match:
            target, x, y = match
            changes.update(zip(target, logic.add(x, y), strict=True))
            selected.append(match)
            count += 1
        elif all(g.nodes[abs(v)][0] == "IN" for v in (*a, *b)):
            sums.append((word, a, b))
    if len(sums) >= 2:
        blocked = set(changes).union(*(set(word) for word, _, _ in sums))
        need = _requirements(g, blocked)
        guards = {w: set.intersection(*(need.get(n, set()) for n in w)) for w, _, _ in sums}
        extra = []
        if groups and selected:
            # A third sum can have computed operands. Never feed a result
            # (even indirectly) into its own shared adder.
            dependent = _fanout(h, blocked)
            for word, x, y in selected:
                if not any(abs(v) in dependent for v in (*x, *y)):
                    guard = set.intersection(*(need.get(n, set()) for n in word))
                    extra.append((word, x, y, guard))
        for (l, x, a), (r, y, b) in combinations(sums, 2):
            if set(l) & set(r) or changes.keys() & set(l + r):
                continue
            sels = guards[l] & {-s for s in guards[r]}
            if not sels:
                continue
            # Orient the shared operand as the second addend on both sides.
            if x == y:
                x, a, y, b = a, x, b, y
            elif x == b:
                x, a = a, x
            elif a == y:
                y, b = b, y
            if a != b:
                continue
            sel = min(sels, key=lambda s: (abs(s), s))
            first, second = logic.choose(sel, x, y), a
            targets = [l, r]
            for word, u, v, guard in extra:
                if len(word) != len(l) or conditional.intersection(word):
                    continue
                disjoint = guard & {-s for s in guards[l] & guards[r]}
                if disjoint:
                    # When either original result is needed the new select
                    # is necessarily false. The third result needs it true.
                    s = min(disjoint, key=lambda t: (abs(t), t))
                    first, second = logic.choose(s, u, first), logic.choose(s, v, second)
                    targets.append(word)
                    count += 1
                    break
            result = logic.add(first, second)
            for word in targets:
                changes.update(zip(word, result, strict=True))
                conditional.update(word)
            count += 1
    if not changes:
        return g, None, 0
    out, table = _substitute(h, changes)
    # A value visible only behind a guard need not equal the original
    # unconditionally. Never publish those internal signals as probe aliases.
    conditional = _fanout(g, conditional)
    aliases = {n: abs(v) for n, v in table.items() if n in g.nodes and n not in conditional}
    return out, aliases, count


def _factor(g, fanin):
    """Build a private graph. Stop at shared signals, parity, or a large cut."""
    roots = [*g.next_bits.values(), *g.outputs.values()]
    refs = Counter(map(abs, roots))
    muxes = {}
    for n, (op, args) in g.nodes.items():
        if op in ("OR", "XOR"):
            refs.update(map(abs, args))
            if mux := _mux(g, n):
                muxes[n] = mux
        elif op not in ("IN", "TRUE"):
            raise ValueError(f"unsupported cluster mapper operation {op!r}")
    # Restrict factoring to repeated controls. A selector is charged only
    # once per mux even when the two physical arms appear in opposite phases.
    select = Counter(abs(s) for s, _, _ in muxes.values())
    controls = {n for n in g.nodes if refs[n] >= 4 * fanin or select[n] >= 8}
    for n, (op, args) in g.nodes.items():
        if op in ("OR", "XOR") and all(abs(pin) in controls for pin in args):
            controls.add(n)
    limit = fanin + 2

    def expand(v, depth=0):
        n = abs(v)
        if depth and n in controls:
            return _Expansion(((1, (v,)),))
        atom = _Expansion(((v, ()),))
        op, args = g.nodes[n]
        if op != "OR" or depth >= 32 or (depth and refs[n] > 1):
            return atom
        count = 0
        if n in muxes and abs(muxes[n][0]) in controls:
            s, high, low = muxes[n]
            # The complement of a mux flips both data arms only.
            branches = ((high if v > 0 else -high, (s,)), (low if v > 0 else -low, (-s,)))
            count = 1
        elif v > 0:
            branches = ((pin, ()) for pin in args)
        else:
            # Only distribute a product containing at most one data term.
            mask = tuple(-x for x in args if abs(x) in controls)
            data = tuple(-x for x in args if abs(x) not in controls)
            if len(data) > 1:
                return atom
            if not data:
                return _Expansion(((1, mask),), cost=1)
            branches = ((data[0], mask),)
        cost = 1 + 2 * count
        terms = []
        for pin, mask in branches:
            sub = expand(pin, depth + 1)
            count += sub.muxes
            cost += sub.cost
            for signal, condition in sub.terms:
                guard = frozenset(condition + mask)
                if len(guard) > 16:
                    return atom
                if any(-p in guard for p in guard):
                    continue
                terms.append((signal, tuple(sorted(guard))))
            if len(terms) > 4 * limit:
                return atom
        if len({data for data, _ in terms}) > limit:
            return atom
        return _Expansion(tuple(terms), count, cost)

    out = rtl.Graph()
    out.clock = g.clock
    table = {1: 1, -1: -1}
    roots = set(map(abs, roots))

    def rewrite(n):
        choices = []
        for phase in (1, -1):
            sub = expand(phase * n)
            if sub.muxes < 2:
                continue
            groups = defaultdict(list)
            for signal, guard in sub.terms:
                groups[signal].append(guard)
            # Estimate private data collectors only. Control cost is shared
            # across the word and assessed by the native cover afterwards.
            saving = sub.cost - 1 - sum(s != 1 and bool(p[0]) for s, p in groups.items())
            if saving >= 0:
                choices.append((saving, sub.muxes, phase, groups))
        if not choices:
            return None
        _, _, phase, groups = max(choices, key=lambda x: x[:3])
        branches = []
        for data, rows in groups.items():
            products = (out.make("AND", *(table[x] for x in pins)) for pins in rows)
            enable = out.make("OR", *products)
            branches.append(out.make("AND", table[data], enable))
        return phase * out.make("OR", *branches)

    for n, (op, args) in g.nodes.items():
        if n == 1:
            continue
        if op == "IN":
            mapped = out.make(op, *args)
        else:
            mapped = out.make(op, *(table[x] for x in args))
            if op == "OR" and (n in roots or refs[n] > 1):
                mapped = rewrite(n) or mapped
        table[n] = mapped
        table[-n] = -mapped
    for name in ("inputs", "state_bits", "outputs", "next_bits", "net_names"):
        setattr(out, name, {key: table[v] for key, v in getattr(g, name).items()})
    # Navigation IDs are temporary aliases only. Trim retains every Q as
    # a temporal root, including one used only on the memory side of a cut.
    marks = {object(): n for n in g.nodes}
    out.net_names.update({key: table[n] for key, n in marks.items()})
    selection._trim(out)
    aliases = {n: abs(out.net_names.pop(key)) for key, n in marks.items() if key in out.net_names}
    return out, aliases


def _deadlines(c, limit, *, early=False):
    depth = dict.fromkeys(c.sources, 0)
    for n, gate in c.gates.items():
        depth[n] = 1 + max(depth[v] for v in gate.args)
    top = max(depth.values(), default=0) if limit is None else limit
    latest = dict.fromkeys(c.gates, top)
    if early:
        for v in c.next.values():
            if v in latest:
                # Protect the first two possible short clock clusters.
                latest[v] = min(top, 4 if depth[v] <= 4 else 8 if depth[v] <= 8 else top)
    for n, gate in reversed(c.gates.items()):
        for v in gate.args:
            if v in latest:
                latest[v] = min(latest[v], latest[n] - 1)
    return depth, latest


def _rebalance(c, fanin):
    """Pull late inputs through positive ANDs without adding collectors.

    Aim for two six-stage clock intervals. The target only orders legal
    substitutions. The physical scheduler recomputes the attained depth.
    """
    depth, latest = _deadlines(c, 12)
    loads = Counter(v for gate in c.gates.values() for v in gate.args)
    loads.update(c.endpoints)
    gates = c.gates.copy()
    fresh = max([*c.sources, *gates], default=0) + 1

    def arrival(pins):
        return 1 + max(depth[v] for v in pins)

    def positive(v):
        return v in gates and not gates[v].inv and len(gates[v].args) > 1

    for n, gate in c.gates.items():
        pins = gate.args
        for _ in range(fanin):
            if arrival(pins) <= latest[n]:
                break
            choices = []
            for v in pins:
                if positive(v) and depth[v] >= latest[n]:
                    flat = tuple(dict.fromkeys([*(x for x in pins if x != v), *gates[v].args]))
                    if len(flat) <= fanin:
                        choices.append(
                            (arrival(flat), sum(depth[x] for x in flat), len(flat), flat)
                        )
            if not choices:
                break
            pins = min(choices)[-1]
        if arrival(pins) > latest[n]:
            # Redistribute private subproducts. A late bit can often land
            # directly on the last collector while early bits use the tree.
            flat, budget = [], 0
            for v in pins:
                if positive(v) and loads[v] == 1:
                    flat.extend(gates[v].args)
                    budget += 1
                else:
                    flat.append(v)
            flat = sorted(set(flat), key=lambda x: (depth[x], x))
            added = {}
            while len(flat) > fanin:
                size = min(fanin, len(flat) - fanin + 1)
                k = fresh + len(added)
                added[k] = fabric.Gate(tuple(flat[:size]))
                depth[k] = arrival(added[k].args)
                flat = sorted([*flat[size:], k], key=lambda x: (depth[x], x))
            if len(added) <= budget and arrival(flat) < arrival(pins):
                fresh += len(added)
                gates.update(added)
                pins = flat
        depth[n] = arrival(pins)
        gates[n] = fabric.Gate(tuple(pins), gate.inv)
    compact_logic._restore_order(c, gates, set(), {})


def _share_phases(c):
    """Use a single local inverter in place of a duplicate wide collector."""
    depth, latest = _deadlines(c, None, early=True)
    loads = Counter(v for gate in c.gates.values() for v in gate.args)
    groups = defaultdict(list)
    for n, gate in c.gates.items():
        if len(gate.args) > 1:
            groups[tuple(sorted(gate.args))].append(n)
    gates, edited = c.gates.copy(), set()

    def priority(n):
        gap = latest[n] - depth[n]
        return gap == 0, gates[n].inv, loads[n], -gap

    for group in groups.values():
        if len(group) < 2:
            continue
        source = max(group, key=priority)
        for n in group:
            if n != source and latest[n] > depth[n]:
                gates[n] = fabric.Gate((source,), gates[n].inv != gates[source].inv)
                edited.add(n)
    compact_logic._restore_order(c, gates, edited, latest)


def cover(g, fanin=6, *, share_arithmetic=False, share_addends=False, share_groups=False):
    """Return a compact-compatible circuit with no extra input or state pins."""
    if type(fanin) is not int or not 2 <= fanin <= 8:
        raise ValueError("cluster mapping requires fanin in [2, 8]")
    base, first, joined = (
        _shared_addends(g, share_groups) if share_addends or share_groups else (g, None, 0)
    )
    raw, before, count = _shared_carries(base, fanin) if share_arithmetic else (base, None, 0)
    work, aliases = _factor(raw, fanin)
    for mapping in (before, first):
        if mapping:
            aliases = {n: aliases[v] for n, v in mapping.items() if v in aliases}
    c = compact_logic.cover(work, fanin)
    c.shared_add_sub_words = count
    c.shared_addend_pairs = joined
    contacts = c.boundary_nodes
    if share_groups:
        _rebalance(c, fanin)
        _share_phases(c)
        compact_logic._share_controls(c, minimum=max(4, fanin))
        live = set(c.sources) | c.gates.keys()
        contacts = {
            n: pins for n, old in contacts.items() if (pins := [p for p in old if p in live])
        }
    c.boundary_nodes = {n: contacts[v] for n, v in aliases.items() if v in contacts}
    if getattr(g, "initial_state", None):
        c.initial_state = g.initial_state.copy()
    return c


def _reference(g):
    """Lower the original signed OR/XOR DAG to RedProof's binary reference."""
    gates = []
    wires = {1: "1", -1: "0"}
    fresh = max(g.nodes)

    def gate(op, *pins):
        nonlocal fresh
        fresh += 1
        gates.append((fresh, op, pins))
        return fresh

    def read(pin):
        if pin not in wires:
            if pin > 0 or -pin not in wires:
                raise ValueError("invalid signed compute reference")
            wires[pin] = gate("NOT", wires[-pin])
        return wires[pin]

    for n, (op, args) in g.nodes.items():
        if op == "IN":
            wires[n] = n
        elif op in ("OR", "XOR") and args:
            value = read(args[0])
            for pin in args[1:]:
                value = gate(op, value, read(pin))
            wires[n] = value
        elif n != 1 or (op, args) != ("TRUE", ()):
            raise ValueError("unsupported compute reference gate")
    return gold.Reference(
        inputs=g.inputs.copy(),
        state=g.state_bits.copy(),
        outputs={k: read(v) for k, v in g.outputs.items()},
        next_state={k: read(v) for k, v in g.next_bits.items()},
        clock=g.clock,
        gates=gates,
        source_digest="",
        tool="MineChip signed compute DAG",
        alias_matches={},
        initial_state=getattr(g, "initial_state", {}).copy(),
    )


def _physical(c, fanin):
    """Encode actual materialized collectors, including ties and both phases."""
    ids, nodes = {}, {}

    def append(key, op, pins=()):
        if key in ids or any(pin not in ids for pin in pins):
            raise ValueError("aliased or unbound mapped collector")
        index = len(nodes) + 1
        nodes[index] = (op, [ids[p] for p in pins])
        ids[key] = index

    for k in c.inputs.values():
        append(k, "IN")
    for k in c.state.values():
        append(k, "STATE")
    for k, value in c.ties.items():
        if value not in (0, 1):
            raise ValueError("invalid mapped tie")
        append(k, "TRUE" if value else "FALSE")
    for k, gate in c.gates.items():
        if not 1 <= len(gate.args) <= fanin:
            raise ValueError("illegal cluster collector fanin")
        append(k, "NAND" if gate.inv else "AND", gate.args)
    next_bits = {name: ids[v] for name, v in c.next.items()}
    for name, enable in getattr(c, "write_enable", {}).items():
        # This is the logical mapper proof. Physical signoff independently
        # derives the enable from voxel-level side locks and one-shots.
        off, kept, written, output = (object() for _ in range(4))
        append(off, "NOT", (enable,))
        append(kept, "AND", (off, c.state[name]))
        append(written, "AND", (enable, c.next[name]))
        append(output, "OR", (kept, written))
        next_bits[name] = ids[output]
    return dict(
        nodes=nodes,
        clock=c.clock,
        inputs={name: ids[v] for name, v in c.inputs.items()},
        state={name: ids[v] for name, v in c.state.items()},
        outputs={name: ids[v] for name, v in c.outputs.items()},
        next=next_bits,
        initial_state=getattr(c, "initial_state", {}).copy(),
    )


def certify(g, c, out, *, fanin=6, replay=False, timeout_ms=120000):
    """Verify every output and D for arbitrary Q, ROM, RAM and other inputs.

    This cut check supplements full-board block extraction and RTL proof.
    A failed or inconclusive result rejects the candidate.
    """
    reference = _reference(g)
    physical = _physical(c, fanin)
    options = dict(top="cluster_compute", timeout_ms=timeout_ms)
    if replay:
        proof = redproof.replay(reference, physical, out, **options)
    else:
        proof = redproof.prove(reference, physical, out, lemmas=True, **options)
    if proof["status"] != "PROVED" or proof["checked_bits"] != len(g.next_bits) + len(g.outputs):
        raise ValueError(f"compute cut not proved: {proof.get('reason', proof['status'])}")
    return proof
