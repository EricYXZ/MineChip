"""Local, geometry-only escape paths for the exposed faces of a routed die."""

from __future__ import annotations

from collections import Counter
from heapq import heappop, heappush
from itertools import product
from types import SimpleNamespace

from .. import lvs


POST = lvs.WALL
BRACE = "gray_stained_glass"
GLASS = "light_blue_stained_glass"
METAL = "cyan_concrete"
FACES = {v: k for k, v in lvs.SIDE.items()}
DIRS = tuple(lvs.SIDE.values())
MECHANISMS = {lvs.BULB, lvs.TRAP, lvs.LAMP, lvs.RAIL, POST, "observer"}
move = lvs.shift


def check(ok, message):
    if not ok:
        raise ValueError(message)


def reverse(d):
    return tuple(-v for v in d)


def chunk(p):
    return p[0] // 16, p[2] // 16


def axis(d):
    return 0 if d[0] else 2


def exterior(layout, point):
    """A flush face can cross the Core. Reject that site before committing a path."""
    core = layout.get("core")
    return not core or any(v < lo or v > hi for v, lo, hi in
                           zip(point, core["low"], core["high"], strict=True))


def _material(raw):
    return raw.partition("[")[0]


def _diode(d):
    return "repeater[delay=1,facing=" + FACES[reverse(d)] + "]"


def _supporting_source(blocks, p):
    for d in lvs.DIRECTIONS:
        q = move(p, d)
        raw = blocks.get(q)
        if raw is None:
            continue
        kind = _material(raw)
        if kind in lvs.TORCH and d == lvs.DOWN:
            return True
        if (
            kind in lvs.DIODES | {"observer"}
            and lvs.FACING[lvs.parse(raw)[1].get("facing", "north")] == d
        ):
            return True
        if kind == "lever":
            attrs = lvs.parse(raw)[1]
            normal = {
                "ceiling": lvs.DOWN,
                "floor": lvs.UP,
                "wall": lvs.SIDE[attrs.get("facing", "north")],
            }
            if normal[attrs.get("face", "wall")] == d:
                return True
    return False


