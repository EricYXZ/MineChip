"""Floorplan locally recognized binary cells. Every internal wire is physical."""

from __future__ import annotations

from collections import Counter, defaultdict
from types import SimpleNamespace

from .. import lvs
from ..clocktree import NORTH, SOUTH, pad
from .compound import Cell
from .die import Geometry
from .layout import LAMP, TORCH


class _Tile(Cell):
    """Use the actual cell generators, with restored internal terminals."""

    def __init__(self, match, process, base):
        Geometry.__init__(self, base=base, pdk=process)
        self.name, self.arguments, self.results = match.kind, match.pins, match.outputs
        self.tag = self.name
        self.role = "gate"
        if self.name in ("XOR2", "XNOR2", "HA", "FA"):
            self.adder()
        elif self.name in ("GT1", "MUX2"):
            self.selector()
        elif self.name in ("AND2", "NAND2", "IMP2", "INV"):
            self.auxiliary()
        else:
            self.collector()
        self.refresh()

    def switch(self, i, socket, face):
        self.solid(socket, "gate")
        # Escape on the normal of the real pad to a distinct even column.
        x, y, z = socket
        if face == "west":
            post = (-8, y, z)
            self.solid(post, "gate")
            self.route(post, socket)
        else:
            point = lvs.shift(socket, lvs.SIDE[face], 2)
            self.solid(point, "gate")
            self.route(point, socket, "z")
            post = ((-4, 4, 8)[i], y, point[2])
            self.solid(post, "gate")
            self.route(post, point)
        self.inputs[self.arguments[i]] = post

    def lamp(self, i, source, facing, length=2):
        x, y, z = source
        post = (6 if facing == "east" else -6, y, z)
        self.solid(post, "gate")
        self.route(source, post)
        self.outputs[self.results[i]] = post

    def auxiliary(self):
        y = self.base
        if self.name == "IMP2":
            self.name = "GT1"
            self.selector()
            self.name = "IMP2"
            key = self.results[0]
            self.outputs[key] = self.invert_up(self.outputs[key])
            return
        self.switch(0, (0, y, 0), "north")
        low = self.invert_up((0, y, 0))
        if self.name == "INV":
            self.lamp(0, low, "east")
            return
        self.switch(1, (0, y, 4), "south")
        self.invert_up((0, y, 4))
        y += 2
        self.diode((0, y, 1), SOUTH)
        self.diode((0, y, 3), NORTH)
        join = (0, y, 2)
        self.solid(join, "join")
        if self.name == "AND2":
            join = self.invert_up(join)
        self.lamp(0, join, "east")


