"""Isolated multi-terminal placement experiments for the native XYZ router.

A launch and its entire collector footprint form one indivisible slot.
Exchanges use slots of identical rank and polarity. Consequently no obstacle,
fixed pin, escape direction, clock opening, or set of occupied sites changes.
The wires do change: all results still go through normal negotiation, replay
validation and physical extraction. Placement estimates are never reported
as routed lengths.
"""

from __future__ import annotations

from collections import defaultdict
from contextlib import ExitStack, contextmanager
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
from unittest.mock import patch

from rededa.pnr import mesh_detail, mesh_route
from rededa.synth.packing import Span


def _l1(a, b):
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def _span(points):
    xs, zs = zip(*points, strict=True)
    return max(xs) - min(xs) + max(zs) - min(zs)


@lru_cache(maxsize=32768)
def _tree(points):
    """Twice a rectilinear length estimate, in placement grid cells.

    Half-perimeter is exact for at most three points. For small larger trees
    bracket it by an actual rectilinear spanning tree. For larger stars keep
    a linear-time bound. No individual source-to-load path is charged twice.
    """
    if len(points) < 2:
        return 0
    if len(points) == 2:
        return 2 * _l1(*points)
    box = _span(points)
    if len(points) == 3 or len(points) > 10:
        return 2 * box
    pending = {p: _l1(points[0], p) for p in points[1:]}
    length = 0
    while pending:
        p = min(pending, key=lambda q: (pending[q], q))
        length += pending.pop(p)
        for q in pending:
            pending[q] = min(pending[q], _l1(p, q))
    return box + length


class Forest:
    """Partition every logical arc by its physical sharing privilege.

    A single-load source may join its destination's negative-phase tree.
    Other loads belong to the corresponding launch tree until the terminal.
    """

    def __init__(self, pack):
        self.pack = pack
        self.trees = []
        self.uses = defaultdict(list)
        groups = defaultdict(list)
        for sink in pack.keys:
            for source in pack.sources[sink]:
                reverse = len(pack.sinks[source]) == 1 and len(pack.sources[sink]) > 1
                owner = sink if reverse else source
                groups[owner, reverse].append(source if reverse else sink)
        for (root, reverse), leaves in groups.items():
            index = len(self.trees)
            self.trees.append((root, reverse, tuple(leaves)))
            for key in (root, *leaves):
                self.uses[key].append(index)
        if sum(len(row[2]) for row in self.trees) != sum(
            len(pack.sources[k]) for k in pack.keys
        ):
            raise ValueError("incomplete physical tree ownership")

    def estimate(self, sites, index, moves):
        root, reverse, leaves = self.trees[index]
        origin, branch = (sites.pin, sites.out) if reverse else (sites.out, sites.pin)
        here = origin[moves.get(root, root)]
        there = tuple(branch[moves.get(k, k)] for k in leaves)
        pairs = sum(_l1(here, p) for p in there)
        shallow = sum(
            _l1(here, p)
            for k, p in zip(leaves, there, strict=True)
            if abs(root[0] - k[0]) == 1
        )
        turns = sum(here[0] != x and here[1] != z for x, z in there)
        length2 = _tree(tuple(sorted({here, *there})))
        # Multi-terminal wire length dominates. Shallow flights have less
        # routing freedom, and a diagonal projection needs at least one turn.
        return 4 * length2 + pairs + 2 * shallow + turns, length2, pairs, shallow, turns

    def terms(self, sites, key):
        """Separable local bounds with one term per real electrical tree."""
        terms = []

        def box(points, weight, receive):
            xs, zs = zip(*points, strict=True)
            terms.append(((min(xs), max(xs)), (min(zs), max(zs)), weight, receive))

        for index in self.uses[key]:
            root, reverse, leaves = self.trees[index]
            anchor, branch = (sites.pin, sites.out) if reverse else (sites.out, sites.pin)
            receive = reverse if key == root else not reverse
            ends = [branch[v] for v in leaves if v != key]
            if key != root:
                ends.append(anchor[root])
            box(ends, 1.75, receive)
            for v in (leaves if key == root else (root,)):
                point = branch[v] if key == root else anchor[v]
                depth = abs(key[0] - v[0])
                box([point], (.66 if depth == 1 else .28) / len(leaves) ** .25, receive)
        return terms


def _compatible(pack, key):
    return key[0], abs(pack.spans[key].step)


