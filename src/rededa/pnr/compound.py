"""Small native binary cells, with no dust or truth-table-based LVS shortcuts."""

from __future__ import annotations

from itertools import permutations
from types import SimpleNamespace

from .. import constraints, lvs, padcheck
from ..clocktree import EAST, WEST, SOUTH, NORTH, pad
from ..die import Geometry
from ..layout import LAMP, TORCH


def recognize(graph):
    """Match whole, combinational cuts by all four/eight truth rows, under pin permutation."""
    if graph.clock or len(graph.inputs) not in (2, 3) or len(graph.outputs) not in (1, 2):
        return None
    from ..selection import _lanes

    lanes = _lanes(graph)
    if lanes is None:
        return None
    mask = lanes[1]
    outputs = {lanes[pin]: name for name, pin in graph.outputs.items()}
    if len(outputs) != len(graph.outputs):
        return None
    for order in permutations(graph.inputs):
        a, b, *rest = [lanes[graph.inputs[name]] for name in order]
        if not rest:
            functions = {
                "GT1": (a & ~b,),
                "XOR2": (a ^ b,),
                "XNOR2": (mask ^ a ^ b,),
                "HA": (a ^ b, a & b),
                "OR2": (a | b,),
                "NOR2": (mask ^ (a | b),),
            }
        else:
            (c,) = rest
            functions = {
                "MUX2": ((a & ~c) | (b & c),),
                "AOI21": (mask ^ ((a & b) | c),),
                "OAI21": (mask ^ ((a | b) & c),),
                "FA": (a ^ b ^ c, (a & b) | ((a ^ b) & c)),
            }
        for name, values in functions.items():
            if set(values) == outputs.keys():
                return name, order, tuple(outputs[v] for v in values)
    return None


