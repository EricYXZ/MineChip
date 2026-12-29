"""One-bit edge storage: a waxed bulb and a transparent-low pulse mask."""

from __future__ import annotations

from itertools import permutations
from types import SimpleNamespace

from .. import constraints, lvs, padcheck
from ..clocktree import EAST, NORTH, SOUTH, pad, straight
from ..die import Geometry
from ..layout import TORCH, LAMP
from .compound import Cell


def recognize(graph):
    if (
        not graph.clock
        or len(graph.state_bits) != 1
        or len(graph.outputs) != 1
        or len(graph.inputs) > 2
    ):
        return None
    from ..selection import _lanes

    lanes = _lanes(graph)
    if lanes is None:
        return None
    (state,) = graph.state_bits
    (out,) = graph.outputs
    q = lanes[graph.state_bits[state]]
    if lanes[graph.outputs[out]] != q:
        return None
    d = lanes[graph.next_bits[state]]
    mask = lanes[1]
    for names in permutations(graph.inputs):
        values = [lanes[graph.inputs[k]] for k in names]
        if not names and d == mask ^ q:
            return "TFF", names
        if len(names) == 1:
            if d == values[0]:
                return "DFF", names
            if d == q ^ values[0]:
                return "TFFE", names
        if len(names) == 2:
            data, en = values
            if d == ((data & en) | (q & ~en)):
                return "DFFE", names
    return None


