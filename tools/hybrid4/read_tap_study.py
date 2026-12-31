"""Bounded trials of interior column taps and reordered byte-aligned banks.

Fixed memory elements retain their logical rows, address and write reads.
Only positions move. Every proposal has to pass the ordinary physical
extractor, storage-boundary proof, clock and editable-mask readback.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from unittest.mock import patch

from rededa.pnr import near_place, toggle_copy
from rededa.synth import storage_cut


def reads(pack, *, spread=2):
    """A mesh can reuse one Z across isolated bit columns, even within a bank."""
    c = pack.plan.c
    banks = [b for b in c.partition.banks if not pack.areas[b.name].tier]
    moved = {name for b in banks for name in b.outputs()}
    keys = {(0, c.read_pins[name]) for name in moved}
    blocked = {(2*pack.left[k], 2*lane) for k,lane in pack.fixed.items()
               if k not in keys and k[0] == 0 and k in pack.left}
    blocked.update((x+4, 2*((z+9)//2)) for x, _, z in pack.toggle_sites)
    blocked.update((x+4, z+2) for name in toggle_copy.read_launches(c)
                   for x, z in (pack.sites[name],))
    lanes = defaultdict(list)
    for name, (x, row) in pack.read_lanes.items():
        if name in moved:
            continue
        turn, _ = pack.read_turns[name]
        lanes[x].append((min(turn, row), max(turn, row)))
    density = Counter(z for _, z in blocked)
    mask_x, mask_z = near_place._mask_size(c)
    for b in banks:
        area = pack.areas[b.name]
        taps = []
        # Count from the actual first and last word contacts. An address
        # omitted from the RTL does not consume a physical row.
        mid = sum(area.spec.words.leaves[i] for i in (0, -1)) + 2*area.z
        for name in b.outputs():
            if name in pack.read_shafts or not area.spec.south_read:
                raise ValueError("cannot move an existing through-shaft")
            pin = name.rsplit(".", 1)[-1]
            x = area.output(pin)[0]
            end = area.z + area.spec.words.leaves[-1] + 1
            first = max(mask_z+4 if x < mask_x else 0, area.z+10)
            choices = []
            for z in range(first + first%2, min(2*pack.grid[1], end+1), 2):
                if (x,z) in blocked or any(lo <= z <= hi for lo,hi in lanes[x]):
                    continue
                # Both opposite halves must reach this one collector.
                choices.append((abs(2*z-mid) + spread*density[z], density[z], z))
            if not choices:
                raise ValueError("no interior tap outside programmable voltage plane")
            _, _, row = min(choices)
            taps.append(row-area.z)
            density[row] += 1
            blocked.add((x,row))
            key = 0, c.read_pins[name]
            pack.fixed[key], pack.left[key] = row//2, x//2
            pack.read_lanes[name] = x, row
            pack.read_turns[name] = row, -10
        pack.areas[b.name] = replace(area, spec=replace(area.spec, read_taps=tuple(taps)))


def permute(bank, order):
    """Map both sides of a stored bit and every mask without splitting words."""
    if sorted(order) != list(range(bank.width)):
        raise ValueError("not a physical bit permutation")
    size, odds = divmod(bank.width, len(bank.we))
    if odds or not size:
        raise ValueError("inconsistent write groups")
    groups = []
    for start in range(0, bank.width, size):
        owners = {j//size for j in order[start:start+size]}
        if len(owners) != 1:
            raise ValueError("physical strobe crosses a write mask")
        groups.append(owners.pop())

    def apply(seq):
        return tuple(seq[i] for i in order)

    return replace(bank, cells=tuple(apply(row) for row in bank.cells),
                   we=tuple(bank.we[i] for i in groups), din=apply(bank.din), dout=apply(bank.dout))


def prices(g, banks):
    """Estimate consumer criticality only inside the post-read combinational graph."""
    height, loads = Counter(), Counter()
    stored = {n for b in banks for q in b.cells for n in q}
    roots = [*g.outputs.values(), *(d for k,d in g.next_bits.items() if k not in stored)]
    active = set(map(abs, roots))
    for n, (op, args) in reversed(g.nodes.items()):
        if n not in active or op not in ("XOR", "OR"):
            continue
        for u in map(abs, args):
            active.add(u)
            loads[u] += 1
            height[u] = max(height[u], height[n] + 1 + int(op == "XOR"))
    return {n: 5*height[abs(n)] + min(12, loads[abs(n)]) for b in banks for n in b.dout}


def arrange(g, banks):
    """Give deeper post-read cones priority at the end nearest the row decoder."""
    score = prices(g, banks)
    result = []
    for b in banks:
        width = b.width // len(b.we)
        groups = []
        for i in range(0, b.width, width):
            group = sorted(range(i, i+width), key=lambda j: (-score[b.dout[j]], j))
            groups.append(group)
        groups.sort(key=lambda group: (-max(score[b.dout[j]] for j in group),
                                       -sum(score[b.dout[j]] for j in group), min(group)))
        result.append(permute(b, [j for group in groups for j in group]))
    return tuple(result)


@contextmanager
def apply(*, spread=None, order=False):
    exits, arrays = near_place._read_exits, storage_cut.arrays

    def position(pack, *, replay):
        if replay:
            raise ValueError("interior tap study requires a fresh placement")
        exits(pack, replay=False)
        reads(pack, spread=spread)

    def reorder(g):
        return arrange(g, arrays(g))

    with ExitStack() as stack:
        if spread is not None:
            stack.enter_context(patch.object(near_place, "_read_exits", position))
        if order:
            stack.enter_context(patch.object(storage_cut, "arrays", reorder))
        yield