class Routing:
    """Transactional overlays on the original material, in world coordinates."""

    def __init__(self, layout, protected, *, height=None):
        self.layout = layout
        self.b = {tuple(row[:3]): row[3] for row in layout["blocks"]}
        check(len(self.b) == len(layout["blocks"]), "overlapping bare voxels")
        self.low, self.high = tuple(layout["low"]), tuple(layout["high"])
        self.tickets = {chunk(p) for p in self.b}
        self.protected = protected
        self.changed = {}
        self.removed = set()
        self.links = []
        self.routes = []
        self.pads = [dict(d) for d in layout["pads"]]
        self.owners = {}
        for name, reg in layout.get("registers", {}).items():
            for key in ("branch", "feedback", "q"):
                if key in reg:
                    self.owners[tuple(reg[key])] = name
                    break
        self.branches = {}
        self.y = height if height is not None else max(pin["contact"][1] for pin in self.pads)
        self.heads = {
            (p["socket"][0], self.y, p["socket"][2])
            for p in self.pads if p["kind"] != "output" and p["contact"][1] < self.y
        }
        self.openings = set()
        self.column_faces = set()

    def remove(self, p):
        check(p in self.b and p not in self.changed, "overwritten bare terminal")
        check(p not in self.protected, "terminal intersects a program contact")
        self.removed.add(p)
        return self.b.pop(p)

    def free(self, p, margin=0):
        return (
            p not in self.b
            and p not in self.openings
            and p not in self.protected
            and chunk(p) in self.tickets
            and -64 <= p[1] <= 319
            and all(a-margin <= u <= b+margin for u, a, b in zip(p, self.low, self.high, strict=True))
        )

    def add(self, p, state, role="package_route"):
        check(self.free(p, int(role in ("package_wall", "package_column"))), f"package contact unavailable at {p}")
        self.b[p] = state
        self.changed[p] = [*p, state, "IO", role]

    def edge(self, d):
        i = axis(d)
        return (self.high if d[i] > 0 else self.low)[i] + (d[i] if d in self.column_faces else 0)

    def _column_inputs(self, inputs, outputs):
        """Protect a branching socket by restoring power at the exact old switch.

        For a gate at the very edge there may be no replaceable private
        diode. An exterior pulse column preserves every fanout of that old
        mounting block. Its top hinge sees only the neighboring new lever.
        """
        for pad in inputs:
            normal = lvs.SIDE[pad["facing"]]
            socket = tuple(pad["socket"])
            reader = move(socket, normal, -1)
            q = move(reader, normal, -1)
            if (pad["contact"][1] < self.y and (
                    _material(self.b.get(reader, "air")) != "repeater"
                    or not lvs.conductor(_material(self.b.get(q, "air"))))):
                self.column_faces.add(normal)
        if not self.column_faces:
            return inputs
        check(not self.layout.get("distributed_io") and
              not any(lvs.SIDE[p["facing"]] in self.column_faces for p in outputs),
              "a branching input needs a separate accessible face")
        targets = {}
        for pad in inputs:
            n = lvs.SIDE[pad["facing"]]
            if n in self.column_faces:
                b = move(tuple(pad["contact"]), n)
                head = (b[0], self.y, b[2])
                check(head not in targets and self.y - b[1] >= 2, "stacked branching socket")
                targets[head] = (pad, n, b)
        for head in sorted(targets):
            pad, n, bulb = targets[head]
            reader, end = tuple(pad["contact"]), tuple(pad["socket"])
            tangent = (0, 0, 1) if n[0] else (1, 0, 0)
            choices = []
            for sign in (-1, 1):
                contact = move(head, tangent, sign)
                socket = move(contact, n, -1)
                if not self.free(contact, 1) or not self.free(socket):
                    continue
                if any(move(contact, d) in targets and move(contact, d) != head for d in DIRS):
                    continue
                if any(sum(abs(a-b) for a,b in zip(contact, p["contact"], strict=True)) < 2
                       for p in self.pads):
                    continue
                choices.append((contact, socket))
            check(choices, f"no exclusive column trigger at {head}")
            contact, socket = choices[0]
            bed = move(reader, lvs.DOWN)
            if self.free(bed):
                self.add(bed, GLASS, "package_column")
            else:
                check(lvs.glass(_material(self.b.get(bed, "air"))), "blocked column support")
            self.remove(reader)
            self.add(reader, f"comparator[mode=compare,facing={FACES[n]}]", "package_column")
            self.add(bulb, lvs.BULB, "package_column")
            for y in range(bulb[1]+1, self.y):
                self.add((bulb[0], y, bulb[2]), "observer[facing=up]", "package_column")
            self.add(head, f"iron_trapdoor[half=bottom,facing={FACES[n]}]", "package_column")
            self.add(socket, METAL, "package_column")
            self.add(contact, f"lever[face=wall,facing={FACES[n]}]", "package_column")
            observer = move(bulb, lvs.UP)
            coords = dict(contact=contact, socket=socket, launch=contact, cap=socket, source=head,
                          head=head, observer=observer, receiver=bulb, reader=reader, destination=end)
            self.links.append(dict(kind=pad["kind"], name=pad["name"], actuator=FACES[n],
                                   feed="column", **{k: list(v) for k,v in coords.items()}))
            self.finish(pad, contact, socket, n, "column", self.y - bulb[1],
                        [contact, socket, socket, head, head, observer, bulb, end])
        return [p for p in inputs if lvs.SIDE[p["facing"]] not in self.column_faces]

    def finish(self, pad, new, socket, d, mode, delay, points, old_delay=0):
        check(
            new[1] == self.y and socket[1] == self.y and new[axis(d)] == self.edge(d),
            f"pad is not coplanar or exterior at {new}",
        )
        opening = move(new, d)
        check(opening not in self.b, "inaccessible pad")
        self.openings.add(opening)
        self.routes.append(
            dict(
                kind=pad["kind"],
                name=pad["name"],
                old_contact=list(pad["contact"]),
                old_socket=list(pad["socket"]),
                contact=list(new),
                socket=list(socket),
                facing=FACES[d],
                mode=mode,
                delay_rt=delay,
                delta_rt=delay - old_delay,
                points=list(map(list, points)),
            )
        )
        pad.update(contact=list(new), socket=list(socket), facing=FACES[d])

    def _launches(self, top, normal, tangent, preference):
        """Use a horizontal hinge where possible, including at a bare-die corner."""
        for feed, sign in product(("direct", "side", "below"), (preference, -preference)):
            d = tuple(v * sign for v in tangent)
            head = move(top, lvs.UP) if feed == "below" else top
            door = move(head, d)
            directions = (d,) if feed == "below" else (d, reverse(normal), normal)
            # A side-fed hinge may turn immediately at the cap. This
            # allows a two-cell setback without bracing an empty chunk
            # on the far side of the original control line.
            pairs = [(v, v) for v in directions]
            if feed == "side":
                pairs.extend((v, lead) for v in directions for lead in directions
                             if axis(v) != axis(lead))
            for tap, lead in pairs:
                cap = door if feed == "direct" else move(door, lvs.DOWN if feed == "below" else tap)
                launch = move(cap, lead)
                socket = move(launch, lead)
                for face in (normal, reverse(d), d, reverse(normal)):
                    contact = move(socket, face)
                    if contact[axis(face)] != self.edge(face) or contact == launch:
                        continue
                    if move(contact, face) in self.b:
                        continue
                    if any(other != top and any(
                        move(other, v) in (socket, cap, launch, door) for v in DIRS
                    ) for other in self.heads):
                        continue
                    yield feed, d, head, door, cap, launch, socket, contact, face, lead

    def _dense_drop(self, pad, turn=None, *, trim=None, stride=2):
        """Fit a two-pitch input row using a common line of passive side arms.

        Move the shaft one step inward along an uninterrupted two-diode
        intake. Each lever's own strong mounting block operates the door
        immediately below it. The old first diode becomes the receiver and
        the former landing is replaced by a unity comparator. The second
        diode and every later load keep their original physical positions.
        """
        old, base = tuple(pad["contact"]), tuple(pad["socket"])
        normal = lvs.SIDE[pad["facing"]]
        if move(old, normal, -1) != base or self.y < base[1] + 4:
            return False
        first, landing, second = (move(base, normal, -i) for i in (1, 2, 3))
        for q in (() if trim else (first,) if turn else (first, second)):
            kind, properties = lvs.parse(self.b.get(q, "air"))
            if (kind != "repeater" or properties.get("facing", "north") != pad["facing"]
                    or properties.get("delay", "1") != "1"):
                return False
        if not lvs.conductor(_material(self.b.get(landing, "air"))):
            return False
        if trim:
            bulb, reader, land = trim.receiver, trim.reader, trim.destination
            if trim.face is not None:
                normal = trim.face
            reader_direction = tuple(a - b for a, b in zip(land, reader, strict=True))
        elif turn:
            # A second switch might be stacked at the same X/Z. Receive on
            # an adjacent line, turn along the face, then enter the old
            # diode from its original direction. Keep the real first load.
            bulb, reader, land = (move(q, turn, stride) for q in (first, base, old))
            reader_direction = normal
        else:
            bulb, reader, land = first, landing, second
            reader_direction = reverse(normal)
        contact = bulb[0] + 2 * normal[0], self.y, bulb[2] + 2 * normal[2]
        if any(pin is not pad and pin["contact"][1] == self.y
               and sum(abs(a - b) for a, b in zip(contact, pin["contact"], strict=True)) < 2
               for pin in self.pads):
            return False
        socket = move(contact, normal, -1)
        door = move(socket, lvs.DOWN)
        head = move(door, normal, -1)
        observer = move(bulb, lvs.UP)
        support = move(reader, lvs.DOWN)
        lateral = (0, 0, 1) if normal[0] else (1, 0, 0)
        parts = {
            contact: f"lever[face=wall,facing={FACES[normal]}]",
            socket: METAL,
            door: f"iron_trapdoor[half=bottom,facing={FACES[normal]}]",
            observer: "observer[facing=up]",
        }
        required_supports = [support]
        if turn:
            for i in range(1, stride):
                elbow = move(old, turn, i)
                parts[elbow] = _diode(reverse(turn))
                required_supports.append(move(elbow, lvs.DOWN))
            parts[land] = METAL
            required_supports.append(move(base, lvs.DOWN))
        for q in required_supports:
            if q not in self.b:
                parts[q] = GLASS
            elif not lvs.glass(_material(self.b[q])):
                return False
        if move(head, lvs.UP) in self.b or any(move(door, k) in self.b for k in lvs.DIRECTIONS):
            return False
        for y in range(observer[1] + 1, head[1] + 1):
            q = (head[0], y, head[2])
            arms = []
            for d in (lateral, normal):
                if d == normal and y == head[1]:
                    continue
                ends = [move(q, d, sign) for sign in (1, -1)]
                states = [_material(self.b.get(p, "air")) for p in ends]
                if d == normal and all(
                    s in ("air", "repeater", "redstone_torch", "redstone_wall_torch") for s in states
                ):
                    continue
                for p, state in zip(ends, states, strict=True):
                    if state == "air":
                        parts[p] = BRACE
                    elif not (lvs.glass(state) or lvs.conductor(state)):
                        return False
                arms.extend([FACES[d], FACES[reverse(d)]])
            parts[q] = POST + "[" + ",".join(f + "=low" for f in sorted(arms)) + ",up=false]"
        if turn:
            if not self.free(bulb) or not self.free(reader) or _supporting_source(self.b, bulb):
                return False
            # An adjacent strongly powered landing also powers a bulb
            # through the side. A shifted shaft must avoid that old load.
            for d in lvs.DIRECTIONS:
                neighbor = move(bulb, d)
                material = _material(self.b.get(neighbor, "air"))
                if material in lvs.TORCH or (lvs.conductor(material)
                                             and _supporting_source(self.b, neighbor)):
                    return False
        stood = getattr(trim, "socket", False)
        if not all(self.free(p, int((stood or trim is None) and raw == BRACE and not self.layout.get("distributed_io")))
                   for p, raw in parts.items()):
            return False
        for q in (trim.removed if trim else (old, base) if turn else (old, base, bulb, reader)):
            self.remove(q)
        for p, raw in parts.items():
            self.add(p, raw, "package_wall")
        self.add(bulb, lvs.BULB, "package_wall")
        self.add(reader, f"comparator[mode=compare,facing={FACES[reverse(reader_direction)]}]",
                 "package_wall")
        if turn:
            self.add(old, METAL, "package_wall")
            self.add(base, _diode(reverse(normal)), "package_wall")
        coords = dict(contact=contact, socket=socket, launch=contact, cap=socket, source=door,
                      head=head, observer=observer, receiver=bulb, reader=reader, destination=land)
        self.links.append(dict(kind=pad["kind"], name=pad["name"], actuator=FACES[normal],
                               feed="lever", **({"toe": "socket" if stood else "elbow" if trim.face else "trim"}
                                                if trim else {"toe": "turn"} if turn else {}),
                               **{k: list(v) for k, v in coords.items()}))
        points = [contact, socket, socket, door, head, observer, bulb, land]
        if turn:
            points.extend((old, first))
        self.finish(pad, contact, socket, normal, "wall", stride + 2 if turn else 2, points,
                    trim.delay if trim else 0 if turn else 1)
        if trim and not stood:
            self.routes[-1]["trimmed"] = True
        return True

    def _socket_drop(self, pad):
        """Turn a lever around its original landing on a narrow edge."""
        old, base = tuple(pad["contact"]), tuple(pad["socket"])
        old_face = lvs.SIDE[pad["facing"]]
        reader = move(base, old_face, -1)
        land = move(reader, old_face, -1)
        kind, props = lvs.parse(self.b.get(reader, "air"))
        if (kind != "repeater" or props.get("delay", "1") != "1"
                or props.get("facing", "north") != pad["facing"]):
            return False
        for face in DIRS:
            if move(base, face, 2)[axis(face)] != self.edge(face):
                continue
            spec = SimpleNamespace(receiver=base, reader=reader, destination=land, face=face,
                                   socket=True, delay=1, removed=(old, base, reader))
            if self._dense_drop(pad, trim=spec):
                return True
        return False

    def _offset_drop(self, pad, lateral):
        """Look for an open shaft beside a stack, nearest physical landing first."""
        old = tuple(pad["contact"])
        i = axis(lateral)
        limit = max(old[i] - self.low[i], self.high[i] - old[i])
        for stride in range(2, limit + 1):
            for turn in (reverse(lateral), lateral):
                outer = move(old, turn, stride)
                if not self.low[i] <= outer[i] <= self.high[i]:
                    continue
                if not self.free(outer) or not self.free((outer[0], self.y, outer[2])):
                    continue
                if self._dense_drop(pad, turn, stride=stride):
                    return True
        return False

    def drop(self, pad, *, trim=None):
        """Drive a single wall from the lever. Reuse the original first landing."""
        old, base = tuple(pad["contact"]), tuple(pad["socket"])
        normal = lvs.SIDE[pad["facing"]]
        if old[1] == self.y:
            return self.finish(pad, old, base, normal, "keep", 0, [old, base])
        check(
            old[1] + 2 <= self.y and move(old, normal, -1) == base,
            "wall input needs a wall-mounted lever",
        )
        if trim:
            base = trim.receiver
        reader = move(base, normal, -1)
        land = move(reader, normal, -1)
        diode = lvs.parse(self.b.get(reader, "air"))
        check(
            diode[0] == "repeater"
            and diode[1].get("facing", "north") == pad["facing"]
            and lvs.conductor(_material(self.b.get(land, "air"))),
            f"no first-stage power landing at {old}",
        )
        check(
            _material(self.b[old]) == "lever" and lvs.conductor(_material(self.b[base])),
            "invalid input socket",
        )
        initial_delay = trim.delay if trim else int(diode[1].get("delay", "1"))
        observer = move(base, lvs.UP)
        top = (base[0], self.y, base[2])
        tangent = (0, 0, 1) if normal[0] else (1, 0, 0)
        lateral = axis(tangent)
        preference = 1 if 2 * base[lateral] >= self.low[lateral] + self.high[lateral] else -1
        candidates = []
        for trial in self._launches(top, normal, tangent, preference):
            feed, d, head, source, cap, launch, socket, contact, face, lead = trial
            if head[1] - observer[1] < 2:
                continue
            # A door driven by a side conductor fits entirely on the pad
            # shelf. The alternative raises it one step onto a powered cap
            # and needs a fourth arm below, but uses one less lateral cell.
            parts = {
                contact: f"lever[face=wall,facing={FACES[face]}]",
                socket: METAL,
                launch: _diode(reverse(lead)),
                move(launch, lvs.DOWN): GLASS,
                cap: METAL,
                source: f"iron_trapdoor[half=bottom,facing={FACES[d]}]",
                observer: "observer[facing=up]",
            }
            if feed == "below":
                parts[move(top, d, -1)] = BRACE
            elif move(top, d, -1) in self.b:
                continue
            if self.heads.intersection(parts):
                continue
            legal = True
            for y in range(observer[1] + 1, head[1] + 1):
                q = (base[0], y, base[2])
                pair = [FACES[normal], FACES[reverse(normal)]]
                if y == self.y and feed == "below":
                    pair.extend([FACES[d], FACES[reverse(d)]])
                elif y < head[1] and trim is None:
                    # A support under a nearby independent lamp can touch
                    # one side of the shaft. Complete the opposing pair
                    # instead of letting Java infer an asymmetric wall.
                    opposite = [move(q, d, k) for k in (-1, 1)]
                    raw = [_material(self.b.get(t, "air")) for t in opposite]
                    if any(lvs.glass(b) or lvs.conductor(b) for b in raw):
                        for t, state in zip(opposite, raw, strict=True):
                            if state == "air":
                                parts[t] = BRACE
                            elif not (lvs.glass(state) or lvs.conductor(state)):
                                legal = False
                        pair.extend([FACES[d], FACES[reverse(d)]])
                parts[q] = POST + "[" + ",".join(f + "=low" for f in sorted(pair)) + ",up=false]"
                for k in (-1, 1):
                    parts[move(q, normal, k)] = BRACE
            # Two neighbouring shafts can use the same static brace. A
            # conductive mounting block is also a legal physical support.
            for p in tuple(parts):
                if parts[p]==BRACE and p in self.b:
                    existing=_material(self.b[p])
                    if lvs.glass(existing) or lvs.conductor(existing):
                        del parts[p]
            if not legal or not all(self.free(p,1) for p in parts):
                continue
            outside={p for p in parts if not self.free(p)}
            if outside and (self.layout.get("distributed_io") or
                            any(p not in (head,source) and parts[p]!=BRACE for p in outside)):
                continue
            if move(head, lvs.UP) in self.b:
                continue
            if any(move(source, k) in self.b for k in lvs.DIRECTIONS):
                continue
            key = (len(outside), feed == "below", len(parts), face != normal)
            candidates.append((key, parts, trial))
        check(candidates, f"no isolated descent for {old}")
        _, parts, trial = min(candidates, key=lambda item: item[0])
        feed, d, head, source, cap, launch, socket, contact, face, _ = trial
        for q in (trim.removed if trim else (old, base, reader)):
            self.remove(q)
        for p, raw in parts.items():
            self.add(p, raw, "package_wall")
        self.add(base, lvs.BULB, "package_wall")
        self.add(reader, f"comparator[mode=compare,facing={FACES[normal]}]", "package_wall")
        coords = dict(
            contact=contact,
            socket=socket,
            launch=launch,
            cap=cap,
            source=source,
            head=head,
            observer=observer,
            receiver=base,
            reader=reader,
            destination=land,
        )
        self.links.append(
            dict(
                kind=pad["kind"],
                name=pad["name"],
                actuator=FACES[d],
                **({"toe": "trim"} if trim else {}),
                **({"feed": feed} if feed != "below" else {}),
                **{k: list(v) for k, v in coords.items()},
            )
        )
        self.finish(
            pad,
            contact,
            socket,
            face,
            "wall",
            3,
            [contact, socket, cap, source, head, observer, base, land],
            initial_delay,
        )
        if trim:
            self.routes[-1]["trimmed"] = True

    def _safe(self, p, *, support=False):
        if not self.free(p):
            return False
        if any(_material(self.b.get(move(p, d), "air")) in MECHANISMS for d in lvs.DIRECTIONS):
            return False
        return support or not _supporting_source(self.b, p)

    def escape(self, start, normal):
        """Find a shortest coplanar route to any available opening on this face."""
        i = axis(normal)
        edge = self.edge(normal)
        stop = edge - normal[i]
        other = 2 - i
        queue = [(0, 0, 0, start)]
        cost = {start: 0}
        pred = {}
        cache = {}

        def free(p, diode):
            key = p, diode
            if key not in cache:
                cache[key] = self._safe(p) and (
                    not diode or self._safe(move(p, lvs.DOWN), support=True)
                )
            return cache[key]

        while queue:
            _, t, _, p = heappop(queue)
            if t != cost.get(p):
                continue
            if p[i] == stop and free(move(p, normal), True):
                path = []
                while p != start:
                    prev, d, n = pred[p]
                    path.append((prev, d, n))
                    p = prev
                return path[::-1]
            for d in DIRS:
                if d == reverse(normal):
                    continue
                for n in (2, 3):
                    q = move(p, d, n)
                    if (q[i] - stop) * normal[i] > 0:
                        continue
                    rt = t + n - 1
                    if cost.get(q, 10**8) <= rt or not free(q, False):
                        continue
                    if not all(free(move(p, d, k), True) for k in range(1, n)):
                        continue
                    cost[q] = rt
                    pred[q] = p, d, n
                    heappush(
                        queue,
                        (rt + (abs(q[i] - stop) + 1) // 2, rt, abs(q[other] - start[other]), q),
                    )
        raise ValueError(f"no output escape from {start} through {FACES[normal]}")

    def output(self, pad, normal):
        """Reserve only the contact and bed when a face coincides with Core.

        A distributed bank can turn onto a perpendicular edge of a fully
        occupied routing grid. Its last conductor may sit on that boundary,
        but the exposed diode must sit one step beyond it. Restore the
        original bounds before fitting any other face or adding glass.
        """
        core = self.layout.get("core")
        i = axis(normal)
        side = "high" if normal[i] > 0 else "low"
        if (not self.layout.get("distributed_io") or not core
                or core[side][i] != self.edge(normal)
                or not core["low"][1] <= self.y <= core["high"][1]):
            return self._output(pad, normal)
        previous = getattr(self, side)
        corner = move(previous, normal)
        check(corner[i] // 16 == previous[i] // 16, "exterior output would add a chunk")
        setattr(self, side, corner)
        try:
            return self._output(pad, normal)
        finally:
            setattr(self, side, previous)

    def _output(self, pad, normal):
        old, start = tuple(pad["contact"]), tuple(pad["socket"])
        if (
            old[1] == self.y
            and old[axis(normal)] == self.edge(normal)
            and pad["facing"] == FACES[normal]
        ):
            return self.finish(pad, old, start, normal, "keep", 0, [old, start])
        if old[1] < self.y and _material(self.b[old]) == lvs.LAMP:
            from .io_package_lamp import lift

            return lift(self, pad, normal)
        check(
            start[1] == self.y
            and _material(self.b[old]) == "repeater"
            and lvs.conductor(_material(self.b[start])),
            "expected same-shelf distributed output",
        )
        name = self.owners.get(start)
        check(name is not None or pad.get("source") == "logic", "output does not belong to a Q tap")
        self.remove(old)
        support = move(old, lvs.DOWN)
        if lvs.glass(_material(self.b[support])):
            self.remove(support)
        rt = 1
        points = [start]
        # An existing wall torch at the inward pickup already drives one
        # upper deck. Read its weak output on the same plane and restore
        # polarity once before joining the ordinary DC escape corridor.
        raw = f"redstone_wall_torch[facing={FACES[normal]}]"
        if self.b.get(move(start, normal)) == raw:
            second = move(start, normal, 4)
            check(
                all(self._safe(move(start, normal, k)) for k in (2, 3, 4, 5, 6))
                and self.free(move(second, lvs.UP)),
                "blocked complementary output relay",
            )
            for k in (2, 5):
                q = move(start, normal, k)
                self.add(move(q, lvs.DOWN), GLASS)
                self.add(q, _diode(normal))
                points.append(move(q, normal))
                self.add(points[-1], METAL)
            self.add(second, raw)
            rt += 4
        path = self.escape(points[-1], normal)
        for p, d, n in path:
            for k in range(1, n):
                site = move(p, d, k)
                self.add(move(site, lvs.DOWN), GLASS)
                self.add(site, _diode(d))
            points.append(move(p, d, n))
            self.add(points[-1], METAL)
            rt += n - 1
        terminal = points[-1]
        contact = move(terminal, normal)
        self.add(move(contact, lvs.DOWN), GLASS, "package_pad")
        self.add(contact, _diode(normal), "package_pad")
        if name is not None:
            self.branches[name] = list(terminal)
        self.finish(pad, contact, terminal, normal, "route", rt, [*points, contact], 1)

    def turn_bank(self, *, direct=False):
        """Retry a blocked bank from the nearest perpendicular edge, outside in.

        Every trial starts from the bare voxels. In particular the failed
        search may already have removed a diode and installed an inverter.
        Preserve the completed prefix, never its partially written next tap.
        """
        pins = self.layout["pads"]
        controls = Counter(p["facing"] for p in pins if p["kind"] != "output")
        if not controls or sum(controls.values()) != sum(
            row["kind"] != "output" for row in self.routes
        ):
            return None
        face = lvs.SIDE[min(controls, key=lambda f: (-controls[f], f))]
        done = sum(row["kind"] == "output" for row in self.routes)
        ordered = sorted(tuple(p["socket"]) for p in pins if p["kind"] == "output")
        tail = ordered[done:]
        if not tail:
            return None
        along = 2 - axis(face)
        sides = [d for d in DIRS if axis(d) == along]
        for d in sorted(sides, key=lambda n: sum(abs(p[along] - self.edge(n)) for p in tail)):
            trial = Routing(self.layout, self.protected, height=self.y)
            try:
                return trial.run(turn=(done, d), direct=direct)
            except ValueError:
                continue
        return None

    def run(self, *, turn=None, direct=False):
        inputs = [p for p in self.pads if p["kind"] != "output"]
        finished = {tuple(row["contact"]) for row in self.routes if row["kind"] == "output"}
        outputs = [p for p in self.pads if p["kind"] == "output" and tuple(p["contact"]) not in finished]
        # A corner switch can turn onto an adjacent face. It does not
        # change which side of a distributed bank owns its original taps.
        count = Counter(p["facing"] for p in inputs)
        inputs = self._column_inputs(inputs, outputs)
        positions = {tuple(p["contact"]) for p in inputs}
        columns = Counter((p[0], p[2]) for p in positions)
        for pad in sorted(inputs, key=lambda p: tuple(p["contact"])):
            p = tuple(pad["contact"])
            d = lvs.SIDE[pad["facing"]]
            lateral = (0, 0, 1) if d[0] else (1, 0, 0)
            dense = any(move(p, lateral, i) in positions for i in (-2, 2))
            blocked = columns[p[0], p[2]] > 1 or (p[0], self.y, p[2]) in self.b
            if dense and self._dense_drop(pad):
                continue
            if blocked and p[1] < self.y and self._offset_drop(pad, lateral):
                continue
            if direct and not dense and not blocked and self._dense_drop(pad):
                continue
            try:
                self.drop(pad)
            except ValueError as problem:
                if p in self.removed:
                    raise
                if not (self._dense_drop(pad) or self._socket_drop(pad)
                        or self._offset_drop(pad, lateral)):
                    raise problem
        from .io_package_shelf import route

        bank = sorted(route(self, outputs), key=lambda p: tuple(p["socket"]))
        prefix = len(bank) if turn is None else turn[0]
        for pad in bank[:prefix]:
            direction = pad["facing"]
            if count and self.layout.get("distributed_io"):
                direction = min(count, key=lambda f: (-count[f], f))
            self.output(pad, lvs.SIDE[direction])
        if turn is not None:
            side = turn[1]
            i = axis(side)
            for pad in sorted(bank[prefix:], key=lambda p: abs(self.edge(side) - p["socket"][i])):
                self.output(pad, side)
        return self