class Bulb(Geometry):
    """Clock ports are explicit. A rising power edge changes the stored bit once."""

    def __init__(self, graph, match, process, base):
        super().__init__(clock=graph.clock, base=base, pdk=process)
        self.name, self.arguments = match
        self.results = tuple(graph.outputs)
        self.die = None
        self.state = graph.state_bits
        self.tag = self.name
        self.role = "register"
        y = base + 4
        (state,) = graph.state_bits
        initial = getattr(graph, "initial_state", {}) or {}
        if initial:
            self.initial_state = dict(initial)
            self.idle_state = dict(initial)
        if self.name == "TFF":
            self.clock_pin((-1, y, 0))
            self.diode((0, y, 0), EAST, "support_clock")
        else:
            self.gated_clock(y)
            if self.name == "TFFE":
                Cell.switch(self, 0, (0, y, -3), "north")
                self.wall_torch((0, y, -2), SOUTH)
            else:
                self.difference(y, self.name == "DFFE")
        self.tag = self.name
        self.role = "register"
        bulb = 1, y, 0
        self.put(
            bulb,
            "waxed_copper_bulb[lit=true,powered=false]"
            if initial.get(state)
            else "waxed_copper_bulb",
        )
        self.diode((2, y, 0), EAST, "support_register", comparator=True)
        self.solid((3, y, 0), "register")
        self.diode((4, y, 0), EAST, "support_io")
        lamp = (5, y, 0)
        self.role = "pad_out"
        self.put(lamp, LAMP)
        pad(self, self.results[0], "output", lamp, lamp, "east")
        self.outputs[self.results[0]] = lamp
        self.cells.append(
            dict(
                stage=1,
                id=1,
                kind=self.name,
                pos=(4, y, 0),
                pins=list(self.arguments),
                bypass=False,
            )
        )
        self.inputs = {k: self.inputs[k] for k in [*graph.inputs, graph.clock]}
        Cell.fit_chunk(self)
        q = next(p for p, b in self.blocks.items() if lvs.parse(b)[0] == lvs.BULB)
        self.registers[state] = dict(
            storage="copper_bulb",
            q=q,
            read=lvs.shift(q, lvs.SIDE["east"]),
            gate=lvs.shift(q, lvs.SIDE["west"]),
        )
        self.refresh()
        self.depth = 1
        self.stages = [
            dict(stage=0, y=self.low[1], axis="Z", nets=list(self.inputs)),
            dict(stage=1, y=y, axis="X", nets=[state]),
        ]
        self.plan = SimpleNamespace(
            c=SimpleNamespace(
                inputs=graph.inputs,
                outputs=graph.outputs,
                clock=self.clock,
                state=self.state,
                as_dict=self.as_dict,
            )
        )

    def as_dict(self):
        return dict(
            inputs=self.inputs,
            outputs=self.outputs,
            state={k: r["q"] for k, r in self.registers.items()},
            clock=self.clock,
            cells={1: dict(op=self.name, pins=list(self.arguments), storage="waxed_copper_bulb")},
        )

    def clock_pin(self, socket):
        loc = lvs.shift(socket, lvs.SIDE["west"])
        self.role = "clock"
        self.put(loc, "lever[face=wall,facing=west]")
        self.solid(socket, "clock")
        pad(self, self.clock, "clock", loc, socket, "west")
        self.inputs[self.clock] = loc

    def gated_clock(self, y):
        # The mask lock arrives after 4 RT. The comparator rear drops at
        # 3 RT, before the mask can change, even with a new D while high.
        self.clock_pin((-4, y, 2))
        for z in (1, 0):
            self.diode((-4, y, z), NORTH, "support_clock")
        self.solid((-4, y, -1), "clock")
        self.diode((-3, y, -1), EAST, "support_clock")
        self.solid((-2, y, -1), "clock")
        self.diode((-1, y, -1), EAST, "support_clock")
        self.diode((-3, y, 2), EAST, "support_clock")
        self.solid((-2, y, 2), "clock")
        self.diode((-2, y, 1), NORTH, "support_clock")
        self.solid((-2, y, 0), "clock")
        self.diode((-1, y, 0), EAST, "support_clock")
        self.role = "register"
        self.diode((0, y, -1), SOUTH, "support_register")
        Cell.subtractor(self, (0, y, 0), EAST)

    def difference(self, y, enable):
        # Q and D feed opposite ports of two subtractors. The union of
        # Q-D and D-Q is exactly the toggle request. Its complement is
        # held throughout CLK high. Enable can only inhibit a transition.
        z = -9 if enable else -7
        Cell.switch(self, 0, (1, y - 4, z - 2), "north")
        self.solid((1, y - 4, z + 2), "input")
        straight(self, (1, y - 4, z - 2), (1, y - 4, z + 2), "input", "support_io")
        self.up((1, y - 4, z + 2), 4)
        self.solid((3, y, z - 2), "x")
        self.solid((-1, y, z - 2), "x")
        self.solid((-1, y, z), "gate")
        straight(self, (3, y, 0), (3, y, z - 2), "z", "support_z")
        straight(self, (3, y, z - 2), (-1, y, z - 2), "x", "support_x")
        self.diode((-1, y, z - 1), SOUTH)
        self.diode((0, y, z), EAST)
        self.diode((1, y, z + 1), NORTH)
        Cell.subtractor(self, (1, y, z), EAST)
        self.diode((0, y, z + 2), (-1, 0))
        self.diode((-1, y, z + 1), SOUTH)
        Cell.subtractor(self, (-1, y, z + 2), (-1, 0))
        for x, start in ((2, z), (-2, z + 2)):
            self.solid((x, y, start), "gate")
            self.solid((x, y, z + 4), "join")
            straight(self, (x, y, start), (x, y, z + 4), "z", "support_z")
            self.diode((x // 2, y, z + 4), (-x // 2, 0))
        self.solid((0, y, z + 4), "join")
        self.wall_torch((0, y, z + 5), SOUTH)
        if enable:
            self.diode((0, y, -3), SOUTH)
            self.solid((0, y, -2), "gate")
            Cell.switch(self, 1, (0, y - 2, 2), "south")
            self.solid((0, y - 2, -2), "gate")
            straight(self, (0, y - 2, 2), (0, y - 2, -2), "z", "support_z")
            self.put((0, y - 1, -2), TORCH)


def candidate(graph, process, opt, rows):
    from ..optimize import score

    if (
        opt.io != "pads"
        or opt.clock_source == "ring"
        or opt.topology != "auto"
        or opt.floorplan
        or opt.grid
        or opt.console
        or opt.lamp_panel
        or opt.activity_edges
        or opt.cts != "auto"
    ):
        raise ValueError("bulb cells require external STEP, default topology and perimeter pads")
    match = recognize(graph)
    if not match:
        raise ValueError("bulb mapping supports one direct TFF, TFFE, DFF or DFFE")
    if opt.clock_gating and match[0] not in ("TFFE", "DFFE"):
        raise ValueError("clock gating requires an active-high enable")
    p = Bulb(graph, match, process, opt.base)
    phy = lvs.extract(vars(p), p.blocks)
    p.pad_result = padcheck.verify(vars(p), phy)
    row = dict(
        mapper="bulb",
        topology="fixed",
        storage=match[0],
        clock_gated=match[0] in ("TFFE", "DFFE"),
        schedule="fixed",
        grid=None,
        seed=opt.seed,
        gates=1,
        size=p.size,
        volume=p.volume,
        area=p.area,
        blocks=len(p.blocks),
        active=phy.stats["devices"],
        stages=p.depth,
        delay_rt=phy.stats["delay_rt"],
        vias=len(p.vias),
    )
    rows.append(row)
    from ..synth import wallclock
    wallclock.candidate(row, p, phy, opt, p.pdk)
    constraints.check_candidate(row, opt)
    row.update(score=score(row, opt.objective), pareto=True, selected=True)
    return row, p, phy
