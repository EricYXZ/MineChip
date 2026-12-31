"""Recover word selectors from the physical AND/NAND mesh after macro extraction.

No RTL names, declared bus widths, initialization, workload or ROM contents
are used. Each launch visible to the mesh is a free Boolean. The same data
may appear in multiple words, but an implementation cannot count a shared
driver as reclaimed while another consumer remains.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from functools import lru_cache
from heapq import heappop, heappush
from itertools import permutations, product

from rededa.synth.fabric import Gate
from rededa.synth.word_gate import WIDTH

from .mesh_cut import Network, require


@dataclass(frozen=True)
class Deck:
    net: Network
    handles: dict
    planes: tuple[int, ...]
    edges: dict


def _capture(net, book, electrodes, offset):
    """Resolve stacked Q launches from the actual feedback tap, without signal names."""
    slots = {tuple(p) for p in book["sites"].values()}
    pitch = book.get("register_pitch", 8)
    require(pitch == 6 and len(slots) == len(book["sites"]), "ambiguous physical slot array")
    dx, dz = offset
    taps, sources, receivers = defaultdict(list), defaultdict(list), defaultdict(list)
    for reg in electrodes:
        tap, target = reg.get("feedback", reg.get("q")), reg.get("d")
        if tap is None or target is None:
            continue
        key = tap[0] - dx - 4, tap[2] - dz - 1
        if (key in slots and target[2] == key[1] + dz
                and target[0] - dx - key[0] in (2, 4)):
            taps[key].append((tap[1], target[0] - dx))
    for n in net.free:
        sources[net.positions[n][:2]].append(n)
    for n in net.ports:
        if n in net.gates:
            receivers[net.positions[n][:2]].append(n)
    pairs, enables = {}, {}
    for x, z in sorted(slots):
        require(len(taps[x, z]) == 1, "missing or ambiguous physical feedback tap")
        y, target = taps[x, z][0]
        # A lower-deck read can share the same X/Z as an elevated Q. The
        # Q must rise from the feedback electrode, never descend onto it.
        q = [n for n in sources[x + 4, z] if net.heights[2 * net.rank[n]] > y]
        d = receivers[target, z]
        require(len(q) == len(d) == 1 and not net.rank[d[0]] % 2
                and net.rank[q[0]] + 2 <= net.rank[d[0]], "unbound Q/D phase")
        pairs[x, z] = q[0], d[0], target == x + 4
    data = {d for _, d, _ in pairs.values()}
    for enable in sorted((set(net.ports) & net.gates.keys()) - data):
        u, v = net.positions[enable][:2]
        first = u - 6 - pitch * (WIDTH // 2 - 1)
        for i in range(WIDTH):
            at = first + pitch * i, v - 4
            require(at in pairs and at not in enables and pairs[at][2]
                    and net.rank[pairs[at][1]] == net.rank[enable], "ambiguous WE aperture")
            enables[at] = enable
    require(len(data) == len(slots) and all(g == (p in enables) for p, (_, _, g) in pairs.items()),
            "missing write or data endpoint")
    captures = tuple((q, d, enables.get(p)) for p, (q, d, _) in pairs.items())
    return replace(net, capture=captures).check()


def extract(book, stages, *, electrodes=(), offset=(0, 0)):
    """Use the rank, launch and receiving electrode of each actual cell.

    Storage inside a memory tile, internal register feedback, the analog ROM
    array and its ADC are absent from this post-mapping mesh interface. Only
    the ordinary interconnect on the two sides can enter the candidate set.
    """
    require(book["format"] == "weave/channel-1" and book["mesh"]["format"] == "weave/mesh-2",
            "missing native physical mesh")
    ys = [row["y"] for row in stages]
    require(all(q > p and (q - p) % 4 == 0 for p, q in zip(ys, ys[1:])),
            "unequal mesh voltage phase")
    planes = tuple(ys[(k + 1) // 2] - 2 * (k % 2) for k in range(2 * len(ys) - 1))
    poses = {}
    for d, cell, lane, launch, sign in book["keys"]:
        require(0 <= d < len(ys) and (d, cell) not in poses and sign in (-1, 0, 1),
                "invalid physical cell")
        x, z = (lane, launch) if d % 2 else (launch, lane)
        u, v = (lane, launch - sign) if d % 2 else (launch - sign, lane)
        poses[d, cell] = (d, 2 * x, 2 * z, 2 * u, 2 * v)
    require(len({v[:3] for v in poses.values()}) == len(poses), "duplicate launch electrode")
    # Structural tie breaks are entirely geometric. Gate ordinals in the
    # serialized netlist are used only to join the endpoint references.
    handles = {key: i for i, key in enumerate(sorted(poses, key=poses.__getitem__), 1)}
    rank = {n: poses[k][0] for k, n in handles.items()}
    xy = {n: poses[k][1:] for k, n in handles.items()}
    args, edges = defaultdict(list), {}
    for d, src, t, dst, x, h, z, moves in book["mesh"]["paths"]:
        a, b = handles[d, src], handles[t, dst]
        require((a, b) not in edges and d < t and (x, z) == xy[a][:2] and h == 2 * d
                and moves.count("U") == 2 * (t - d) - 1, "invalid physical branch")
        args[b].append(a)
        edges[a, b] = moves
    gates = {k: Gate(tuple(sorted(args[k])), xy[k][:2] != xy[k][2:]) for k in rank if k in args}
    free = tuple(k for k in rank if k not in gates)
    driven = {a for a, _ in edges}
    out = tuple(k for k in rank if k not in driven)
    require(all(xy[k][:2] == xy[k][2:] for k in free), "inverted unbound launch")
    net = Network(free, gates, out, rank, xy, planes).check()
    if book.get("sites"):
        # A real state slot must expose its exact Q, D and, where present,
        # shared write terminal. Do not infer this from data signal names.
        net = _capture(net, book, electrodes, offset)
    return Deck(net, handles, planes, edges)


@dataclass(frozen=True, order=True)
class Choice:
    root: int
    select: int
    low: int
    high: int
    gates: tuple[int, ...]


@lru_cache(maxsize=1)
def _mux_tables():
    # Bits of a table are ordered by independent values of the three inputs.
    result = {}
    values = tuple(sum(((x >> i) & 1) << x for x in range(8)) for i in range(3))
    for s, a, b in permutations(range(3)):
        for neg_a, neg_b in product((False, True), repeat=2):
            first = values[a] ^ (255 if neg_a else 0)
            last = values[b] ^ (255 if neg_b else 0)
            table = (first & ~values[s]) | (last & values[s])
            result[table] = (s, a, b, neg_a, neg_b)
    return result


def _truth(net, root, leaves):
    values = dict(zip(leaves, (0xAA, 0xCC, 0xF0), strict=True))
    cone = set()

    def read(n):
        if n not in values:
            gate = net.gates[n]
            cone.add(n)
            value = 255
            for q in gate.args:
                value &= read(q)
            values[n] = value ^ (255 if gate.inv else 0)
        return values[n]

    return read(root), tuple(sorted(cone))


def discover(net, *, frontier=5, budget=80, depth=6):
    """Allow an intermediate four-leaf frontier containing both polarities.

    The search is bounded. Each returned three-leaf cofactor is exhaustive.
    The resulting bound is explicitly conditional on this discovered set.
    """
    require(3 <= frontier <= 8 and 1 <= budget <= 512 and 1 <= depth <= 12,
            "invalid MUX cut budget")
    choices, stats = {}, Counter()
    for root, gate in net.gates.items():
        heap, seen, found = [], set(), set()

        def offer(nodes, steps):
            cut = tuple(sorted(nodes))
            if len(cut) <= frontier and cut not in seen:
                seen.add(cut)
                heappush(heap, (steps + len(cut), steps, cut))

        offer(gate.args, 0)
        for _ in range(budget):
            if not heap:
                break
            _, steps, cut = heappop(heap)
            stats["visited"] += 1
            if len(cut) == 3:
                table, owned = _truth(net, root, cut)
                stats["three_input_tables"] += 1
                if table in _mux_tables():
                    s, a, b, na, nb = _mux_tables()[table]
                    entry = Choice(root, cut[s], -cut[a] if na else cut[a],
                                   -cut[b] if nb else cut[b], owned)
                    found.add(entry)
            if steps < depth:
                for n in cut:
                    if n in net.gates:
                        offer((set(cut) - {n}).union(net.gates[n].args), steps + 1)
        stats["bounded_roots"] += bool(heap)
        if found:
            choices[root] = tuple(sorted(found))
            stats["roots"] += 1
            stats["cuts"] += len(found)
    return choices, dict(stats)


def exhaustive(net):
    """Enumerate every feasible three-signal cut of the actual acyclic deck.

    Include the trivial cut of each child to allow its output as a frontier.
    Every cut of a parent is a union of cuts of all children. A partial union
    with over three leaves can never shrink when the next child is added.
    No depth, intermediate expansion, fan-out or search-count limit applies.
    Redundant leaves in reconvergent cuts cannot pass a three-essential-input
    MUX table, since evaluation stops on the *same* frontier at every use.
    """
    families = {n: (frozenset((n,)),) for n in net.free}
    choices = {}
    stats = Counter(roots=0, cuts=0, three_input_tables=0)
    for root, gate in net.gates.items():
        cuts = {frozenset()}
        for p in sorted(gate.args, key=lambda n: (len(families[n]), n)):
            expanded = set()
            for partial in cuts:
                for child in families[p]:
                    join = partial | child
                    if len(join) <= 3:
                        expanded.add(join)
            cuts = expanded
            if not cuts:
                break
        stats["gates"] += 1
        stats["feasible_nontrivial"] += len(cuts)
        stats["largest_family"] = max(stats["largest_family"], len(cuts))
        found = set()
        for leaves in cuts:
            if len(leaves) != 3:
                continue
            stats["three_input_tables"] += 1
            cut = tuple(sorted(leaves))
            table, interior = _truth(net, root, cut)
            if table not in _mux_tables():
                continue
            s, a, b, na, nb = _mux_tables()[table]
            found.add(Choice(root, cut[s], -cut[a] if na else cut[a],
                             -cut[b] if nb else cut[b], interior))
        families[root] = (*cuts, frozenset((root,)))
        if found:
            choices[root] = tuple(sorted(found))
            stats["roots"] += 1
            stats["cuts"] += len(found)
    require(stats["gates"] == len(net.gates), "incomplete cut catalogue")
    return choices, dict(stats, scope="all feasible three-essential-input AND/NAND mesh cuts")


def verify_choice(net, entry):
    """Re-evaluate a scalar candidate with scalar assignments, not bit tables."""
    boundary = (entry.select, abs(entry.low), abs(entry.high))
    require(len(set(boundary)) == 3 and entry.select > 0 and entry.root in net.gates,
            "degenerate or aliased MUX")
    actual = set()
    for inputs in product((0, 1), repeat=3):
        values = dict(zip(boundary, inputs, strict=True))

        def evaluate(n):
            if n not in values:
                require(n in net.gates, "MUX omitted a free input")
                g = net.gates[n]
                actual.add(n)
                args = tuple(evaluate(p) for p in g.args)
                values[n] = int(all(args)) ^ int(g.inv)
            return values[n]

        ref = evaluate(entry.root)
        chosen = entry.high if inputs[0] else entry.low
        require(ref == values[abs(chosen)] ^ int(chosen < 0), "three-input MUX counterexample")
    require(tuple(sorted(actual)) == entry.gates, "unverified interior gate or side driver")


def paths(expression):
    """Yield original cut witnesses in the scalar network, including nested arms."""
    if isinstance(expression, int):
        return
    op, low, high = expression
    yield op
    yield from paths(low)
    yield from paths(high)


def leaves(expression):
    if isinstance(expression, int):
        yield expression
    else:
        yield from leaves(expression[1])
        yield from leaves(expression[2])


def _same_control(net, n):
    sign = 1
    while n in net.gates and len(net.gates[n].args) == 1:
        g = net.gates[n]
        n = g.args[0]
        sign *= -1 if g.inv else 1
    return sign * n


def _signature(net, expr):
    if isinstance(expr, int):
        return ()
    return (abs(_same_control(net, expr[0].select)), _signature(net, expr[1]),
            _signature(net, expr[2]))


def _project(net, cut, chosen, depth, phase=1):
    arms = []
    for n in (cut.low, cut.high):
        sign = phase * (-1 if n < 0 else 1)
        if depth > 1 and abs(n) in chosen:
            arms.append(_project(net, chosen[abs(n)], chosen, depth - 1, sign))
        else:
            arms.append(sign * abs(n))
    if _same_control(net, cut.select) < 0:
        arms.reverse()
    return cut, *arms


@dataclass(frozen=True)
class Island:
    words: tuple
    controls: tuple
    roots: tuple
    gates: tuple
    removed: tuple
    retained: tuple
    operands: tuple
    depth: int
    operations: int


def _cone(net, uses, words):
    roots = tuple(e[0].root for e in words)
    gates = {n for e in words for op in paths(e) for n in op.gates}
    frontier = {abs(q) for e in words for q in leaves(e)}
    controls = {abs(_same_control(net, op.select)) for e in words for op in paths(e)}
    if gates.intersection(frontier | controls):
        return None
    # Retain the full fan-in of any interior node that has a real consumer
    # outside the island. Its signal must stay independently observable.
    keep = {v for v in gates - set(roots)
            if v in net.ports or any(k not in gates for k in uses[v])}
    todo = list(keep)
    while todo:
        for n in net.gates[todo.pop()].args:
            if n in gates and n not in keep:
                keep.add(n)
                todo.append(n)
    if keep.intersection(roots):
        return None
    return tuple(sorted(gates)), tuple(sorted(gates - keep)), tuple(sorted(keep))


def _levels(expr):
    return 0 if isinstance(expr, int) else 1 + max(_levels(expr[1]), _levels(expr[2]))


def pack(net, choices, *, depth=4):
    """Find full nibble groups by a shared selector tree, never by signal name.

    Include one-level alternatives explicitly, so an unprofitable isolated
    selector cannot masquerade as an amortized multi-level island.
    """
    require(1 <= depth <= 6, "invalid island depth")
    uses = net.uses()
    frequency = Counter(abs(_same_control(net, q.select))
                        for variants in choices.values() for q in variants)

    def key(c):
        return (-frequency[abs(_same_control(net, c.select))], len(c.gates), c)

    lead = {k: min(v, key=key) for k, v in choices.items()}
    stats = Counter()
    grouped = defaultdict(dict)
    for root, variants in choices.items():
        for cut in variants:
            for d in range(1, depth + 1):
                expr = _project(net, cut, lead, d)
                signature = _signature(net, expr)
                group = grouped[signature]
                if root not in group or key(cut) < key(group[root][0]):
                    group[root] = expr
    found = []
    for signature, expressions in sorted(grouped.items()):
        stats["shapes"] += 1
        if len(expressions) < 4:
            stats["too_narrow"] += 1
            continue
        # Deterministic greedy spatial packing. Single-bit and odd tails
        # remain in their original physical domain.
        rest = set(expressions)
        while len(rest) >= 4:
            head = min(rest, key=lambda n: (net.rank[n], net.positions[n], n))
            x, z = net.positions[head][:2]

            def near(n):
                u, v = net.positions[n][:2]
                dh = abs(net.heights[2 * net.rank[n]] - net.heights[2 * net.rank[head]])
                return (abs(x - u) + abs(z - v) + dh, net.positions[n], n)

            ids = tuple(sorted(rest, key=near)[:4])
            words = tuple(expressions[n] for n in ids)
            region = _cone(net, uses, words)
            if region is None:
                stats["live_overlap"] += 1
                rest.remove(head)
                continue
            rest.difference_update(ids)
            gates, removed, retained = region
            ops = tuple(paths(words[0]))
            controls = tuple(abs(_same_control(net, op.select)) for op in ops)
            operands = tuple(zip(*(tuple(leaves(e)) for e in words), strict=True))
            island = Island(words, controls, ids, gates, removed, retained, operands,
                            _levels(words[0]), len(ops))
            stats["single" if island.depth == 1 else "multilevel"] += 1
            found.append(island)
        stats["ungrouped_roots"] += len(rest)
    return found, dict(stats)