def _movable(pack):
    return [
        k for k in pack.keys
        if k not in pack.fixed and k not in pack.left and pack.sources[k] and pack.sinks[k]
    ]


def _chain(pack, keys, pair, limit):
    """Extend only through unambiguous private siblings in the physical DAG."""
    pairs = [pair]
    used = set(pair)
    i = 0
    while i < len(pairs) and len(pairs) < limit:
        u, v = pairs[i]
        i += 1
        for neighbors, inverse in ((pack.sources, pack.sinks), (pack.sinks, pack.sources)):
            if len(pairs) >= limit:
                break
            a, b = neighbors[u], neighbors[v]
            left = [k for k in a if k not in b and k in keys and len(inverse[k]) == 1]
            right = [k for k in b if k not in a and k in keys and len(inverse[k]) == 1]
            if len(left) != 1 or len(right) != 1:
                continue
            x, y = left[0], right[0]
            if x in used or y in used or _compatible(pack, x) != _compatible(pack, y):
                continue
            pairs.append((x, y))
            used.update((x, y))
    return pairs


def _pairs(sites, keys, width):
    """Seek nearby slots, projected peer medians and shared, unequal fan-in."""
    pack = sites.pack
    classes = defaultdict(list)
    bins = defaultdict(list)
    for k in keys:
        slot = _compatible(pack, k)
        classes[slot].append(k)
        x, z = sites.out[k]
        bins[slot, x // 4, z // 4].append(k)
    seen = set()
    for k in keys:
        slot = _compatible(pack, k)
        nearby = classes[slot]
        if len(nearby) <= width + 1:
            choices = nearby
        else:
            ends = [sites.out[q] for q in pack.sources[k]]
            ends.extend(sites.pin[q] for q in pack.sinks[k])
            median = tuple(sorted(p[j] for p in ends)[len(ends) // 2] for j in (0, 1))
            choices = []
            for point in (sites.out[k], median):
                x, z = point[0] // 4, point[1] // 4
                options = [
                    q for i in range(x - 1, x + 2) for j in range(z - 1, z + 2)
                    for q in bins.get((slot, i, j), ()) if q != k
                ]
                options.sort(key=lambda q: (_l1(sites.out[q], point), pack.table[q]))
                choices.extend(options[:width // 2])
            # Shared-control inputs can be many cells apart despite identical
            # local logic. Never expand a high-fanout enable into all pairs.
            for root in pack.sources[k]:
                if 1 < len(pack.sinks[root]) <= width:
                    choices.extend(
                        q for q in pack.sinks[root] if q in keys and _compatible(pack, q) == slot
                    )
        for q in choices:
            if q == k:
                continue
            a, b = sorted((k, q), key=pack.table.__getitem__)
            if (a, b) not in seen:
                seen.add((a, b))
                yield a, b


def _commit(sites, swaps):
    """Permute complete slots. The legalizer's occupancy tables stay identical."""
    pack = sites.pack
    for a, b in swaps:
        if _compatible(pack, a) != _compatible(pack, b):
            raise ValueError("incompatible contact exchange")
        for table in (sites.out, sites.pin, pack.coord, pack.spans):
            table[a], table[b] = table[b], table[a]
        for key in (a, b):
            if pack.spans[key].step:
                pack.turn[key] = pack.spans[key].step
            else:
                pack.turn.pop(key, None)
            x, _, z = mesh_route.contact(pack, key)
            u, _, v = mesh_route.contact(pack, key, receive=True)
            if (x // 2, z // 2) != sites.out[key] or (u // 2, v // 2) != sites.pin[key]:
                raise ValueError("inconsistent exchanged launch or collector")


def _total(cost):
    return tuple(map(sum, zip(*cost, strict=True))) if cost else (0,) * 5


def _extended(sites, forest, *, rounds, width, chain):
    pack = sites.pack
    keys = dict.fromkeys(_movable(pack))
    pending = [forest.estimate(sites, i, {}) for i in range(len(forest.trees))]
    before = _total(pending)
    history = []
    for _ in range(rounds):
        options = []
        examined = set()
        for pair in _pairs(sites, keys, width):
            pairs = _chain(pack, keys, pair, chain)
            for length in range(1, len(pairs) + 1):
                proposal = pairs[:length]
                address = tuple(sorted(tuple(sorted((pack.table[a], pack.table[b])))
                                       for a, b in proposal))
                if address in examined:
                    continue
                examined.add(address)
                aliases = {k: v for a, b in proposal for k, v in ((a, b), (b, a))}
                touched = sorted({i for k in aliases for i in forest.uses[k]})
                old = _total([pending[i] for i in touched])
                revised = [forest.estimate(sites, i, aliases) for i in touched]
                new = _total(revised)
                if new[0] >= old[0] or new[1] > old[1] or new[2] > old[2]:
                    continue
                delta = tuple(a - b for a, b in zip(new, old, strict=True))
                options.append((delta, address, proposal, touched, revised))
        used = set()
        accepted = []
        for delta, address, proposal, touched, revised in sorted(options, key=lambda t: t[:2]):
            if not used.isdisjoint(touched):
                continue
            used.update(touched)
            _commit(sites, proposal)
            for i, cost in zip(touched, revised, strict=True):
                pending[i] = cost
            accepted.append(dict(pairs=address, delta=delta))
        history.append(dict(examined=len(examined), improving=len(options), accepted=accepted))
        if not accepted:
            break
    final = [forest.estimate(sites, i, {}) for i in range(len(forest.trees))]
    if final != pending:
        raise ValueError("incomplete local tree delta")
    return dict(
        before=before, after=_total(final), trees=len(final), rounds=history,
        moved=2 * sum(len(a["pairs"]) for r in history for a in r["accepted"]),
    )


def _digest(sites):
    pack = sites.pack
    raw = [[k[0], *sites.out[k], *sites.pin[k]] for k in pack.keys]
    return sha256(json.dumps(raw, separators=(",", ":")).encode("ascii")).hexdigest()


def _direct(sites, forest, *, rounds, radius=4):
    """Align a real launch/collector pair through an unobstructed vertical column.

    Both legal access faces and the private side-torch pocket are checked by
    the original site legalizer. Intermediate occupied ranks and buried clock
    arms disqualify a proposed straight riser. Only positive estimates from
    the full set of affected electrical trees can be accepted.
    """
    pack = sites.pack
    _, _, masks = mesh_route._obstacles(pack)
    stopped = {(x // 2, h, z // 2) for x, h, z, kind in masks
               if kind == 1 and not x % 2 and not z % 2}
    current = [forest.estimate(sites, i, {}) for i in range(len(forest.trees))]
    before = _total(current)
    history = []
    mobile = sorted(
        _movable(pack),
        key=lambda k: (k[0], -(len(pack.sources[k]) + len(pack.sinks[k])), pack.table[k]),
    )

    def clear(p, src, sink):
        x, z = p
        bot, top = 2 * src[0], 2 * sink[0] - 1
        return not any((x, h, z) in stopped for h in range(bot, top)) and not any(
            p in sites.used[h] for h in range(bot + 1, top)
        )

    for turn in range(rounds):
        taken = []
        attempted = 0
        for key in mobile if turn % 2 == 0 else reversed(mobile):
            h = key[0] * 2
            old = sites.out[key], sites.pin[key]
            net_ids = forest.uses[key]
            previous = _total([current[i] for i in net_ids])
            sites._mark(key, -1)

            def crowd(out, pin):
                return sites.near[h][out] + sites.near[h - 1][pin] + (
                    sites.near[h - 1][out] if out != pin else 0
                )

            prior = crowd(*old)
            best = None
            choice = None
            try:
                incoming = [sites.out[q] for q in pack.sources[key] if clear(sites.out[q], q, key)]
                outgoing = [sites.pin[q] for q in pack.sinks[key] if clear(sites.pin[q], key, q)]
                for step in ((1, -1) if pack.spans[key].step else (0,)):
                    dx, dz = (0, step) if key[0] % 2 else (step, 0)
                    targets = {(x + dx, z + dz) for x, z in incoming} | set(outgoing)
                    for x, z in sorted(targets):
                        out, pin = (x, z), (x - dx, z - dz)
                        motion = _l1(out, old[0])
                        if (out, pin) == old or motion > radius:
                            continue
                        attempted += 1
                        if any(not (0 <= a < sites.nx and 0 <= b < sites.nz) for a, b in (out, pin)):
                            continue
                        if (out in sites.used[h] or out in sites.used[h - 1]
                                or pin in sites.used[h - 1] or crowd(out, pin) > prior + 1
                                or not mesh_route._gate_free(key, out, pin, sites.levels, sites.blocked)):
                            continue
                        if (sites._exits(x, z, h, pin) < 2
                                or sites._exits(*pin, h - 1, out) < 2
                                or not sites._preserves(h, (out,))
                                or not sites._preserves(h - 1, (out, pin))):
                            continue
                        sites.out[key], sites.pin[key] = out, pin
                        next_costs = [forest.estimate(sites, i, {}) for i in net_ids]
                        scored = _total(next_costs)
                        gain = previous[0] - scored[0]
                        extra = max(0, crowd(out, pin) - prior)
                        if (gain <= 8 * extra or scored[1] > previous[1]
                                or scored[2] > previous[2] or scored[3] > previous[3]):
                            continue
                        score = (8 * extra - gain, scored[1], scored[2], motion, x, z, step)
                        if best is None or score < best:
                            best = score
                            choice = out, pin, step, next_costs
            except BaseException:
                choice = None
                raise
            finally:
                sites.out[key], sites.pin[key] = old
                if choice is not None:
                    out, pin, step, next_costs = choice
                    sites.out[key], sites.pin[key] = out, pin
                    lane, launch = out if key[0] % 2 else out[::-1]
                    t = launch - step
                    pack.coord[key] = lane
                    pack.spans[key] = Span(min(t, launch), max(t, launch), t, launch)
                    if step:
                        pack.turn[key] = step
                    for i, cost in zip(net_ids, next_costs, strict=True):
                        current[i] = cost
                    taken.append(dict(node=pack.table[key], start=old, finish=(out, pin)))
                sites._mark(key, 1)
        history.append(dict(examined=attempted, accepted=taken))
        if not taken:
            break
    final = [forest.estimate(sites, i, {}) for i in range(len(forest.trees))]
    if final != current:
        raise ValueError("incomplete tree delta after direct-column alignment")
    return dict(
        before=before, after=_total(final), trees=len(final), rounds=history,
        moved=sum(len(r["accepted"]) for r in history),
    )


@contextmanager
def trial(folder, *, mode="strip", rounds=2, width=8, chain=4, hook="detail"):
    """Wrap a single offline physical screen and preserve all placement attempts.

    detail operates after native contact tightening. assign operates before
    congestion estimation, including solver retries with exact forbidden sites.
    """
    from . import lab_io as io

    if mode not in ("pair", "strip", "trees", "combined", "direct") or hook not in ("assign", "detail"):
        raise ValueError("unknown mesh-local experiment")
    if not 1 <= rounds <= 8 or not 2 <= width <= 24 or not 1 <= chain <= 8:
        raise ValueError("invalid mesh-local search budget")
    if hook == "assign" and mode in ("trees", "combined"):
        raise ValueError("tree bounds require the detailed legalizer")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    params = dict(mode=mode, rounds=rounds, width=width, chain=chain, hook=hook)
    io.freeze(folder / "settings.json", dict(format="minechip/mesh-local-1", **params), False)
    original_tighten = mesh_detail.Sites.tighten
    original_assign = mesh_route._assign
    serial = 0

    def run(sites, turns):
        nonlocal serial
        serial += 1
        pack = sites.pack
        note = dict(sequence=serial, grid=list(pack.grid), depth=pack.plan.depth,
                    keys=len(pack.keys), initial=_digest(sites))
        try:
            forest = Forest(pack)
            moved = 0
            if turns:
                if mode in ("trees", "combined"):
                    with patch.object(sites, "_terms", lambda k: forest.terms(sites, k)):
                        moved = original_tighten(sites, turns)
                else:
                    moved = original_tighten(sites, turns)
            note.update(tightened=_digest(sites), baseline_moves=moved)
            if mode == "direct":
                note.update(_direct(sites, forest, rounds=rounds))
            elif mode != "trees":
                note.update(_extended(sites, forest, rounds=rounds, width=width,
                                      chain=1 if mode == "pair" else chain))
            note.update(status="PLACED", final=_digest(sites))
            return moved + note.get("moved", 0)
        except BaseException as exc:
            note.update(status="ERROR", reason=type(exc).__name__ + " " + str(exc))
            raise
        finally:
            io.freeze(folder / f"sites-{serial:03d}.json", note, False)

    def tighten(sites, turns=4):
        return run(sites, turns)

    def assign(pack, avoid=None):
        original_assign(pack, avoid)
        if not avoid:
            run(mesh_detail.Sites(pack), 0)

    with ExitStack() as stack:
        if hook == "detail":
            stack.enter_context(patch.object(mesh_detail.Sites, "tighten", tighten))
        else:
            stack.enter_context(patch.object(mesh_route, "_assign", assign))
        yield
