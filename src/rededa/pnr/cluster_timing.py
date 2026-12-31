"""Late-arrival routing for a folded compute deck above separate memory arrays.

The time origin is the shared capture edge. Address logic on the lower
deck, the asynchronous bank read and its physical lift all precede the
first compute track. Only whole-column wall returns are assumed fast.
As elsewhere in placement, the extracted board decides final timing.
"""

from __future__ import annotations

from array import array
from copy import copy
from math import isfinite

from . import clustered, near_place, program_bus, terrace
from .path_balance import _ABSENT, _Paths, _bits, _window
from ..synth import storage_cut
from ..synth.packing import Span


def _ingress(pack, q_rt, drop):
    """Propagate to each fixed lower-deck exit, including its last drive."""
    p = pack.ingress
    c = p.plan.c
    times = {}
    branched = getattr(pack, "branch_names", ())
    address = (getattr(pack.plan.c, "program", None) or {}).get("address", ())
    from .toggle_copy import read_launches
    protected = read_launches(pack.plan.c) if getattr(pack, "sparse", False) else set()
    for name, node in c.inputs.items():
        d = getattr(p.plan, "input_layers", {}).get(node, 0)
        # An auxiliary copy adds its observer height, reader and relay.
        extra = drop - 4 * d + 4 if name in branched else 3
        if name in address and name in branched:
            extra -= program_bus.DIRECT_DROP + getattr(pack, "address_branch_drop", 0)
        if name in branched and name in protected:
            # One launch, one observer below the mechanical post, reader,
            # relay, and two restoring torches. A rejected reservation
            # remains a slow column in the independent physical timing.
            extra = 6
        times[d, node] = q_rt[name] + extra if name in q_rt else _ABSENT
    for k in p.keys:
        if k[0] and p.sources[k]:
            if hasattr(p, "mesh"):
                from .mesh_route import arc_rt
                times[k] = max(times[u] + arc_rt(p, u, k) for u in p.sources[k])
            else:
                times[k] = max(
                    times[u]
                    + abs(p.spans[u].launch - p.coord[k])
                    + abs(p.coord[u] - p.spans[k].launch)
                    + 2 * (k[0] - u[0])
                    for u in p.sources[k]
                )
    exits = {}
    height = 4 * p.plan.depth - drop
    for name, node in c.outputs.items():
        key = getattr(p.plan, "output_layers", {}).get(node, p.plan.depth), node
        exits[name] = times[key] + abs(p.spans[key].launch - p.left[key])
    return height, exits


def _banks(pack, q_rt, drop):
    """Exact address-to-read timing through the paired physical row decoder.

    A north-facing output costs 19 + 4*j + 2*b + 2*i RT from address pin
    i through row j to bit b. A south-facing output replaces the return
    leg by the remaining forward distance, so every row has equal delay.
    A stored bit may change as late as the end of the four-RT aperture.
    """
    h, exits = _ingress(pack, q_rt, drop)
    c = pack.plan.c
    for bank in c.partition.banks:
        area = pack.areas[bank.name]
        lift = near_place.macro_lift(pack, area)
        addr = _ABSENT
        for i in range(area.spec.addr_bits):
            pin = f"raddr[{i}]" if area.spec.addr_bits > 1 else "raddr"
            name = bank.pin(pin)
            if hasattr(pack.ingress.plan, "output_layers"):
                sub = pack.ingress.plan
                h = 4 * sub.output_layers[sub.c.outputs[name]] - drop
            x, y, z = area.input(pin)
            u, v = pack.lower_targets[name]
            # Two wall torches at the top offset either X or Z by two.
            approach = (y + lift - h) // 2 + 1 + (z - v) // 2 - int(u == x)
            addr = max(addr, exits[name] + approach + 2 * i)
        last = len(bank.rows) - 1
        for b, name in enumerate(bank.outputs()):
            _, y, z = area.output(name.split(".")[-1])
            target = pack.read_lanes[name][1]
            turn = getattr(pack, "read_turns", {}).get(name, (target,))[0]
            reach = (abs(z - turn) + abs(turn - target) - y - lift) // 2
            if name in getattr(pack, "read_shafts", {}):
                # Four diagonal inverters replace two ordinary vertical ones.
                reach = (-y - lift) // 2 + 2
            if area.spec.read_taps and area.spec.read_taps[b] is not None:
                far = (area.spec.words.leaves[-1] + 1 - area.spec.read_taps[b]) // 2
                read = max(addr + 18 + 2 * last + 2 * b + far,
                           9 + max(far, 2 * last - far))
            elif area.spec.south_read:
                read = max(addr + 17 + 2 * last + 2 * b, 8 + 2 * last)
            else:
                read = max(addr + 19 + 4 * last + 2 * b, 10 + 2 * last)
            yield (0, c.read_pins[name]), read + reach


