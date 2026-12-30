"""Two physical capture heights on one synchronous register grid.

The cut is through combinational nets only. A word stays together and its
write collectors are phase aligned with the two routing axes. A short
wordline should not carry an entire array up to the deepest carry chain.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import re

from ..synth.fabric import Gate, Plan
from .schedule import spread


@dataclass(frozen=True, slots=True)
class Cell:
    name: str
    bit: int
    hold: int
    write: int
    output: int
    read: tuple[int, ...]


def words(c, uses):
    """Recognize private hold/write arms without assuming a mux polarity.

    The shape is a scheduling hint only. Do not rewrite its truth table,
    infer a don't-care condition, or conflate separate byte enables.
    """
    groups = defaultdict(list)
    for name, q in c.state.items():
        match = re.fullmatch(r"(.+)\[(\d+)\]\[(\d+)\]", name)
        if not match:
            continue
        output = c.next[name]
        gate = c.gates.get(output)
        if not gate or len(gate.args) != 2 or uses[output]:
            continue
        a, b = gate.args
        if a not in c.gates or b not in c.gates or a == b:
            continue
        if q in c.gates[b].args:
            a, b = b, a
        if q not in c.gates[a].args or len(uses[a]) != 1 or len(uses[b]) != 1:
            continue
        reads = tuple(
            v
            for v in uses[q]
            if v != a
            and len(c.gates[v].args) == 2
            and any(x != q and len(uses[x]) >= 4 for x in c.gates[v].args)
        )
        cell = Cell(name, int(match[3]), a, b, output, reads)
        groups[match[1], int(match[2])].append(cell)
    return {k: word for k, word in groups.items() if len(word) >= 4}


def _even(n):
    return n + (n & 1)


def _deadlines(c, uses, depth, limits, locked):
    latest = {}
    for n in reversed(c.gates):
        bound = min((latest[x] - 1 for x in uses[n]), default=depth)
        latest[n] = min(bound, limits.get(n, depth), locked.get(n, depth))
    return latest


def _propagate(c, locked):
    levels = dict.fromkeys(c.sources, 0)
    for n, gate in c.gates.items():
        levels[n] = max(locked.get(n, 0), 1 + max(levels[x] for x in gate.args))
    return levels


def shared_pin(c, group, arm):
    """The same literal must feed every bit, including the last byte."""
    freq = Counter(v for k in group for v in c.gates[getattr(k, arm)].args)
    pin, count = freq.most_common(1)[0]
    return pin if count == len(group) else None


def _align(c, arrays, uses, depth, limits, locked, earliest):
    """Expose continuous address rows and orthogonal read reductions."""
    latest = _deadlines(c, uses, depth, limits, locked)
    read_set = {n for group in arrays.values() for k in group for n in k.read}
    for (_, row), group in arrays.items():
        reads = set(n for k in group for n in k.read if n not in locked)
        if not reads:
            continue
        start = _even(max(earliest[n] for n in reads))
        stop = min(latest[n] for n in reads)
        if start <= stop:
            # Separate four-word stripes into two waves, keeping every
            # bit of a given word on the same address driver.
            d = min(stop - stop % 2, start + 2 * ((row // 4) % 2))
            locked.update(dict.fromkeys(reads, d))

    groups = {
        uses[n][0]
        for n in read_set
        if len(uses[n]) == 1
        and not c.gates[uses[n][0]].inv
        and set(c.gates[uses[n][0]].args) <= read_set
    }
    for stage in (groups, {v for n in groups for v in uses[n]}):
        for n in stage:
            args = c.gates[n].args
            if set(args) <= (read_set | groups) and all(u in locked for u in args):
                locked[n] = max(locked[u] for u in args) + 2
    for group in arrays.values():
        pin = shared_pin(c, group, "write")
        if pin not in c.gates or any(k.write not in locked for k in group):
            continue
        # Fan out the word enable on X, then turn through one individual
        # buffer per bit. The data line uses the perpendicular Z plane.
        deadline = min(locked[k.write] for k in group) - 2
        if earliest[pin] <= deadline:
            locked[pin] = min(deadline, locked.get(pin, deadline))


def schedule(c, earliest, uses, depth):
    if not c.next:
        raise ValueError("compact scheduling requires a register bank")
    arrays = words(c, uses)
    enables = getattr(c, "write_enable", {})
    if enables:
        depth = max(depth, _even(max(earliest[v] for v in enables.values())))
    # An H-tree needs room for its two-block subplanes. Avoid paying for
    # a second tree on tiny banks, where a single level is usually cheaper.
    cut = 0
    sizes = Counter(bank for bank, _ in arrays)
    primary = max(sizes, key=sizes.get, default=None)
    fast = [word for (bank, _), word in arrays.items() if bank == primary]
    count = sum(map(len, fast))
    if 128 <= count < len(c.state) and count * 3 >= len(c.state):
        # Two collector pairs allow a wordline launch and its turn away
        # from the densest read logic. Leave eight stages for a second tree.
        t = max(10, _even(max(earliest[k.output] for word in fast for k in word)) + 4)
        if t + 8 <= depth + 6:
            depth = max(depth, t + 8)
            # The extra delay on the shared horizontal clock approach
            # grows by two RT per missing layer. Bound that demand even
            # when an unrelated control cone has a very long serial tail.
            cut = max(t, depth - 12)

    limits = {}
    returns = {}
    locked = {}
    pins = set(c.outputs.values())
    boundary = pins | set(c.next.values())
    # The primary array returns locally. The remaining state stays above
    # the logic, including all register outputs tapped by package pads.
    for (bank, _), group in arrays.items():
        end = max(
            max(earliest[k.output], earliest[enables.get(k.name, k.output)]) for k in group
        )
        local = (
            cut
            and end <= cut
            and bank == primary
            and not any(k.name in enables for k in group)
            and not any(k.output in pins or c.state[k.name] in pins for k in group)
        )
        target = cut if local else depth
        for k in group:
            if local:
                returns[k.name] = target
                limits[k.output] = target
                if k.name in enables:
                    limits[enables[k.name]] = target
            landing = target
            # Write data travels along the bit direction and the enable
            # along the word. A private arm can move without dragging a
            # second consumer (including a package output) along with it.
            if k.hold not in boundary and k.write not in boundary:
                locked[k.hold] = max(earliest[k.hold], landing - 2)
                locked[k.write] = landing - 1
                locked[k.output] = landing

    _align(c, arrays, uses, depth, limits, locked, earliest)
    # Atypical networks may share nested read and write cones. Recompute
    # the bounds before allocating all remaining gates, dropping only the
    # layer hints if two preferences are incompatible.
    floor = _propagate(c, locked)
    latest = _deadlines(c, uses, depth, limits, locked)
    if any(floor[n] > latest[n] for n in c.gates) or any(floor[n] > d for n, d in locked.items()):
        floor, locked = earliest, {}
    times = spread(c, floor, uses, depth, locked=locked, deadlines=limits)
    ends = dict.fromkeys(c.terminals, depth)
    ends.update(dict.fromkeys(enables.values(), depth))
    ends.update(limits)
    rows = [dict.fromkeys(c.sources)] + [{} for _ in range(depth)]
    for n, start in times.items():
        end = max([times[x] - 1 for x in uses[n]] + [ends.get(n, start)])
        if start:
            rows[start][n] = c.gates[n]
        for d in range(start + 1, end + 1):
            rows[d][n] = Gate((n,))
    return Plan(c, rows, times, uses, banked=True, compact=True, returns=returns)


def word_order(c, names, columns):
    """Cluster full-width datapath words and their scalar control signals.

    An array access has low pin demand per bit. A full ALU word has many
    more local taps. Keep a control row interleaved with those dense words
    instead of sending decode bits to the last partial row of the bank.
    """
    occupied = set(c.outputs.values())
    if getattr(c, "program", None):
        occupied.update(c.state[n] for n in c.program["address"])
    slots = [name if c.state[name] in occupied else None for name in names]
    rows = [
        i for i in range(0, len(names) - columns + 1, columns) if not any(slots[i : i + columns])
    ]
    buses = defaultdict(list)
    for n in names:
        if c.state[n] not in occupied and (m := re.fullmatch(r"(.+)\[(\d+)\]", n)):
            buses[m[1]].append((int(m[2]), n))
    arrays = defaultdict(list)
    core = []
    for word, entries in buses.items():
        if len(entries) != columns:
            continue
        group = [n for _, n in sorted(entries)]
        if match := re.fullmatch(r"(.+)\[\d+\]", word):
            arrays[match[1]].append(group)
        else:
            core.append(group)
    available = len(rows) - len(core) - sum(map(len, arrays.values()))
    if available < 1 or not arrays:
        from .banked import word_order as basic_order

        return basic_order(c, names, columns)

    # Split wider arrays around the datapath first. For each one, keep
    # contiguous addresses on the same side of their common read tree.
    left, right = [], []
    for group in sorted(arrays.values(), key=len, reverse=True):
        half = (len(group) + 1) // 2
        left += group[:half]
        right = group[half:] + right
    for j in reversed(range(available)):
        core.insert(round(len(core) * (j + 1) / (available + 1)), None)
    for i, group in zip(rows, [*left, *core, *right], strict=True):
        if group:
            slots[i : i + columns] = group

    # Fanout through one more logic level distinguishes important decode
    # roots from serial controls. Place those roots near their consumers.
    demand = Counter()
    for n, gate in reversed(c.gates.items()):
        for u in gate.args:
            demand[u] += 1 + min(12, demand[n] / (2 * len(gate.args)))
    placed = set(slots)
    unplaced = [n for n in names if n not in placed]
    unplaced.sort(key=lambda n: -demand[c.state[n]])
    remaining = [i for i, n in enumerate(slots) if n is None]
    center = (len(rows) + 1) / 2
    remaining.sort(key=lambda i: abs(i // columns - center) + abs(i % columns - (columns - 1) / 2))
    for i, name in zip(remaining, unplaced, strict=True):
        slots[i] = name
    return slots


def sites(names, columns, nx, nz, *, enable=False):
    """Leave access lanes beside the bank and preserve a legal H-tree pitch."""
    nr = (len(names) + columns - 1) // columns
    slack = nz - (3 if enable else 2) - 3 * (nr - 1)
    if slack < 0:
        raise ValueError("compact H-tree needs at least six blocks between rows")
    rows = [3 * r + round(slack * r / max(nr - 1, 1)) for r in range(nr)]
    xs = [4 * i + round((nx - 4 * columns) * i / max(columns - 1, 1)) for i in range(columns)]
    # Reserve three side tracks when possible, without compressing a cell.
    if columns > 1 and nx >= 4 * columns + 6:
        inner = [x * (nx - 10) // (nx - 4) + 3 for x in xs]
        if all(b - a >= 4 for a, b in zip(inner, inner[1:])):
            xs = inner
    return xs, rows