class Network(Cell):
    """Route real cell contacts on separate source, branch and receiver planes."""

    def __init__(self, graph, matches, process, base):
        Geometry.__init__(self, base=base, pdk=process)
        self.plan = SimpleNamespace(c=self)
        self.state = {}
        self.die = None
        self.matches = matches
        self.graph = graph
        self.depth = 0
        self.stages = [dict(stage=0, y=base, axis="Z", nets=list(graph.inputs))]
        if not self.ripple() and not self.stack():
            self.route_cells()
        self.inputs = {name: self.inputs[name] for name in graph.inputs}
        self.outputs = {name: self.outputs[name] for name in graph.outputs}
        self.refresh()
        Cell.fit_chunk(self)
        self.refresh()

    def as_dict(self):
        return dict(
            inputs=self.graph.inputs,
            state={},
            clock=None,
            cells={
                m.outputs[0]: dict(op=m.kind, pins=m.pins, outputs=m.outputs) for m in self.matches
            },
            outputs=self.graph.outputs,
            next={},
            constants={},
        )

    def copy(self, tile, x, tag):
        for q, b in tile.blocks.items():
            self.tag = tag + "." + str(tile.tags[q])
            self.role = tile.classes[q]
            self.put(lvs.shift(q, (x, 0, 0)), b)

    def ripple(self):
        """Share the carry conductor between physically adjacent arithmetic slices."""
        if self.matches[0].kind not in ("HA", "FA") or any(
            m.kind != "FA" and not (m is self.matches[-1] and m.kind == "SUM3")
            for m in self.matches[1:]
        ):
            return False
        inputs = {v: k for k, v in self.graph.inputs.items()}
        outputs = {v: k for k, v in self.graph.outputs.items()}
        if len(outputs) != len(self.graph.outputs):
            return False
        carry = None
        order = []
        taken = []
        observed = []
        for m in self.matches:
            external = [v for v in m.pins if v != carry]
            if carry is not None and len(external) != 2:
                return False
            taken.extend(external)
            observed.append(m.outputs[0])
            if carry is not None:
                external.insert(1, carry)
            order.append(external)
            carry = m.outputs[1] if len(m.outputs) > 1 else None
        if carry is not None:
            observed.append(carry)
        if Counter(taken) != Counter(inputs.keys()) or Counter(observed) != Counter(outputs.keys()):
            return False
        base = self.base
        self.carry = None
        for i, (m, pins) in enumerate(zip(self.matches, order, strict=True)):
            self.name = m.kind
            self.tag, self.role = self.name, "gate"
            self.arguments = tuple(inputs.get(pin, f"carry_{i}") for pin in pins)
            self.results = tuple(outputs.get(v) for v in m.outputs)
            if m.kind == "SUM3":
                y = self.base
                self.switch(0, (0, y, 0), "north")
                self.switch(1, (2, y, 2), "south")
                first, _ = self.half(0, y, False)
                self.up(first, 4)
                self.switch(2, (1, y + 8, 2), "south")
                total, _ = self.half(-1, y + 8, False)
                self.lamp(0, total, "west")
            else:
                self.adder()
            self.depth = i + 1
            self.stages.append(dict(stage=self.depth, y=self.base, axis="X", nets=list(m.outputs)))
            if self.carry is not None:
                self.base = self.carry[1] + 4
        self.base = base
        return True

    def switch(self, i, socket, face):
        if i == 1 and self.carry is not None:
            self.solid(socket, "gate")
            self.lift(self.carry, socket)
            self.carry = None
        else:
            super().switch(i, socket, face)

    def lamp(self, i, source, facing, length=2):
        if self.results[i] is not None:
            if self.name == "HA" and i == 0:
                length += 1
            super().lamp(i, source, facing, length)
            self.cells[-1].update(stage=self.depth + 1, id=len(self.cells))
        else:
            if self.name == "HA":
                # Align the first half-adder carry to the B post of the next FA.
                dest = lvs.shift(source, (2, 0, 0))
                self.solid(dest, "gate")
                self.route(source, dest)
                source = dest
            self.carry = source

    def stack(self):
        """Pack vector slices and restore a shared selector vertically."""
        first = self.matches[0]
        inputs = {v: k for k, v in self.graph.inputs.items()}
        outputs = {v: k for k, v in self.graph.outputs.items()}
        if (
            first.kind
            not in {"XOR2", "XNOR2", "HA", "FA", "GT1", "OR2", "NOR2", "MUX2", "AOI21", "OAI21"}
            or any(m.kind != first.kind for m in self.matches)
            or {v for m in self.matches for v in m.pins} != inputs.keys()
            or Counter(v for m in self.matches for v in m.outputs) != Counter(outputs.keys())
        ):
            return False
        shared = {k for k, n in Counter(v for m in self.matches for v in m.pins).items() if n > 1}
        if shared and (
            first.kind not in ("MUX2", "XOR2", "XNOR2", "OR2", "NOR2", "GT1")
            or any(
                any(m.pins[first.pins.index(k)] != k for m in self.matches)
                for k in shared
                if k in first.pins
            )
            or not shared.issubset(first.pins)
        ):
            return False
        columns = {}
        y = self.base
        for i, m in enumerate(self.matches):
            arguments = tuple(inputs[k] for k in m.pins)
            results = tuple(outputs[k] for k in m.outputs)
            sub = SimpleNamespace(inputs=arguments, outputs=results)
            tile = Cell(sub, (m.kind, arguments, results), self.pdk, y)
            for pin in list(tile.pads):
                name = pin["name"]
                if pin["kind"] != "input" or self.graph.inputs[name] not in shared:
                    continue
                if name in columns:
                    tile.pads.remove(pin)
                    tile.blocks.pop(tile.inputs.pop(name))
                    self.lift(columns[name], pin["socket"])
                columns[name] = pin["socket"]
            self.copy(tile, 0, f"C{i}")
            self.pads.extend(tile.pads)
            self.inputs.update(tile.inputs)
            self.outputs.update(tile.outputs)
            for row in tile.cells:
                self.cells.append({**row, "id": len(self.cells) + 1})
            y = tile.high[1] + 4
            if shared:
                y += (self.base - y) % 4
        self.depth = 1
        self.stages.append(dict(stage=1, y=y - 4, axis="X", nets=list(self.graph.outputs)))
        return True

    def lift(self, start, end):
        """Connect existing strong terminals, maintaining their logical phase."""
        x, y, z = start
        delta = end[1] - y
        if (x, z) != (end[0], end[2]) or delta < 4 or delta % 4:
            raise ValueError(f"invalid cell column {start} to {end}")
        for h in range(y + 2, end[1] + 1, 2):
            self.put((x, h - 1, z), TORCH)
            if h != end[1]:
                self.solid((x, h, z), "gate")

    def connect(self, sources, receivers, y):
        """Fan out each producer on a restored bus, with no shared drivers."""
        for i, (key, destinations) in enumerate(receivers.items()):
            self.tag = f"W{self.depth}.{key}"
            self.role = "z"
            start = sources[key]
            z = 12 + 2 * i
            a = (start[0], y, z)
            self.solid(a, "gate")
            self.route(start, a, "z")
            stem = self.up(a, 4)
            taps = {b[0] for b in destinations}
            if len(taps) != len(destinations):
                raise ValueError("compound input columns overlap")
            for sign in (-1, 1):
                points = sorted((x for x in taps if sign * (x - stem[0]) > 0), reverse=sign < 0)
                prev = stem
                for x in points:
                    branch = (x, y + 4, z)
                    self.solid(branch, "gate")
                    self.route(prev, branch)
                    prev = branch
            for dest in destinations:
                x = dest[0]
                turn = self.up((x, y + 4, z), 4)
                landing = (x, y + 8, dest[2])
                self.solid(landing, "gate")
                self.route(turn, landing, "z")
                self.lift(landing, dest)

    def route_cells(self):
        graph = self.graph
        level = dict.fromkeys(graph.inputs.values(), 0)
        layers = defaultdict(list)
        last = defaultdict(int)
        for m in self.matches:
            row = 1 + max(level[x] for x in m.pins)
            layers[row].append(m)
            for pin in m.pins:
                last[pin] = max(last[pin], row)
            level.update(dict.fromkeys(m.outputs, row))
        for pin in graph.outputs.values():
            last[pin] = len(layers) + 1
        if len(set(graph.outputs.values())) != len(graph.outputs):
            raise ValueError("aliased output pads require standard routing")
        y = self.base
        sources = {}
        for i, (name, key) in enumerate(graph.inputs.items()):
            self.tag, self.role = "IN." + name, "input"
            p = (4 * i, y, -6)
            q = (4 * i, y, -5)
            self.put(p, "lever[face=wall,facing=north]")
            self.solid(q, "input")
            pad(self, name, "input", p, q, "north")
            sources[key] = q
            self.inputs[name] = p
        for self.depth, layer in sorted(layers.items()):
            low = y + 12
            posts = {}
            destinations = defaultdict(list)
            for i, m in enumerate(layer):
                tile = _Tile(m, self.pdk, low)
                dx = 20 * i
                self.copy(tile, dx, f"C{self.depth}.{i}")
                for key, q in tile.inputs.items():
                    destinations[key].append(lvs.shift(q, (dx, 0, 0)))
                for key, q in tile.outputs.items():
                    posts[key] = lvs.shift(q, (dx, 0, 0))
                    self.cells.append(
                        dict(
                            stage=self.depth,
                            id=key,
                            pos=posts[key],
                            pins=m.pins,
                            output=key,
                            kind=m.kind,
                            bypass=False,
                        )
                    )
            through = [k for k in sources if last[k] > self.depth]
            for i, key in enumerate(through):
                p = (20 * len(layer) + 4 * i, low, 0)
                self.solid(p, "gate")
                posts[key] = p
                destinations[key].append(p)
            self.connect(sources, destinations, y)
            maximum = max(q[1] for q in posts.values())
            y = low + ((maximum - low + 3) // 4) * 4
            sources = {
                key: self.up(q, y - q[1]) for key, q in posts.items() if last[key] > self.depth
            }
            self.stages.append(dict(stage=self.depth, y=y, axis="X", nets=list(sources)))
        edge = 16 + 2 * max(len(graph.inputs), len(graph.outputs), len(self.matches) * 2)
        for name, key in graph.outputs.items():
            self.tag, self.role = "OUT." + name, "pad_out"
            start = sources[key]
            p = (start[0], y, edge)
            self.put(p, LAMP)
            self.route(start, p, "z")
            self.outputs[name] = p
            pad(self, name, "output", p, p, "south")
