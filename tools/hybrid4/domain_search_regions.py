"""Discover complete, sign-preserving nibble cuts and connected alternatives.

The search never reads HDL spellings. Four-bit significance follows either
an actual carry chain or an explicitly chosen bijection between row cells
and their read and write data wires. A single-bit escape incurs the whole
receiver cost. Nonaligned words are unpacked before being repacked.
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from itertools import chain, combinations

from tools.weave3_micro.meter import require

from . import domain_search_graph as dg


@dataclass(frozen=True)
class Atom:
    kind: str
    inputs: tuple
    outputs: tuple
    controls: tuple
    gates: frozenset
    storage: tuple = ()
    carry_out: int | None = None
    anchor: int | None = None


def quartets(bits):
    return tuple(tuple(bits[i : i + 4]) for i in range(0, len(bits) - 3, 4))


def _branches(g, x):
    """Positive select, true arm, false arm. Include scalar AND/OR masks."""
    kind, args = g.nodes.get(abs(x), (None, ()))
    choices = g.select(x)
    if choices:
        return tuple((s, a, b) for s, a, b in choices if s > 0)
    if kind not in ("AND", "OR"):
        return ()
    choices = []
    for p, data in (args, args[::-1]):
        a, b = (data, -1) if kind == "AND" else (1, data)
        if x < 0:
            a, b = -a, -b
        choices.append((p, a, b) if p > 0 else (-p, b, a))
    return tuple(choices)


def _gate(g, word):
    if len({abs(v) for v in word}) != 4:
        return ()
    rows = [dict((s, (a, b)) for s, a, b in _branches(g, v)) for v in word]
    controls = set.intersection(*(set(r) for r in rows))
    result = []
    for selector in sorted(controls):
        a, b = zip(*(r[selector] for r in rows), strict=True)
        arms = (tuple(a), tuple(b))
        if any(all(abs(v) == 1 for v in z) and len(set(z)) == 1 for z in arms):
            kind = "mask"
        else:
            kind = "mux"
        covered = frozenset(p for v in word for p in g.select_gates(v))
        result.append(Atom(kind, arms, (tuple(word),), (selector,), covered))
    return tuple(result)


def _forward(g, word):
    """Only unambiguous, same-polarity observations of all four lane bits."""
    matches = []
    for bit in word:
        row = defaultdict(list)
        for role, target, _ in g.fan(bit):
            if role != "gate":
                continue
            for sel, a, b in _branches(g, target):
                for i, v in enumerate((a, b)):
                    if v == bit:
                        row[sel, i].append(target)
        matches.append(row)
    for key in sorted(set.intersection(*(set(m) for m in matches))):
        if any(len(m[key]) != 1 for m in matches):
            continue
        dest = tuple(m[key][0] for m in matches)
        for candidate in _gate(g, dest):
            if candidate.controls == (key[0],) and candidate.inputs[key[1]] == word:
                yield candidate


def _layout(g, store, runs):
    """Pack a common nibble order across every row, port and the write bus."""
    views = [store.data, *(p.roots for p in store.ports)]
    if len(store.rows) == 1:
        views.append(store.rows[0])

    # Respect a genuine per-byte hold even if the source relation orders
    # the four-bit operands differently. Do not infer bytes by wire ID.
    def domain(bit):
        choices = []
        for _, h, l in g.select(store.data[bit]):
            for port in store.ports:
                if l == port.roots[bit]:
                    choices.append(
                        (
                            "direct",
                            tuple(sorted(s for s, _, v in g.select(store.data[bit]) if v == l)),
                        )
                    )
                for m, _, previous in g.select(l):
                    if previous == port.roots[bit]:
                        choices.append(("nested", (m,)))
        return tuple(sorted(choices))

    colors = [domain(j) for j in range(store.width)]
    preferred = []
    for bitpath in runs:
        for vector in (bitpath.a, bitpath.b, bitpath.sum):
            for word in quartets(vector):
                for side in views:
                    if len(set(word)) == 4 and all(side.count(v) == 1 for v in word):
                        indices = tuple(side.index(v) for v in word)
                        if len({colors[j] for j in indices}) == 1:
                            preferred.append(indices)
    used = set()
    chosen = []
    for indices in preferred:
        if not used.intersection(indices):
            chosen.extend(indices)
            used.update(indices)
    # The row correspondence is invariant under any permutation applied to
    # both sides. Prefer shared-selector cones over unrelated write functions.
    groups = defaultdict(list)
    for j, v in enumerate(store.data):
        if j not in used:
            groups[colors[j], tuple(sorted(s for s, _, _ in _branches(g, v)))].append(j)
    remainder = []
    for _, positions in sorted(groups.items()):
        stop = len(positions) // 4 * 4
        chosen.extend(positions[:stop])
        remainder.extend(positions[stop:])
    chosen.extend(remainder)
    require(sorted(chosen) == list(range(store.width)), "nonbijective column packing")
    return tuple(chosen)


def _cofactor(g, p, condition):
    """Substitute condition=false through exact mux and unary aliases only."""
    seen = set()
    while p not in seen:
        if p == condition or p == -condition:
            return -1 if p == condition else 1
        seen.add(p)
        held = [low for sel, _, low in g.select(p) if sel == condition]
        if len(held) != 1:
            break
        p = held[0]
    return p


def _same_selected_rows(g, w, r, condition=None):
    if not w or not r or r["common"] or len(w["codes"]) != len(r["codes"]):
        return False

    def signature(plan, code):
        values = []
        for bit, x in enumerate(plan["address"]):
            v = x if code >> bit & 1 else -x
            values.append(_cofactor(g, v, condition) if condition is not None else v)
        return tuple(sorted(values))

    return all(
        signature(w, a) == signature(r, b) for a, b in zip(w["codes"], r["codes"], strict=True)
    )


def write_masks(g, store, order):
    """Prove when feeding a selected read back to D can become a local WE."""
    writes = dg.cubes(g, store.enables)
    found = []
    for port_index, port in enumerate(store.ports):
        read = dg.cubes(g, port.controls)
        same = _same_selected_rows(g, writes, read)
        for lane, indices in enumerate(quartets(order)):
            matches = []
            for bit in indices:
                prior = port.roots[bit]
                candidates = {}
                for sig, high, low in g.select(store.data[bit]):
                    if low == prior and same:
                        candidates[None, sig] = (high,)
                    for m, d, old in g.select(low):
                        if old == prior and _same_selected_rows(g, writes, read, sig):
                            candidates[sig, m] = (high, d)
                matches.append(candidates)
            common = set.intersection(*(set(entry) for entry in matches))
            if len(common) == 1:
                override, mask = next(iter(common))
                found.append(
                    dict(
                        lane=lane,
                        read_port=port_index,
                        mask=mask,
                        override=override,
                        columns=indices,
                        payloads=tuple(zip(*(row[override, mask] for row in matches), strict=True)),
                        scope="conditional-row-identity"
                        if override is not None
                        else "row-identity",
                    )
                )
    return tuple(found)


def _storage(g, store, runs, index):
    order = _layout(g, store, runs)
    columns = order[: len(order) // 4 * 4]

    def words(bits):
        return quartets(tuple(bits[j] for j in columns))

    q = tuple(chain.from_iterable(words(row) for row in store.rows))
    ins = words(store.data)
    held = {p for row in store.holds for j in columns for p in row[j]}
    reads = tuple(w for port in store.ports for w in words(port.roots))
    selected = {p for port in store.ports for j in columns for p in port.columns[j]}
    kind = "register" if store.depth == 1 else "array"
    controls = (
        *store.enables,
        *(s for row in store.qualifiers for s in row if s not in store.enables),
        *(s for port in store.ports for s in port.controls),
    )
    anchor = Atom(kind, ins, reads, tuple(controls), frozenset(held | selected), q, anchor=index)
    write = dg.cubes(g, store.enables) if store.depth > 1 else None
    ports = []
    for port in store.ports:
        decoded = dg.cubes(g, port.controls)
        ports.append(
            dict(
                decode=decoded,
                unknown_defaults=sum(abs(d) in g.unknown for d in port.defaults),
                missing_masked=dg.masked_missing(g, port, decoded),
                same_write_address=_same_selected_rows(g, write, decoded),
            )
        )
    return anchor, dict(
        kind=kind,
        width=store.width,
        depth=store.depth,
        columns=columns,
        tail_columns=order[len(columns) :],
        physical_q_bits=sum(map(len, q)),
        nonzero_initial_bits=sum(g.initial[v] for word in q for v in word),
        write_decode=write,
        write_qualifiers=store.qualifiers,
        read_ports=ports,
        read_selectors=len(selected),
        hold_muxes=len(held),
        write_masks=write_masks(g, store, order) if store.depth > 1 else (),
    )


def _paired(g, runs, atoms, entries, offset):
    """Join alternate complete modulo sums only through the same real selector."""
    for i, plus in enumerate(runs):
        if plus.mode != "add" or len(plus.sum) % 4:
            continue
        for j, minus in enumerate(runs):
            if (
                minus.mode != "subtract"
                or plus.a != minus.a
                or plus.b != tuple(-v for v in minus.b)
            ):
                continue
            incident = []
            for pos, neg in zip(plus.sum, minus.sum, strict=True):
                candidates = defaultdict(set)
                for role, gate, _ in g.fan(pos):
                    if role == "gate":
                        for select, yes, no in g.select(gate):
                            if (yes, no) == (neg, pos):
                                candidates[select].add(gate)
                incident.append(candidates)
            common = set.intersection(*(set(options) for options in incident))
            for selector in sorted(common):
                if any(len(c[selector]) != 1 for c in incident):
                    continue
                outputs = tuple(next(iter(c[selector])) for c in incident)
                if len(set(outputs)) != len(outputs):
                    continue
                owned = {*atoms[offset + i].gates, *atoms[offset + j].gates}
                for p in outputs:
                    owned.update(g.select_gates(p))
                exposed = {
                    p
                    for p in owned - set(outputs)
                    if any(role != "gate" or target not in owned for role, target, _ in g.fan(p))
                }
                # Any visible internal XOR or carry remains in the original
                # binary domain, together with its transitive prerequisites.
                retained = set()
                stack = list(exposed)
                while stack:
                    p = stack.pop()
                    if p in retained or p not in owned:
                        continue
                    retained.add(p)
                    stack.extend(abs(v) for v in g.nodes[p][1])
                require(not retained.intersection(outputs), "cyclic operator packing")
                atoms.append(
                    Atom(
                        "addsub",
                        (*quartets(plus.a), *quartets(plus.b)),
                        quartets(outputs),
                        (selector,),
                        frozenset(owned - retained),
                        anchor=len(atoms),
                    )
                )
                entries.append(
                    dict(
                        kind="addsub",
                        mode="shared-add-subtract",
                        width=len(outputs),
                        packed=len(outputs),
                        tail=0,
                        partners=[offset + i, offset + j],
                        selector=selector,
                        retained_binary_gates=tuple(sorted(retained)),
                        retained_kinds=dict(Counter(g.nodes[p][0] for p in retained)),
                        internal_escapes=tuple(sorted(exposed)),
                        retained_carries=len(
                            retained.intersection((*plus.carries, *minus.carries))
                        ),
                    )
                )


def anchors(g):
    runs = dg.carry_runs(g)
    atoms = []
    entries = []
    for store in dg.storage(g):
        atom, details = _storage(g, store, runs, len(atoms))
        atoms.append(atom)
        entries.append(details)
    offset = len(atoms)
    for run in runs:
        useful = len(run.sum) // 4 * 4
        carry = run.carries[useful - 1] if len(run.carries) >= useful else None
        gates = {abs(v) for seq in (run.sum, run.propagated, run.carries) for v in seq[:useful]}
        atom = Atom(
            "carry",
            (*quartets(run.a), *quartets(run.b)),
            quartets(run.sum),
            (run.cin,),
            frozenset(gates),
            carry_out=carry,
            anchor=len(atoms),
        )
        atoms.append(atom)
        entries.append(
            dict(
                kind="carry",
                width=len(run.sum),
                mode=run.mode,
                packed=useful,
                tail=len(run.sum) - useful,
                carry_in=run.cin,
                carry_out=carry,
            )
        )
    _paired(g, runs, atoms, entries, offset)
    return atoms, entries


def _boolean(g, word):
    signatures = [g.nodes.get(abs(v), (None, ())) for v in word]
    ops = {op for op, _ in signatures}
    if len(ops) != 1 or not ops <= {"AND", "OR", "XOR"} or len(set(map(abs, word))) != 4:
        return None
    # Bitwise gates remain real binary islands. Connectivity may cross this
    # island, but the adjacent DAC and ADC cannot be cancelled by the search.
    a, b = zip(*(args for _, args in signatures), strict=True)
    return Atom(
        "binary-" + next(iter(ops)).lower(),
        (tuple(a), tuple(b)),
        (tuple(word),),
        (),
        frozenset(map(abs, word)),
    )


def discover(g, *, depth=3):
    """Search outward from storage and arithmetic words and detached selectors."""
    require(type(depth) is int and 0 <= depth <= 5, "invalid local search depth")
    atoms, details = anchors(g)
    reserved = set().union(*(a.gates for a in atoms))
    seen = set(atoms)
    queue = deque((w, 0) for a in atoms for w in (*a.inputs, *a.outputs, *a.storage))
    visited = set()

    def enqueue(candidate, level):
        if candidate in seen or candidate.gates & reserved:
            return
        seen.add(candidate)
        atoms.append(candidate)
        for w in (*candidate.inputs, *candidate.outputs):
            queue.append((w, level + 1))

    def expand():
        while queue:
            word, level = queue.popleft()
            if level >= depth or word in visited:
                continue
            visited.add(word)
            upstream = _gate(g, word)
            for found in upstream:
                enqueue(found, level)
            if not upstream:
                boolean = _boolean(g, word)
                if boolean:
                    enqueue(boolean, level)
            for found in _forward(g, word):
                enqueue(found, level)

    expand()
    offered = set().union(*(a.gates for a in atoms))
    lanes = defaultdict(list)
    for p, (kind, (a, b, *rest)) in g.nodes.items():
        if kind == "MUX" and p not in offered:
            lanes[abs(rest[0])].append(p)
    for group in lanes.values():
        for word in quartets(group):
            for found in _gate(g, word):
                enqueue(found, 0)
    expand()
    return atoms, details


def links(atoms):
    producers = defaultdict(list)
    for i, a in enumerate(atoms):
        for word in (*a.outputs, *a.storage):
            producers[word].append(i)
    edges = defaultdict(set)
    for i, a in enumerate(atoms):
        for word in a.inputs:
            for j in producers[word]:
                if i != j and not a.gates & atoms[j].gates:
                    edges[j].add(i)
    return edges


def _compatible(atoms, indices):
    seen = set()
    for i in indices:
        if seen & atoms[i].gates:
            return False
        seen.update(atoms[i].gates)
    return True


def alternatives(atoms, *, depth=3):
    """Singles, neighbours and all aligned lane paths between nearby anchors."""
    graph = links(atoms)
    proposed = set()
    controls = defaultdict(set)
    for i, a in enumerate(atoms):
        if a.kind in ("mux", "mask"):
            controls[a.controls].add(i)
        if not a.kind.startswith("binary-"):
            proposed.add((i,))
        for downstream in graph[i]:
            proposed.add(tuple(sorted((i, downstream))))
    for selected in controls.values():
        if len(selected) > 1 and _compatible(atoms, selected):
            proposed.add(tuple(sorted(selected)))
    adjacent = defaultdict(list)
    for root, anchor in enumerate(atoms):
        if anchor.anchor is None:
            continue
        # Collect full parallel paths, not just the first critical bit.
        paths = defaultdict(set)
        queue = deque([(root, (root,))])
        while queue:
            source, walk = queue.popleft()
            for dest in sorted(graph[source]):
                if dest in walk:
                    continue
                result = (*walk, dest)
                if not _compatible(atoms, result):
                    continue
                if atoms[dest].anchor is not None:
                    paths[dest].update(result)
                    proposed.add(tuple(sorted(result)))
                elif len(result) < depth + 2:
                    queue.append((dest, result))
        for sink, included in paths.items():
            if _compatible(atoms, included):
                proposed.add(tuple(sorted(included)))
                adjacent[root].append(included)
                adjacent[sink].append(included)
    if depth >= 2:
        # A read, its consumer and the next destination can share a converter.
        # Keep the pairwise witnesses as well as the composed local region.
        for branches in adjacent.values():
            for left, right in combinations(branches, 2):
                included = left | right
                if _compatible(atoms, included):
                    proposed.add(tuple(sorted(included)))
    # Upstream selector fans can be useful even with no neighbouring anchor.
    groups = defaultdict(set)
    for i, a in enumerate(atoms):
        if a.kind not in ("mux", "mask"):
            continue
        for j in graph[i]:
            if atoms[j].anchor is not None:
                groups[j, a.controls].update((i, j))
        for j in graph:
            if atoms[j].anchor is not None and i in graph[j]:
                groups[j, a.controls].update((i, j))
    for members in groups.values():
        if _compatible(atoms, members):
            proposed.add(tuple(sorted(members)))
    return sorted(proposed, key=lambda r: (len(r), r))


def boundary(g, chosen):
    """Account for every real four-bit crossing and hidden one-bit escape."""
    selected = [a for a in chosen if not a.kind.startswith("binary-")]
    gates = set().union(*(a.gates for a in selected))
    require(
        len(gates) == sum(len(a.gates) for a in selected), "overlap between selected operations"
    )
    produced = {w for a in selected for w in (*a.outputs, *a.storage)}
    state = {w for a in selected for w in a.storage}
    cuts = set(chain.from_iterable(state))
    carries = {a.carry_out for a in selected if a.carry_out is not None}
    dc = set()
    constants = set()
    scalar = set()
    internal = Counter()
    intercomponent = set()
    for atom in selected:
        scalar.update(abs(x) for x in atom.controls)
        for word in atom.inputs:
            require(len(word) == 4, "partial input was promoted as a nibble")
            if word in produced:
                internal[word] += 1
                if any(
                    x is not atom and (word in x.outputs or word in x.storage) for x in selected
                ):
                    intercomponent.add(word)
            elif len(set(word)) == 1:
                scalar.add(abs(word[0]))
            elif all(abs(v) == 1 for v in word):
                constants.add(word)
            else:
                dc.add(word)
    binary = scalar | {abs(v) for w in dc for v in w}

    def escapes(p):
        if p in binary:
            return True
        return any(
            role == "out"
            or (role == "D" and target not in cuts)
            or (role == "gate" and target not in gates)
            for role, target, _ in g.fan(p)
        )

    ac = {word for word in produced if any(escapes(abs(v)) for v in word)}
    mapped = {abs(v) for w in produced for v in w}
    hidden = {p for p in gates - mapped - carries if escapes(p)}
    return dict(
        adc=tuple(sorted(ac)),
        dac=tuple(sorted(dc)),
        q_monitor_only=tuple(sorted(state - ac)),
        fixed=tuple(sorted(constants)),
        internal=tuple(sorted(internal)),
        internal_uses=sum(internal.values()),
        across_components=tuple(sorted(intercomponent)),
        binary_islands=[a.kind for a in chosen if a.kind.startswith("binary-")],
        unexported_bits=tuple(sorted(hidden)),
        typed_q_nibbles=len(state),
        simultaneous_bit_controls=len(scalar - {1}),
    )
