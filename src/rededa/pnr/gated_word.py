"""Single-word, clock-gated register tile with an unconditionally visible read port.

One physical edge detector and a shared enable drive a balanced tree of
side locks. The data terminals are free D inputs. Unlike an SRAM macro the
tile has no address arm and no read selector along the Q path.
"""

from __future__ import annotations

from collections import Counter, defaultdict

from ..synth.word_gate import WIDTH, anchors, clock_offset, pitch
from . import forest, near_bank
from .clocktree import EAST, NORTH, SOUTH, WEST
from .layout import TORCH


def place(c, grid, loc, slots, eligible):
    """Allocate contiguous X strips without borrowing a fixed or obstructed Q shaft.

    At each row prefer packing up against its occupied ends. Reserve scarce
    long shafts for actual write-deck producers. No state is dropped when a
    frame cannot accommodate a complete strip.
    """
    strips = getattr(c, "word_strips", {})
    if not strips:
        return slots
    columns = grid[2]
    incoming = set(getattr(getattr(c, "ingress", None), "inputs", ())) & c.state.keys()
    ordered = sorted(strips.values(), key=lambda row: -sum(k in incoming for k in row))
    positions = {name: i for i, name in slots.items()}
    for names in ordered:
        choices = []
        need = sum(k in incoming and k not in positions for k in names)
        reserve = len(incoming - positions.keys()) - need
        free = set(eligible) - slots.keys()
        for i in range(len(loc) - WIDTH + 1):
            if i % columns + WIDTH > columns:
                continue
            x, z = loc[i]
            if any(
                loc[j] != (x + pitch(c) * (j - i), z) or slots.get(j, name) != name
                or positions.get(name, j) != j
                or (name in incoming and j not in eligible and j not in slots)
                for j, name in enumerate(names, i)
            ):
                continue
            consumed = sum(j in free for j in range(i, i + WIDTH))
            if len(free) - consumed < reserve:
                continue
            left = i
            while left % columns and left - 1 not in slots:
                left -= 1
            right = i + WIDTH
            while right < len(loc) and right % columns and right not in slots:
                right += 1
            lost = ((right - left) // WIDTH - (i - left) // WIDTH
                    - (right - i - WIDTH) // WIDTH)
            choices.append((lost, consumed, min(i - left, right - i - WIDTH), i))
        if not choices:
            raise ValueError(f"no contiguous {WIDTH}-bit row for a shared write aperture")
        start = min(choices)[-1]
        for index, name in enumerate(names, start):
            slots[index] = name
            positions[name] = index
    return slots


def arrange(c, grid, names, locations):
    """Allocate standalone strips, with the same slot geometry as clustered storage."""
    nx, _, columns = grid
    step = pitch(c) // 2
    left = (nx - step * columns) // 2
    xs = [left + step * j for j in range(columns)]
    rows = locations[1]
    loc = [(2 * xs[j % columns], 2 * rows[j // columns]) for j in range(len(names))]
    protected = set((getattr(c, "program", None) or {}).get("address", ()))
    slots = {i: name for i, name in enumerate(names) if name in protected}
    place(c, grid, loc, slots, set(range(len(names))))
    placed = set(slots.values())
    pending = iter(name for name in names if name not in placed)
    ordered = [slots[i] if i in slots else next(pending) for i in range(len(names))]
    return ordered, (xs, rows)


def validate(c, sites):
    """Reject a split word even on checkpoint replay, before emitting any pulse."""
    strips = getattr(c, "word_strips", {})
    claimed = {}
    for tap, names in strips.items():
        if len(names) != WIDTH or any(k in claimed for k in names) or len(set(names)) != WIDTH:
            raise ValueError("incomplete or overlapping write strips")
        x, z = sites[names[0]]
        for i, name in enumerate(names):
            if sites[name] != (x + pitch(c) * i, z):
                raise ValueError("a write strip has crossed or separated register contacts")
            claimed[name] = tap
    if claimed != getattr(c, "write_enable", {}):
        raise ValueError("a gated state has no unique continuous write strip")


def _coupled(c, words):
    """Union overlapping RTL words and write strips before moving any member."""
    parent = {k: k for k in c.state}

    def root(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for members in (*words.values(), *c.word_strips.values()):
        first = root(members[0])
        for k in members[1:]:
            parent[root(k)] = first
    return root


def balance_strips(c, words, heights, uses):
    """Distribute the movable multi-strip words among the later clock trees.

    Keep the first, short-feedback shelf and every write-deck driver fixed.
    A free word can move upward by one shelf. Prefer its busiest launch
    bundle, but move only when the load is closer to the remaining mean.
    Count real gated bits, including distinct strips with a common enable.
    """
    tiers = sorted(set(heights.values()))
    if len(tiers) < 3 or not getattr(c, "word_strips", None):
        return heights
    root = _coupled(c, words)
    groups = defaultdict(list)
    for k in c.state:
        groups[root(k)].append(k)
    widths = Counter(root(k) for k in c.write_enable)
    protected = set(c.ingress.inputs) | set(getattr(c.partition.main, "fixed_registers", ()))
    protected.update((getattr(c, "program", None) or {}).get("address", ()))
    candidates = defaultdict(list)
    for g, width in widths.items():
        if width < 2 * WIDTH or not protected.isdisjoint(groups[g]):
            continue
        if len({heights[k] for k in groups[g]}) != 1:
            raise ValueError("a connected write bundle spans multiple capture planes")
        candidates[heights[g]].append(g)
    load = Counter(heights[k] for k in c.write_enable)
    result = heights.copy()
    for i, d in enumerate(tiers[1:-1], 1):
        remaining = len(tiers) - i
        excess = remaining * load[d] - sum(load[t] for t in tiers[i:])
        # Stable declaration order resolves ties, independently of names.
        def fanout(g):
            return sum(len(uses[c.state[k]]) for k in groups[g])

        for g in sorted(candidates[d], key=fanout, reverse=True):
            delta = remaining * widths[g]
            if abs(excess - delta) >= excess:
                continue
            target = tiers[i + 1]
            for k in groups[g]:
                result[k] = target
            excess -= delta
            load[target] += widths[g]
    return result


def capture_heights(c, words, heights, earliest):
    """Choose a legal shelf for a whole write strip and every overlapping word.

    Two logical words can share one physical tap. Union them before moving
    either deadline. The tier set is frozen by the physical scheduler. Never
    create a new shelf, narrow its clearance or shorten an existing D cone.
    """
    if not getattr(c, "word_strips", None):
        return heights
    tiers = sorted(set(heights.values()))
    root = _coupled(c, words)
    limits = dict.fromkeys((root(k) for k in c.write_enable), 0)
    for k in c.state:
        group = root(k)
        if group in limits:
            limits[group] = max(limits[group], earliest[c.next[k]],
                                earliest[c.write_enable.get(k, c.next[k])])
    compact = (pitch(c) == 6 and getattr(c, "cluster_cover", None) == "native"
               and getattr(c, "partition", None) is not None)
    selected = {g: next(t for t in tiers if t >= d) if compact else tiers[-1]
                for g, d in limits.items()}
    if compact and len(tiers) >= 3:
        # A wide word with a late data arm has few remaining escape planes.
        # Relieve the busiest landing without moving a fraction of a word.
        # Prefer near-deadline cones, preserving the order of otherwise
        # identical groups under arbitrary port and register renaming.
        demand = Counter(root(k) for k in c.write_enable)
        loads = Counter(selected[root(k)] for k in c.write_enable)
        dense = max(loads, key=loads.get)
        later = [t for t in tiers if t > dense]
        if later:
            slack = (loads[dense] - loads[later[0]]) // 2
            candidates = [g for g in limits if selected[g] == dense]
            candidates.sort(key=lambda g: (-limits[g], -demand[g]))
            moved = []
            for g in candidates:
                if abs(slack - demand[g]) >= slack:
                    continue
                selected[g] = later[0]
                slack -= demand[g]
                loads[later[0]] += demand[g]
                moved.append(g)
            if len(later) > 1 and moved:
                depths = defaultdict(list)
                for k in c.state:
                    depths[root(k)].append(earliest[c.next[k]])
                final = max(moved, key=lambda g: sum(depths[g]) / len(depths[g]))
                if loads[later[1]] + demand[final] < loads[later[0]]:
                    selected[final] = later[1]
    result = {k: selected.get(root(k), h) for k, h in heights.items()}
    # A late output-only cone can be the reason the last shelf exists.
    # Keep its real landing rank available when all state cones are shorter.
    if max(result.values()) < max((earliest[n] for n in c.outputs.values()), default=0):
        latest = max(limits, key=limits.get)
        for k in result:
            if root(k) == latest:
                result[k] = tiers[-1]
    return result


def prepare(p):
    """Prune the clock tree to one physical leaf per word and one per ordinary FF."""
    c = p.plan.c
    validate(c, p.pack.sites)
    leads = anchors(c)
    p.clock_shift = clock_offset(c) - 1
    p.phase_residual = {}
    p.phase_heights = {}
    p.write_sites = {p.pack.sites[n]: n for n in getattr(c, "write_enable", {})}
    p.strip_roots = {}
    p.strip_tops = {}
    for name, tap in leads.items():
        members = c.word_strips[tap]
        end = p.plan.end(name)
        if any(p.plan.end(n) != end for n in members):
            raise ValueError("write strip crosses capture surfaces")
        if end != p.plan.depth and (not p.clock_shift or not getattr(c, "partition", None)):
            raise ValueError("an interior write strip needs a compact clustered clock")
        x, z = p.pack.sites[name]
        p.strip_roots[x + p.clock_shift, z] = tuple(p.pack.sites[k] for k in members)
        p.strip_tops[x + p.clock_shift, z] = p.stages[end]["y"] if end != p.plan.depth else p.top
    p.gated_tops = set(p.strip_tops.values())
    p.clock_sites = {
        k: (x + p.clock_shift, z) for k, (x, z) in p.pack.sites.items()
        if (x, z) not in p.write_sites or k in leads
    }


# Each selected eight-bit tree incurs sixteen RT in X and four vertical
# inversions. The last two blocks keep the bus away from the Q trapdoors.
RISE = 8
EXTRA_RT = 20


def extra_rt(c):
    """Horizontal repeaters plus four common inversions on each lock path."""
    return 15 if pitch(c) == 6 else EXTRA_RT


def extra_height(c):
    """The compact clock folds three of its four inversions onto side walls."""
    return 4 if pitch(c) == 6 else RISE


def compensate(p, site, t):
    """Pay only the delay not already absorbed in the actual H-tree branches."""
    x, z = site
    low = x + 1, t - 2, z + 2
    extra = p.phase_residual[site]
    if extra in (0, 2):
        forest.rise(p, low, extra)
        return 2 * extra
    # One outward and one return segment on opposite restored levels.
    # A two-block reach can pay up to 10 RT, four blocks up to 18 RT.
    lifts = 1 if extra <= 18 else 2
    wire = extra - 2 * lifts
    length = 2 if wire <= 8 else 4
    turn = x + 1 + length, t - 2, z + 2
    forest.segment(p, low, turn, wire // 2)
    high = forest.rise(p, turn, lifts)
    back = x + 1, high[1], z + 2
    forest.segment(p, high, back, wire - wire // 2)
    forest.rise(p, back, lifts)
    return 4 * lifts


def control(p, site, t):
    """One positive four-RT aperture driving a complete strip of side locks.

    A negative H-tree leaf at (1, -2, 2) takes two RT to the collector.
    Its true arm passes a wall inverter and four repeaters, arriving at
    six RT. Two more inversions and a side diode put the opening at five
    RT before the common fanout. The last passive OR is dominated by the
    closed clock between apertures, so WE motion alone cannot write any Q.
    """
    x, z = site

    def point(i, j, h=-2):
        return x + i, t + h, z + j

    from . import clock_planes

    compact = bool(p.clock_shift)
    shared = compact and clock_planes.enabled(p.pack)
    # The narrow row puts the next Q shaft beside the former northern
    # delay arm. Fold this arm south, under WE, to leave that shaft free.
    def arm(i, j):
        return point(i, 4 - j if compact else j)

    outward, inward = (SOUTH, NORTH) if compact else (NORTH, SOUTH)
    p.tag, p.role = "CLK.WRITE", "clock"
    p.diode(point(2, 2), EAST, "support_clock")
    p.solid(point(3, 2), "clock")
    p.diode(point(4, 2), EAST, "support_clock")
    p.solid(point(5, 2), "clock")
    p.wall_torch(arm(3, 1), outward)
    p.diode(arm(3, 0), outward, "support_clock")
    p.solid(arm(3, -1), "clock")
    p.diode(arm(4, -1), EAST, "support_clock")
    p.solid(arm(5, -1), "clock")
    p.diode(arm(5, 0), inward, "support_clock")
    p.diode(arm(5, 1), inward, "support_clock")
    p.wall_torch(point(6, 2), EAST)
    # The first east-facing output diode can stand on the pulse inverter's
    # solid. Like the covered data gates, it reads only its rear contact.
    p.solid(point(6, 2, -1), "gate" if shared else "clock")
    p.wall_torch(point(5, 2, -1), WEST)
    p.solid(point(5, 2, 0), "clock")
    p.role = "register"
    for y in range(t - 4, t, 2):
        p.put((x + 4, y + 1, z + 4), TORCH)
        p.solid((x + 4, y + 2, z + 4), "register")
    p.wall_torch(point(5, 4, 0), EAST)
    p.diode(point(5, 3, 0), NORTH, "support_register")
    p.tag, p.role = "CLK.WORD", "clock"
    strip = p.strip_roots[site]
    tree = forest.plan(u + 5 for u, _ in strip)
    if shared:
        _shared_lifts(p, tree, point(5, 2, 0))
        return
    if compact:
        _fold(p, strip, tree, point(5, 2, 0))
        return
    root = forest.rise(p, point(5, 2, 0))
    # The clock socket is one half-pitch left of the center of charge.
    # Equalize its two arms without ever filtering a four-RT aperture.
    cost = max(abs(child.location - root[0]) // 2 + child.cost for child, _ in tree.routes)
    leaves = {}
    for child, _ in tree.routes:
        branch = child.location, root[1], root[2]
        forest.segment(p, root, branch, cost - child.cost, max_delay=3)
        fork = forest.rise(p, branch)
        leaves.update(forest.fan(p, 0, fork, child, set(child.leaves)))
    if cost + RISE // 2 != extra_rt(p.plan.c):
        raise ValueError("unbalanced write strip")
    for u, v in strip:
        if forest.rise(p, leaves[u + 5]) != (u + 5, t + RISE, v + 2):
            raise ValueError("misaligned write lock")
        p.diode((u + 5, t + RISE, v + 1), NORTH, "support_clock")


def _shared_lifts(p, tree, root):
    """Let each group of four and each pair share a standing inversion.

    Both lower bends are ordinary level lines. The last row lies two
    lanes behind the Q actuators and returns to each side lock via an
    isolated diode. Each path takes 11 RT in X, two in Z, two inversions
    and the final lock RT. No repeater can filter a four-RT write window.
    """
    x, y, z = root
    if tree.height != 3 or tree.location != x or tree.cost + 4 != extra_rt(p.plan.c):
        raise ValueError("unsupported compact clock fanout")
    for child, delay in tree.routes:
        corner = child.location, y, z
        forest.segment(p, root, corner, delay, max_delay=3)
        branch = child.location, y, z + 2
        forest.segment(p, corner, branch, 1, max_delay=3)
        pivot = forest.rise(p, branch)
        for pair, cost in child.routes:
            split = pair.location, pivot[1], z + 2
            forest.segment(p, pivot, split, cost, max_delay=3)
            fork = forest.rise(p, split)
            for leaf, arm in pair.routes:
                tip = leaf.location, fork[1], z + 2
                forest.segment(p, fork, tip, arm, max_delay=3)
                forest.segment(p, tip, (leaf.location, tip[1], z), 1, max_delay=3)
                p.diode((leaf.location, tip[1], z - 1), NORTH, "support_clock")


def _fold(p, strip, tree, root):
    """Fan out a negative aperture in four blocks of height.

    A horizontal torch starts each arm. A standing lift then feeds two
    south-facing wall lifts. Offset the last split one lane south so no
    conductor can power a Q trapdoor. A north-facing inverter returns
    each leaf to its lock. All eight paths still invert exactly four times.
    """
    x, y, z = root
    if tree.height != 3 or tree.location != x or tree.cost + 4 != extra_rt(p.plan.c):
        raise ValueError("unsupported compact clock fanout")

    def turn(a, direction):
        u, h, v = a
        v += direction[1]
        p.wall_torch((u, h, v), direction)
        p.solid((u, h + 1, v), "clock")
        return u, h + 1, v

    leaves = {}
    for child, delay in tree.routes:
        dx = 1 if child.location > x else -1
        unit = dx, 0
        p.wall_torch((x + dx, y, z), unit)
        for step in (2, 3):
            p.diode((x + step * dx, y, z), unit, "support_clock")
        bend = x + 4 * dx, y, z
        p.solid(bend, "clock")
        branch = child.location, y, z
        forest.segment(p, bend, branch, delay - 2, max_delay=3)
        pivot = forest.rise(p, branch)
        for pair, cost in child.routes:
            point = pair.location, pivot[1], z
            forest.segment(p, pivot, point, cost, max_delay=3)
            fork = turn(point, SOUTH)
            for leaf, arm in pair.routes:
                tip = leaf.location, fork[1], fork[2]
                forest.segment(p, fork, tip, arm, max_delay=3)
                leaves[leaf.location] = turn(tip, NORTH)
    height = y + extra_height(p.plan.c)
    for u, v in strip:
        if leaves[u + 5] != (u + 5, height, v + 2):
            raise ValueError("misaligned folded write lock")
        p.diode((u + 5, height, v + 1), NORTH, "support_clock")


class _WordSpec(near_bank.Plan):
    @property
    def inputs(self):
        pins = super().inputs
        # Keep the write input beside the root for every word width.
        pins["we"] = (self.sections.location - 4, self.row_y - 6, 0)
        return pins


class GatedWord(near_bank.Array):
    def __init__(self, width, *, process=None):
        base = near_bank.plan((0, 1), width)
        spec = _WordSpec((0,), width, 1, base.q_y, 0, forest.plan([9]), base.sections, base.bits)
        super().__init__(spec, process)
        del self.sram
        self.near_banks = True

    def _row(self, index, row):
        a = self.spec
        self.tag, self.role = "WRITE", "clock"
        # Two wall-restored inputs feed one negative collector, then
        # a vertical inverter opens the balanced tree exactly once.
        start = (a.sections.location - 2, a.row_y - 2, 9)
        end = (a.sections.location, a.row_y - 2, 9)
        for x, y, z in (start, end):
            self.put((x, y - 1, z), TORCH)
        self.solid(start, "join")
        self._line(start, end, "x")
        selected = self._rise(end, "clock")
        tree = a.bits[0]
        root = forest.rise(self, selected, near_bank._bit_lifts(tree) - near_bank._lifts(tree))
        near_bank._fan(self, 0, root, tree)

    def _bit(self, index, row, b):
        x, y, z = 32 + 4 * b, self.base, 9
        name = f"word[{b}]"
        self.tag, self.role = "BIT." + name, "register"
        data = self._rise(self._rise((x, y - 4, z - 1), "register"), "register")
        q = (x, y, z)
        self.diode(q, SOUTH, "support_register")
        self.solid((x, y, z + 1), "register")
        # Both Q inversions are local. The upper wire has no read decoder.
        self._rise((x, y, z + 1), "join")
        self.put((x, y + 3, z + 1), TORCH)
        self.role = "clock"
        if b % 2 == 0:
            forest.rise(self, (x + 2, y - 6, z), 3)
        lock = (x + (1 if b % 2 == 0 else -1), y, z)
        self.diode(lock, WEST if b % 2 == 0 else EAST, "support_clock")
        self.registers[name] = dict(storage="locked_repeater", q=q, slave=q, d=data, lock=lock)
        self.cells.append(dict(stage=3, id=b, pins=[], kind="DFFE", pos=q, bypass=False))