class Cell(Geometry):
    """Expose one isolated restoring diode and lamp at every observed output."""

    def __init__(self, graph, match, process, base, submitted=None):
        super().__init__(base=base, pdk=process)
        self.die = None
        self.name, self.arguments, self.results = match
        self.tag = self.name
        self.role = "gate"
        if submitted is not None:
            from ..verify.community import populate

            populate(self, submitted, process, base)
        elif self.name in ("XOR2", "XNOR2", "HA", "FA"):
            self.adder()
        elif self.name in ("GT1", "MUX2"):
            self.selector()
        else:
            self.collector()
        self.fit_chunk()
        self.inputs = {k: self.inputs[k] for k in graph.inputs}
        self.outputs = {k: self.outputs[k] for k in graph.outputs}
        self.refresh()
        self.depth = 1
        self.stages = [
            dict(stage=0, y=base, axis="Z", nets=list(self.inputs)),
            dict(stage=1, y=self.high[1], axis="X", nets=list(self.outputs)),
        ]
        self.plan = SimpleNamespace(c=self)
        self.state = {}

    def fit_chunk(self):
        """Use the same translated origin for all contacts and active devices."""
        xs, _, zs = zip(*self.blocks)

        def offset(axis):
            width = max(axis) - min(axis) + 1
            return max(0, (16 - width) // 2) - min(axis)

        dx, dz = offset(xs), offset(zs)
        if not dx and not dz:
            return

        def move(q):
            return q[0] + dx, q[1], q[2] + dz

        for group in (self.blocks, self.tags, self.classes):
            shifted = {move(q): value for q, value in group.items()}
            group.clear()
            group.update(shifted)
        for ports in (self.inputs, self.outputs):
            ports.update({key: move(q) for key, q in ports.items()})
        for pin in self.pads:
            for key in ("socket", "contact"):
                pin[key] = move(pin[key])
        for row in self.cells:
            row["pos"] = move(row["pos"])
        for key, paths in self.nets.items():
            self.nets[key] = [tuple(move(q) for q in path) for path in paths]

    def as_dict(self):
        nodes = {name: i for i, name in enumerate(self.inputs, 1)}
        outputs = {k: i for i, k in enumerate(self.results, len(nodes) + 1)}
        cell = dict(
            op=self.name, pins=[nodes[k] for k in self.arguments], outputs=list(outputs.values())
        )
        return dict(
            inputs=nodes,
            state={},
            clock=None,
            cells={min(outputs.values()): cell},
            outputs=outputs,
            next={},
            constants={},
        )

    def switch(self, i, socket, face):
        p = lvs.shift(socket, lvs.SIDE[face])
        name = self.arguments[i]
        self.tag = "IN." + name
        self.role = "input"
        self.put(p, f"lever[face=wall,facing={face}]")
        self.solid(socket, "input")
        pad(self, name, "input", p, socket, face)
        self.inputs[name] = p
        self.tag = self.name
        self.role = "gate"

    def lamp(self, i, source, facing, length=2):
        x, y, z = source
        direction = lvs.SIDE[facing]
        name = self.results[i]
        self.tag = "OUT." + name
        self.role = "pad_out"
        for j in range(1, length):
            self.diode(lvs.shift(source, direction, j), (direction[0], direction[2]))
        pos = lvs.shift(source, direction, length)
        self.put(pos, LAMP)
        pad(self, name, "output", pos, pos, facing)
        self.outputs[name] = pos
        self.cells.append(
            dict(
                stage=1,
                id=i + 1,
                kind=self.name,
                pos=lvs.shift(pos, direction, -1),
                pins=list(self.arguments),
                output=name,
                bypass=False,
            )
        )
        self.tag = self.name
        self.role = "gate"

    def subtractor(self, pos, direction):
        self.diode(pos, direction, comparator=True)
        self.blocks[pos] = self.blocks[pos].replace("mode=compare", "mode=subtract")

    def invert_up(self, pos):
        self.put(lvs.shift(pos, lvs.UP), TORCH)
        top = lvs.shift(pos, lvs.UP, 2)
        self.solid(top, "gate")
        return top

    def selector(self):
        y = self.base
        # A-S and B-!S share a restored selector, with a separate side
        # repeater at each comparator. Only the selected branch reaches OUT.
        self.switch(0, (-1, y, 0), "north")
        if self.name == "GT1":
            self.switch(1, (0, y, 2), "south")
        else:
            self.switch(2, (0, y, 2), "west")
        self.diode((0, y, 1), NORTH)
        self.subtractor((0, y, 0), EAST)
        self.solid((1, y, 0), "join")
        if self.name == "GT1":
            self.lamp(0, (1, y, 0), "east")
            return
        self.switch(1, (-1, y, 5), "south")
        self.wall_torch((0, y, 3), SOUTH)
        self.diode((0, y, 4), SOUTH)
        self.subtractor((0, y, 5), EAST)
        self.solid((1, y, 5), "join")
        self.diode((1, y, 1), SOUTH)
        self.diode((1, y, 4), NORTH)
        self.diode((1, y, 3), NORTH)
        self.solid((1, y, 2), "gate")
        self.lamp(0, (1, y, 2), "east")

    def collector(self):
        y = self.base
        self.switch(0, (0, y, 0), "north")
        self.switch(1, (0, y, 4), "south")
        if self.name == "AOI21":
            for z in (0, 4):
                self.invert_up((0, y, z))
            y += 2
        self.diode((0, y, 1), SOUTH)
        self.diode((0, y, 3), NORTH)
        self.solid((0, y, 2), "join")
        pos = (0, y, 2)
        if self.name != "OR2":
            pos = self.invert_up(pos)
        if self.name in ("AOI21", "OAI21"):
            y = pos[1]
            self.switch(2, (-2, y if self.name == "AOI21" else y - 2, 2), "west")
            if self.name == "OAI21":
                self.invert_up((-2, y - 2, 2))
            self.diode((-1, y, 2), EAST)
            if self.name == "AOI21":
                pos = self.invert_up(pos)
        self.lamp(0, pos, "east")

    def half(self, x, y, carry):
        # The diagonal sockets feed opposite subtraction ports. Both
        # differences climb to their own plane before the wired OR.
        self.diode((x + 1, y, 0), EAST)
        self.diode((x + 2, y, 1), NORTH)
        self.subtractor((x + 2, y, 0), EAST)
        self.diode((x + 1, y, 2), WEST)
        self.diode((x, y, 1), SOUTH)
        self.subtractor((x, y, 2), WEST)
        for p in ((x + 3, y, 0), (x - 1, y, 2)):
            self.solid(p, "gate")
            self.up(p, 4)
        self.diode((x - 1, y + 4, 1), NORTH)
        self.solid((x + 1, y + 4, 0), "x")
        for dx in (2, 0):
            self.diode((x + dx, y + 4, 0), WEST)
        total = x - 1, y + 4, 0
        self.solid(total, "join")
        if not carry:
            return total, None
        # A second independent plane computes ~(~A | ~B).
        self.invert_up((x, y, 0))
        self.invert_up((x + 2, y, 2))
        self.diode((x, y + 2, 1), SOUTH)
        self.diode((x + 1, y + 2, 2), WEST)
        self.solid((x, y + 2, 2), "join")
        return total, self.invert_up((x, y + 2, 2))

    def adder(self):
        y = self.base
        self.switch(0, (0, y, 0), "north")
        self.switch(1, (2, y, 2), "south")
        total, carry = self.half(0, y, self.name in ("HA", "FA"))
        if self.name == "XNOR2":
            total = self.invert_up(total)
        if self.name == "FA":
            self.up(total, 4)
            self.switch(2, (1, y + 8, 2), "south")
            total, _ = self.half(-1, y + 8, True)
            # The first carry bypasses the second XOR. Their OR drives
            # the final carry lamp through a single independent repeater.
            self.diode((1, y + 4, 2), EAST)
            self.solid((2, y + 4, 2), "gate")
            carry = self.up((2, y + 4, 2), 8)
            # Use the last vertical conductor as the OR junction.
            self.diode((0, y + 12, 2), EAST)
            self.diode((1, y + 12, 2), EAST)
        self.lamp(0, total, "west")
        if carry is not None:
            self.lamp(1, carry, "east", 3 if self.name == "HA" else 2)


def candidate(graph, process, options, rows):
    from ..optimize import score

    requested = options.mapper == "compound"
    if not requested and options.mapper != "auto":
        return None
    if (
        options.io != "pads"
        or options.topology != "auto"
        or options.grid
        or options.floorplan
        or options.clock_source == "ring"
        or options.console
        or options.cts != "auto"
        or options.schedule != "auto"
        or options.spread
        or options.router == "classic"
        or options.lamp_panel
        or options.padding != 1
    ):
        if requested:
            raise ValueError("compound cells need auto topology, pads and default routing settings")
        return None
    match = recognize(graph)
    matches = None
    if not match:
        from ..synth.compound import cover

        if (
            (len(graph.inputs) > 3 or len(graph.outputs) > 1)
            and not graph.clock
            and not getattr(options, "submitted_cell", None)
            and len(graph.nodes) <= 50000
            and (requested or (len(graph.inputs) <= 256 and len(graph.outputs) <= 128))
        ):
            try:
                matches = cover(graph)
            except (ValueError, RecursionError):
                matches = None
        if not matches or len(matches) < 2 or len(matches) > 1024:
            if requested:
                raise ValueError("no matching compound cell for this combinational function")
            return None
    name = "network" if matches else match[0]
    row = dict(
        mapper="compound",
        topology="fixed",
        compound=name,
        schedule="fixed",
        grid=None,
        gates=1,
        seed=options.seed,
    )
    rows.append(row)
    try:
        submitted = getattr(options, "submitted_cell", None)
        if submitted is not None:
            row["cell_sha256"] = constraints._digest(submitted)
        if matches:
            from .compound_network import Network
            from collections import Counter

            row.update(gates=len(matches), cell_counts=dict(Counter(m.kind for m in matches)))
            chip = Network(graph, matches, process, options.base)
        else:
            chip = Cell(graph, match, process, options.base, submitted)
        physical = lvs.extract(vars(chip), chip.blocks)
        chip.pad_result = padcheck.verify(vars(chip), physical)
        stats = physical.stats
        row.update(
            size=chip.size,
            volume=chip.volume,
            area=chip.area,
            blocks=len(chip.blocks),
            active=stats["devices"],
            stages=chip.depth,
            delay_rt=stats["delay_rt"],
            vias=len(chip.vias),
        )
        from ..synth import wallclock

        wallclock.candidate(row, chip, physical, options, process)
        constraints.check_candidate(row, options)
        row["score"] = score(row, options.objective)
        return row, chip, physical
    except ValueError as error:
        row["rejected"] = str(error)
        if requested:
            raise
        return None