def _rom(pack, q_rt, drop):
    """Bound all factory and replacement words at each physical bit pin."""
    c = pack.plan.c
    if not (getattr(c, "program", None) or {}).get("direct"):
        return
    values = tuple(c.program_pins.values())
    shape = program_bus.program_rom.Shape.circuit(c.program)
    x = 2 * pack.spans[0, values[0]].launch + shape.lift_span
    worst = _ABSENT
    for i, name in enumerate(c.program["address"]):
        px, pz = pack.sites[name]
        z = 6 * i - 2
        tap = q_rt[name] + 1
        if getattr(pack, "address_branch_drop", 0):
            tap += pack.address_branch_drop // 2
        elif name in getattr(pack, "lower_pins", {}):
            tap += (drop - program_bus.DIRECT_DROP) // 2 + 1
        inlet = tap + (px + 4 - x) // 2 + (pz + 2 - z) // 2
        worst = max(worst, inlet - z // 2)
    # Westward travel on both sides of a selected row totals depth + 1
    # RT, independently of the programmed address. Add the decoder, mask
    # and the actual three-turn output lift.
    for bit, node in enumerate(values):
        extra = 0
        if shape.strength:
            # The selected row drives a real masking subtractor. A
            # threshold chain then restores four distinct binary paths.
            # The binary tail merely crosses the conversion shelf.
            extra = (30, 28, 26, 18)[bit % 4] if bit < shape.width // 4 * 4 else 10
        yield (0, node), worst + shape.depth + 16 + pack.coord[0, node] + extra


def reserve_vertical(pack, blocks):
    """Budget whole inverter pairs for ingress while refining a route.

    This margin changes only the estimated arrivals used by the router.
    Physical coordinates come from the bank sockets. The margin is cleared
    before publishing and never becomes a checkpoint or voxel parameter.
    """
    if type(blocks) is not int or blocks < 0 or blocks % 4:
        raise ValueError("vertical reserve must be whole four-block inverter pairs")
    result = copy(pack)
    result.vertical_reserve = blocks
    return result


def launches(pack, *, q_rt=None):
    """Arrival of each state-derived launch, optionally with measured Q delays."""
    c = pack.plan.c
    enabled = getattr(c, "write_enable", {})
    q_rt = {name: (q_rt or {}).get(name, 8 if name in enabled else 4) for name in c.state}
    # A compute-only capture tree has no write deck or translated bank.
    drop = near_place.ingress_drop(pack) if hasattr(pack, "ingress") else 0
    drop += getattr(pack, "vertical_reserve", 0)
    extra = {}
    if program := getattr(c, "program", None):
        depth = program_bus.DIRECT_DROP if program.get("direct") else program_bus.ADDRESS_DROP
        depth += getattr(pack, "address_branch_drop", 0)
        extra.update(dict.fromkeys(program["address"], depth // 2))
    lower = set(getattr(pack, "lower_pins", {})) - set(getattr(pack, "branch_names", ()))
    elevated = getattr(pack.plan, "state_layers", {})
    starts = {
        (elevated.get(node, 0), node): q_rt[name] + 3 + (drop // 2 + 1 if name in lower else extra.get(name, 0))
        for name, node in c.state.items()
    }
    if getattr(c, "read_pins", None):
        for index, name in enumerate(getattr(c.partition, "toggles", ())):
            _, y, _ = near_place.toggle_position(pack, index)
            # The real copper readout, two turns, descending copy shaft
            # and copy reader end at the same contact as a register Q.
            q_rt[name] = 14 + y + near_place.toggle_lift(pack) + drop
            if storage_cut.sense(name) in c.read_pins:
                starts[0, c.read_pins[storage_cut.sense(name)]] = q_rt[name] + 4 + drop // 2
        starts.update(_banks(pack, q_rt, drop))
    starts.update(_rom(pack, q_rt, drop))
    return starts


class Paths(_Paths):
    """Physical upper-deck delay including each shelf crossing and D closure."""

    def __init__(self, pack, starts=None):
        self.p = pack
        self.pos = pack.coord
        self.seam = {k: s.launch for k, s in pack.spans.items()}
        self.bend = pack.turn
        heights = set(pack.plan.returns.values()) | {pack.plan.depth}
        gaps = (
            clustered.clearances(pack.plan)
            if min(heights) >= 6
            else dict.fromkeys(pack.plan.returns.values(), 4)
        )
        self.rise = [0]
        for level in range(pack.plan.depth):
            self.rise.append(self.rise[-1] + 2 + gaps.get(level, 0) // 2)
        self.delay = {k: 2 + gaps.get(k[0] - 1, 0) // 2 for k in pack.keys}
        self.starts = launches(pack) if starts is None else starts
        self.endpoints, self.capture = {}, {}
        enables = getattr(pack.plan.c, "write_enable", {})
        for name, node in pack.plan.c.next.items():
            key = pack.plan.end(name), node
            self.endpoints[key] = pack.left[key]
            self.capture[key] = 4
            if name in enables:
                we = key[0], enables[name]
                self.endpoints[we] = pack.left[we]
                self.capture[key] = self.capture[we] = 5
        self.arr, self.tail = {}, {}
        self.parameters()

    def arc(self, u, v):
        rise = self.rise[v[0]] - self.rise[u[0]]
        if hasattr(self.p, "mesh"):
            from .mesh_route import arc_rt
            return arc_rt(self.p, u, v) + rise - 2 * (v[0] - u[0])
        # The extra NAND wall torch replaces exactly one unit of travel:
        # all legitimate collector pins lie strictly behind its launch.
        delay = abs(self.seam[u] - self.pos[v]) + abs(self.pos[u] - self.seam[v]) + rise
        if getattr(self.p, "jogs", None):
            from .local_jog import penalty
            delay += penalty(self.p, u, 1, self.pos[v]) + penalty(self.p, v, 0, self.pos[u])
        return delay

    def egress(self, k, end):
        delay = abs(self.seam[k] - end) + self.capture[k]
        if getattr(self.p, "jogs", None):
            from .local_jog import penalty
            delay += penalty(self.p, k, 1, end)
        return delay

    def suffix(self, k):
        end = self.endpoints.get(k)
        fixed = self.egress(k, end) if end is not None else _ABSENT
        return max(
            fixed, max((self.arc(k, v) + self.tail[v] for v in self.p.sinks[k]), default=_ABSENT)
        )

    def lengths(self):
        return {
            k: self.arr[k] + self.egress(k, target)
            for k, target in self.endpoints.items()
        }

    def worst(self):
        return max(self.lengths().values(), default=0)

    def lower_bound(self):
        """A geometric lower bound given the actual fixed Q and D sockets.

        Propagate four signed projections of each source. Their maximum
        at D charges only the Manhattan distance, allowing all crossings
        and ignoring every bend or intermediate-gate restriction.
        """
        best = _ABSENT
        for dx, dz in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            arrival = {}
            for k in self.p.keys:
                if not self.p.sources[k]:
                    arrival[k] = self.starts.get(k, _ABSENT) - dx * self.seam[k] - dz * self.pos[k]
                else:
                    arrival[k] = max(arrival[u] + self.rise[k[0]] - self.rise[u[0]]
                                     for u in self.p.sources[k])
                if k in self.endpoints:
                    best = max(best, arrival[k] + dx * self.endpoints[k] + dz * self.pos[k]
                               + self.capture[k])
        return best


# Compare (arrival, occupied wire length) in that order. The wire term
# stays below 2**32 even if a route uses the full 512 x 512 x 64 deck.
_RT = 1 << 32


def _travel(starts, free, lower, upper, width, inverted=False, *, wire_only=False):
    """Minimum arrival and argmin at all reachable taps in linear time.

    For i <= t, the plane's complete occupied extent is
    max(t,upper)-min(i,lower), including off-path contacts. Its cost and
    the timing distance t-i separate into two terms. Scan each free
    interval in both directions. An inverting collector must launch
    strictly beyond every input, including the moving contact.
    """
    result = {}
    unit = 0 if wire_only else _RT
    for step in (1, -1):
        best = None
        reach = range(width) if step == 1 else range(width - 1, -1, -1)
        for t in reach:
            if not free & (1 << t):
                best = None
                continue
            if t in starts:
                left = -min(t, lower) if step == 1 else max(t, upper)
                trial = starts[t] - step * t * unit + left, t
                if not inverted and (best is None or trial < best):
                    best = trial
            if best is not None and (not inverted or (t > upper if step == 1 else t < lower)):
                right = max(t, upper) if step == 1 else -min(t, lower)
                option = best[0] + step * t * unit + right, best[1]
                if t not in result or option < result[t]:
                    result[t] = option
            if inverted and t in starts and (best is None or trial < best):
                best = trial
    return result


def _floor(width, wires, links, fixed):
    """Exact minimum wire length along one axis with all obstacles removed.

    Passing through a two-contact span clips the slope of its incoming
    convex cost to +/-1. Only the minimum and its attaining interval need
    survive. Off-path taps add absolute distances to intervals, with a
    new median interval as the minimizer.
    """
    cost, lo, hi = 0, 0, width - 1
    for i, pins in enumerate(wires):
        if i and links[i]:
            a, b = links[i]
            lo, hi = min(a, hi), max(b, lo)
            cost += hi - lo
        if not pins and i not in fixed:
            continue
        ends = sorted([lo, hi, *(v for pair in pins for v in pair)])
        n = len(pins)
        x = fixed.get(i, ends[n])
        cost += max(0, lo - x, x - hi)
        cost += sum(max(b, x) - min(a, x) for a, b in pins)
        lo, hi = x, fixed.get(i, ends[n + 1])
    return cost


class _Router(Paths):
    """Find a completely new path through the two planes of each layer.

    The dynamic-programming state is a real via, identified by the two
    consecutive lane numbers. A transition may take any clear collector
    interval, change to the drive plane and cross any free drive interval.
    Extra fanins and fanouts stay connected to their original neighbors.
    """

    def __init__(self, pack, starts=None):
        p = copy(pack)
        p.coord, p.turn = pack.coord.copy(), pack.turn.copy()
        super().__init__(p, starts)
        self.keepouts = terrace.keepouts(p)
        self.rows = [
            ([0] * p.grid[1 - d % 2], [0] * p.grid[1 - d % 2]) for d in range(p.plan.depth + 1)
        ]
        self.ranges = {}
        self.steps = 0
        for k in p.keys:
            for side in (0, 1):
                if k[0] or side:
                    self.mark(k, side)

    def _others(self, k, side, skip=None):
        adjacent = self.p.sinks[k] if side else self.p.sources[k]
        points = [self.pos[v] for v in adjacent if v != skip]
        if side and k in self.p.left:
            points.append(self.p.left[k])
        return points

    def mark(self, k, side):
        pts = [self.seam[k], *self._others(k, side)]
        lo, hi = min(pts), max(pts)
        row = self.rows[k[0]][side]
        bits = _bits(lo, hi)
        if row[self.pos[k]] & bits:
            raise ValueError(f"overlapping timing route at {k}")
        row[self.pos[k]] |= bits
        self.ranges[k, side] = lo, hi
        self.steps += hi - lo

    def _free(self, key, side, x, lo, hi, width):
        mask = self.rows[key[0]][side][x]
        if x == self.pos[key]:
            mask ^= _bits(*self.ranges[key, side])
        if lo > hi:
            return (1 << width) - 1 - mask
        a, b = _window(mask, lo, hi, width - 1)
        return _bits(a, b) if a <= b else 0

    def _lanes(self, key, prev, nxt, sources, sinks):
        """Intersect the legal extensions of all adjacent off-path wires."""
        p = self.p
        d = key[0]
        end = p.grid[1 - d % 2] - 1
        low, high = (self.pos[key], self.pos[key]) if key in p.fixed else (0, end)
        intervals = []
        for side, others in ((1, sources), (0, sinks)):
            for u in others:
                t = self.seam[u]
                occupied = self.rows[u[0]][side][self.pos[u]] ^ _bits(*self.ranges[u, side])
                a, b = _window(occupied, t, t, end)
                if not side and self.bend.get(u, 0):
                    if self.bend[u] > 0:
                        b = min(b, t - 1)
                    else:
                        a = max(a, t + 1)
                low, high = max(low, a), min(high, b)
                taps = [t, *self._others(u, side, key)]
                intervals.append((min(taps), max(taps)))
        # A sibling and the moving lane would share the same crossing
        # regardless of the eventual position of the adjoining path node.
        blocked = set()
        if prev is not None:
            blocked.update(self.pos[u] for u in p.sinks[prev] if u != key)
        if nxt is not None:
            blocked.update(self.pos[u] for u in p.sources[nxt] if u != key)
        before = self.keepouts.get(d - 1)
        after = self.keepouts.get(d)
        for x in range(low, high + 1):
            if x in blocked:
                continue
            if before and any((x, self.pos[u]) in before for u in sources):
                continue
            if after and any((self.pos[u], x) in after for u in sinks):
                continue
            yield x, sum(max(x, b) - min(x, a) for a, b in intervals)

    def trace(self, k):
        route = [k]
        while k[0] > 1:
            k = max(self.p.sources[k], key=lambda u: self.arr[u] + self.arc(u, k))
            route.append(k)
        route.reverse()
        return route

    def reroute(self, route, limit, *, wire_only=False):
        """Return a legal chain. Keep off-path loads within their available slack."""
        front = {}
        frames = []
        winner = None
        for i, key in enumerate(route):
            d = key[0]
            width = self.p.grid[d % 2]
            prev = route[i - 1] if i else None
            nxt = route[i + 1] if i + 1 < len(route) else None
            sources = [u for u in self.p.sources[key] if u != prev]
            sinks = [v for v in self.p.sinks[key] if v != nxt]
            inputs, outputs = self._others(key, 0, prev), self._others(key, 1, nxt)
            lo, hi = min(inputs, default=width), max(inputs, default=-1)
            left, right = min(outputs, default=width), max(outputs, default=-1)
            blocked = self.keepouts.get(d, ())
            inverted = bool(self.bend.get(key))
            cap = max(
                limit,
                self.arr[key]
                + max((self.tail[v] + self.arc(key, v) for v in sinks), default=_ABSENT),
            )
            frame = array("i", [-1]) * (width * self.p.grid[1 - d % 2])
            following = {}
            for x, extra in self._lanes(key, prev, nxt, sources, sinks):
                if prev is not None and x not in front:
                    continue
                collect = self._free(key, 0, x, lo, hi, width)
                drive = self._free(key, 1, x, left, right, width)
                if not collect & drive:
                    continue
                initial = front[x] if prev is not None else {lo: 0 if wire_only else _ABSENT * _RT}
                incoming = _travel(initial, collect, lo, hi, width, inverted, wire_only=wire_only)
                if not incoming:
                    continue
                up = down = out_up = out_down = _ABSENT
                for u in sources:
                    cost = self.arr[u] + abs(self.seam[u] - x)
                    up = max(up, cost - self.pos[u])
                    down = max(down, cost + self.pos[u])
                for v in sinks:
                    cost = self.tail[v] + abs(self.seam[v] - x) + self.delay[v]
                    out_up = max(out_up, cost - self.pos[v])
                    out_down = max(out_down, cost + self.pos[v])
                if key in self.endpoints:
                    target = self.endpoints[key]
                    delay = self.capture[key]
                    out_up, out_down = max(out_up, delay - target), max(out_down, delay + target)
                launches_at = {}
                for t, (val, prior) in incoming.items():
                    if not drive & (1 << t):
                        continue
                    arrive = 0 if wire_only else max(val // _RT, up + t, down - t) + self.delay[key]
                    tail = 0 if wire_only else max(out_up + t, out_down - t)
                    wire = val % _RT + extra
                    if nxt is None:
                        wire += max(t, right) - min(left, t)
                        score = arrive + tail, wire, x, t, prior
                        if winner is None or score < winner:
                            winner = score
                    elif wire_only or arrive + tail <= cap:
                        launches_at[t] = arrive * _RT + wire
                if not launches_at:
                    continue
                outgoing = _travel(launches_at, drive, left, right, width, wire_only=wire_only)
                for dest, (score, t) in outgoing.items():
                    if (dest, x) in blocked:
                        continue
                    following.setdefault(dest, {})[x] = score
                    frame[x * width + dest] = incoming[t][1] * width + t
            frames.append(frame)
            front = following
            if nxt is not None and not front:
                return {}
        if winner is None:
            return {}
        _, _, x, t, prior = winner
        changes = {}
        for i in range(len(route) - 1, -1, -1):
            key = route[i]
            bend = 0
            if self.bend.get(key):
                bend = 1 if t > prior else -1
            if (x, t, bend) != (self.pos[key], self.seam[key], self.bend.get(key, 0)):
                changes[key] = x, t, bend
            if i:
                width = self.p.grid[route[i - 1][0] % 2]
                slot = frames[i - 1][prior * width + x]
                if slot < 0:
                    raise ValueError("missing predecessor in timing traceback")
                x = prior
                prior, t = divmod(slot, width)
        return changes

    def potential(self, route):
        """Upper bound on saved steps, including all neighboring tap changes."""
        actual = 0
        wires = [[[] for _ in route] for _ in range(2)]
        links = [[None] * len(route) for _ in range(2)]
        fixed = [{}, {}]
        for i, key in enumerate(route):
            axis = key[0] % 2
            if key in self.p.fixed:
                fixed[1 - axis][i] = self.pos[key]
            for side, peers in ((0, self.p.sources[key]), (1, self.p.sinks[key])):
                low, high = self.ranges[key, side]
                actual += high - low
                j = i + (1 if side else -1)
                skip = route[j] if 0 <= j < len(route) else None
                taps = self._others(key, side, skip)
                if taps:
                    term = min(taps), max(taps)
                    if skip is not None:
                        links[axis][max(i, j)] = term
                    else:
                        wires[axis][i].append(term)
                for u in peers:
                    if u != skip:
                        low, high = self.ranges[u, 1 - side]
                        actual += high - low
                        rem = [self.seam[u], *self._others(u, 1 - side, key)]
                        wires[1 - axis][i].append((min(rem), max(rem)))
        required = sum(_floor(self.p.grid[i], wires[i], links[i], fixed[i]) for i in range(2))
        return actual - required

    def wire_routes(self):
        """Cover the deck with disjoint paths, joining the most expensive arcs first."""
        edges = []
        for v in self.p.keys:
            if v[0] < 2:
                continue
            for u in self.p.sources[v]:
                private = 0
                for key, side, skip in ((u, 1, v), (v, 0, u)):
                    lo, hi = self.ranges[key, side]
                    rem = [self.seam[key], *self._others(key, side, skip)]
                    private += hi - lo - max(rem) + min(rem)
                edges.append((-private, -self.arc(u, v), u, v))
        placed, follows = set(), {}
        for _, _, u, v in sorted(edges):
            if v not in placed and u not in follows:
                follows[u] = v
                placed.add(v)
        routes = []
        for key in self.p.keys:
            if not key[0] or key in placed:
                continue
            path = [key]
            while path[-1] in follows:
                path.append(follows[path[-1]])
            if len(path) > 1 and (gain := self.potential(path)) > 0:
                routes.append((-gain, path))
        return [path for _, path in sorted(routes)]

    def edit(self, changes, *, update=True):
        """Update all changed intervals and only their affected timing cones."""
        p = self.p
        affected = set()
        undo = {}
        for key in changes:
            undo[key] = self.pos[key], self.seam[key], self.bend.get(key, 0)
            affected.update(((key, 0), (key, 1)))
            affected.update((u, 1) for u in p.sources[key])
            affected.update((v, 0) for v in p.sinks[key])
        for key, side in affected:
            low, high = self.ranges[key, side]
            self.rows[key[0]][side][self.pos[key]] ^= _bits(low, high)
            self.steps -= high - low
        for key, (x, t, bend) in changes.items():
            self.pos[key], self.seam[key] = x, t
            if bend:
                self.bend[key] = bend
        for key, side in affected:
            self.mark(key, side)
        if not update:
            return undo
        for direction, adjacent, values, calc in (
            (1, p.sinks, self.arr, self.prefix),
            (-1, p.sources, self.tail, self.suffix),
        ):
            dirty = [set() for _ in self.rows]
            for k in changes:
                dirty[k[0]].add(k)
                if adjacent[k]:
                    dirty[k[0] + direction].update(adjacent[k])
            for d in range(len(dirty))[::direction]:
                for k in dirty[d]:
                    value = calc(k)
                    if values[k] != value:
                        values[k] = value
                        if adjacent[k]:
                            dirty[d + direction].update(adjacent[k])
        return undo

    def _slide(self, key, guard):
        """Remove detours for one contact without increasing the critical envelope.

        At a fixed lane x, the two timing envelopes have the form
        max(A+t,B-t) and max(C+t,D-t). Their sum below the deadline
        defines a single allowed interval for t. Within each legal
        polarity the wire minimum is a clipped median of the four ends.
        """
        p = self.p
        src, dst = p.sources[key], p.sinks[key]
        if not src or not (dst or key in self.endpoints):
            return False
        inputs, outputs = self._others(key, 0), self._others(key, 1)
        a, b = min(inputs), max(inputs)
        c, e = min(outputs), max(outputs)
        _, med_a, med_b, _ = sorted((a, b, c, e))
        current = self.pos[key], self.seam[key], self.bend.get(key, 0)
        old_x, old_t, turn = current
        preferred = min(med_b, max(med_a, old_t))
        own = max(b, old_t) - min(a, old_t) + max(e, old_t) - min(c, old_t)
        lowest = max(b, preferred) - min(a, preferred) + max(e, preferred) - min(c, preferred)
        old_length = own
        for side, others in ((1, src), (0, dst)):
            for u in others:
                lo, hi = self.ranges[u, side]
                old_length += hi - lo
                taps = [self.seam[u], *self._others(u, side, key)]
                lowest += max(taps) - min(taps)
        if lowest >= old_length:
            return False
        width = p.grid[key[0] % 2]
        old_delay = self.prefix(key) + self.suffix(key)
        limit = max(old_delay, guard) - self.delay[key]
        best, take = (old_length, old_delay, 0), current
        lowest = max(b, preferred) - min(a, preferred) + max(e, preferred) - min(c, preferred)
        for x, extra in self._lanes(key, None, None, src, dst):
            if lowest + extra > best[0]:
                continue
            lo, hi = 0, width - 1
            for side, low, high in ((0, a, b), (1, c, e)):
                mask = self.rows[key[0]][side][x]
                if x == old_x:
                    mask ^= _bits(*self.ranges[key, side])
                lower, upper = _window(mask, low, high, width - 1)
                lo, hi = max(lo, lower), min(hi, upper)
                if lo > hi:
                    break
            if lo > hi:
                continue
            up = down = out_up = out_down = _ABSENT
            for u in src:
                cost = self.arr[u] + abs(self.seam[u] - x)
                up = max(up, cost - self.pos[u])
                down = max(down, cost + self.pos[u])
            for v in dst:
                cost = self.tail[v] + abs(self.seam[v] - x) + self.delay[v]
                out_up = max(out_up, cost - self.pos[v])
                out_down = max(out_down, cost + self.pos[v])
            if key in self.endpoints:
                end = self.endpoints[key]
                delay = self.capture[key]
                out_up, out_down = max(out_up, delay - end), max(out_down, delay + end)
            if max(up + out_down, down + out_up) > limit:
                continue
            lo = max(lo, (down + out_down - limit + 1) // 2)
            hi = min(hi, (limit - up - out_up) // 2)
            for sign in (-1, 1) if turn else (0,):
                first = max(lo, b + 1) if sign > 0 else lo
                last = min(hi, a - 1) if sign < 0 else hi
                if first > last:
                    continue
                t = min(last, max(first, preferred))
                length = extra + max(b, t) - min(a, t) + max(e, t) - min(c, t)
                cost = max(up + t, down - t) + max(out_up + t, out_down - t)
                score = length, cost + self.delay[key], abs(x - old_x) + abs(t - old_t)
                if score < best:
                    best, take = score, (x, t, sign)
        if take == current:
            return False
        self.edit({key: take}, update=False)
        return True

    def trim(self, reverse=False):
        """One level-ordered wire sweep. Arrival on the processed side is exact."""
        before, peak = self.steps, self.worst()
        updated = 0
        order = reversed(self.p.keys) if reverse else self.p.keys
        for key in order:
            updated += self._slide(key, peak - 90)
            if reverse:
                self.tail[key] = self.suffix(key)
            else:
                self.arr[key] = self.prefix(key)
        self.parameters()
        if self.steps > before or self.worst() > peak:
            raise ValueError("wire sweep exceeded its physical timing or length budget")
        return updated

    def finish(self):
        p = self.p
        p.spans = {}
        for k in p.keys:
            t = self.seam[k]
            lo, hi = self.ranges[k, 1]
            if k[0]:
                a, b = self.ranges[k, 0]
                lo, hi = min(lo, a), max(hi, b)
            bend = self.bend.get(k, 0)
            gate = p.plan.rows[k[0]][k[1]]
            if (
                not 0 <= lo <= hi < p.grid[k[0] % 2]
                or not 0 <= self.pos[k] < p.grid[1 - k[0] % 2]
                or k in p.fixed
                and self.pos[k] != p.fixed[k]
                or not k[0]
                and k in p.left
                and t != p.left[k]
                or abs(bend) != int(bool(gate and gate.inv))
                or bend
                and any((t - self.pos[u]) * bend <= 0 for u in p.sources[k])
            ):
                raise ValueError(f"invalid optimized contact {k}")
            p.spans[k] = Span(lo, hi, t - bend, t)
        p.length = sum(s.hi - s.lo + 1 for s in p.spans.values())
        p.validate()
        terrace.clear(p, replay=True)
        return p


def repair_caps(pack, *, slack_rt=4, budget_s=10):
    """Free folded return actuators without changing fixed grid contacts.

    Extend each shelf keepout to the side torch beside its trapdoor. First
    reroute the two crossing nets together, then expand their path by one
    neighbor or back to its driving launch. Jointly solve the remaining
    coupled crossings in small windows. An infeasible cap simply keeps its
    observer return. The ordinary register keepouts are never relaxed.
    """
    from . import negotiated, sat_route

    if (
        type(slack_rt) is not int or slack_rt < 0 or type(budget_s) not in (int, float)
        or not isfinite(budget_s) or budget_s <= 0
    ):
        raise ValueError("expected nonnegative timing slack and positive routing budget")
    worker = _Router(pack)
    p = worker.p
    p.guard_caps = True
    worker.keepouts = terrace.keepouts(p)
    vias = terrace.crossings(p)
    p.guard_caps = False

    def blocked(candidate):
        return [
            (a, b) for (a, b), mask in vias.items()
            if (candidate.coord[b], candidate.coord[a]) in mask
        ]

    before = blocked(p)
    limit = worker.worst() + slack_rt
    for a, b in before:
        prefixes = [[a], *([u, a] for u in p.sources[a]), worker.trace(a)]
        suffixes = [[b], *([b, v] for v in p.sinks[b])]
        for route in (left + right for left in prefixes for right in suffixes):
            changes = worker.reroute(route, worker.worst() + 3)
            if not changes:
                continue
            undo = worker.edit(changes)
            if worker.worst() <= limit:
                break
            worker.edit(undo)
    result = worker.finish()
    residual = len(blocked(result))
    if residual:
        for radius, reach, depth in ((1, 2, 0), (2, 4, 1), (3, 6, 2), (5, 8, 3), (8, 14, 4)):
            trial = copy(result)
            trial.guard_caps = True
            try:
                sat_route.legalize(
                    trial, radius, budget_s=budget_s, window=(reach, depth), blocked_vias=vias,
                )
            except (negotiated.Congested, TimeoutError):
                continue
            if Paths(trial).worst() <= limit:
                result = trial
                break
    remaining = len(blocked(result))
    result.guard_caps = not remaining
    terrace.clear(result, replay=True)
    result.cap_repair = dict(before=len(before), after_paths=residual, remaining=remaining)
    return result


def _cost(lengths, threshold, wire):
    return (max(lengths.values()), sum(max(0, v - threshold) ** 2 for v in lengths.values()), wire)


def improve(pack, *, rounds=96, q_rt=None, wire_only=False):
    """Improve a copy of the routed compute deck, preserving the ingress grid.

    Each candidate replaces a whole critical path. The exact forward and
    backward timing cones are refreshed before accepting it, including
    every reconvergent off-path input. A failed move is restored in place.
    """
    if type(rounds) is not int or rounds < 1 or not pack.plan.c.next:
        raise ValueError("cluster timing needs registered outputs and a positive round count")
    pack.validate()
    worker = _Router(pack, launches(pack, q_rt=q_rt))
    initial, count = worker.worst(), worker.steps
    lower = worker.lower_bound()
    lengths = worker.lengths()
    attempted = set()
    wire_routes = worker.wire_routes() if wire_only else []
    accepted = moves = 0
    for _ in range(rounds):
        peak = max(lengths.values())
        if wire_only:
            if len(attempted) >= len(wire_routes):
                break
            route = wire_routes[len(attempted)]
            signature = route[0]
        else:
            for target in sorted(lengths, key=lambda k: (-lengths[k], k)):
                if lengths[target] < max(lower, peak - 130):
                    break
                route = worker.trace(target)
                signature = tuple((k, worker.pos[k], worker.seam[k]) for k in route)
                if signature not in attempted:
                    break
            else:
                break
            if lengths[target] < max(lower, peak - 130):
                break
        attempted.add(signature)
        changes = worker.reroute(route, max(lower, peak - 70), wire_only=wire_only)
        if not changes:
            continue
        threshold = max(0, peak - 150)
        baseline = _cost(lengths, threshold, worker.steps)
        undo = worker.edit(changes)
        trial = worker.lengths()
        score = _cost(trial, threshold, worker.steps)
        if wire_only:
            better = score[0] <= initial and (score[2], *score[:2]) < (baseline[2], *baseline[:2])
        else:
            better = score < baseline and worker.steps <= count + 24 * (initial - score[0])
        if better:
            accepted += 1
            moves += len(changes)
            lengths = trial
        else:
            worker.edit(undo)
    slides = worker.trim() + worker.trim(reverse=True)
    result = worker.finish()
    check = Paths(result, worker.starts)
    if check.lengths() != worker.lengths() or check.worst() > initial:
        raise ValueError("incremental route timing differed from independent recomputation")
    result.cluster_timing = dict(
        model="clustered-signal-paths-1",
        wire_only=wire_only,
        before_rt=initial,
        after_rt=check.worst(),
        geometric_min_rt=lower,
        before_steps=count,
        after_steps=worker.steps,
        attempts=len(attempted),
        accepted=accepted,
        moved_contacts=moves,
        wire_slides=slides,
    )
    return result
