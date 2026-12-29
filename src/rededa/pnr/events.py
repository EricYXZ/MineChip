"""Physical matrix of independently pulsed, side-locked register banks."""

from __future__ import annotations

from .. import fabric, packing, voxel
from ..clocktree import EAST, NORTH, SOUTH
from ..frontend.events import LATE, STEP
from ..layout import TORCH, LAMP
from . import fastline

WEST = (-1, 0)


class Bank(voxel.Chip):
    def __init__(self, placement, pdk, design):
        self.design = design
        self.detectors = {}
        self.rings = {}
        self.reset_pairs = {}
        super().__init__(placement, pdk, base=72)
        physical = design.graph
        self.inputs = {n: self.inputs[n] for n in physical.inputs}
        contacts = {v: k for k, v in physical.outputs.items()}
        for i, (name, q) in enumerate(physical.state_bits.items()):
            self.register(name, contacts.get(q), i * 8)
        for i, endpoint in enumerate(placement.plan.c.next):
            if endpoint.endswith(".OUT"):
                name = endpoint[:-4]
                self.tag, self.role = "OUT." + name, "output"
                self.diode((-1, self.top, i * 4), WEST, "support_io")
                lamp = (-2, self.top, i * 4)
                self.put(lamp, LAMP)
                self.outputs[name] = lamp
        self.outputs = {k: self.outputs[k] for k in physical.outputs}
        self.refresh()

    def sources(self):
        self.io = "pads"
        super().sources()
        self.io = "local"
        y = self.base - 4
        for name, bit in self.plan.c.inputs.items():
            z = self.pack.coord[0, bit] * 2
            self.tag, self.role = "IN." + name, "input"
            self.solid((0, y, z), "input")
            # Keep all levers and edge generators below the return paths.
            for h in (1, 3):
                self.put((0, y + h, z), TORCH)
            self.solid((0, y + 2, z), "input")
            if name.startswith(LATE):
                continue
            if name in self.design.clocks:
                self.edge(name, y, z)
            elif name in self.design.resets:
                self.reset(name, y, z)
            else:
                self.lever(name, (-1, y, z))

    def lever(self, name, p):
        self.put(p, "lever[face=wall,facing=west]")
        self.inputs[name] = p

    def edge(self, name, y, z):
        # A 2 RT path and a 6 RT path from the *same* source. Subtraction
        # emits 4 RT only on a rise. The falling edge can never go positive.
        self.role = "clock"
        if self.design.rings:
            from ..clocktree import ring

            self.clock = name
            ring(self, -7, y - 4, z, -14, self.design.rings[name] // 4)
            self.rings[name] = self.oscillator
            self.oscillator = self.clock = None
            for h in (y - 3, y - 1):
                self.put((-7, h, z), TORCH)
                self.solid((-7, h + 1, z), "clock")
            self.diode((-6, y, z), EAST, "support_clock")
        else:
            self.lever(name, (-6, y, z))
        for dz in (0, 2):
            self.solid((-5, y, z + dz), "clock")
            self.diode((-4, y, z + dz), EAST, "support_clock")
            self.solid((-3, y, z + dz), "clock")
            self.diode((-2, y, z + dz), EAST, "support_clock")
        self.diode((-5, y, z + 1), SOUTH, "support_clock", delay=2)
        self.solid((-1, y, z + 2), "clock")
        self.diode((-1, y, z + 1), NORTH, "support_clock", delay=2)
        detector = (-1, y, z)
        self.solid((-1, y - 1, z), "support_clock")
        self.put(detector, "comparator[facing=west,mode=subtract]")
        self.detectors[name] = detector

    def reset(self, name, y, z):
        # Separate release and assertion contacts. The faster copy clears
        # D on assertion and closes the lock on release. The slower copy
        # opens the lock and later allows the data path to change again.
        n = 5 + len(self.plan.c.state) + self.depth
        lever = (-2 * n - 1, y, z)
        if self.design.reset_span:
            lever = fastline.broadcast(self, name, (-2 * n, y, z), self.design.reset_span)
        else:
            self.lever(name, lever)
        self.inputs[LATE + name] = lever
        self.diode((-2 * n, y, z + 1), SOUTH, "support_clock")
        for dz, delay in ((0, 1), (2, 4)):
            for x in range(-2 * n, 0, 2):
                self.solid((x, y, z + dz), "clock")
                self.diode((x + 1, y, z + dz), EAST, "support_clock", delay=delay)
        self.reset_pairs[name] = [(-1, y, z), (-1, y, z + 2)]

    def register(self, name, out, z):
        y, h = self.base, self.top
        self.tag, self.role = "FF." + name, "register"
        # D and write are separately routed to the final stage. No D signal
        # may be observed until the locked repeater has actually changed.
        for lane in (z, z + 4):
            self.diode((-1, h, lane), WEST, "support_register")
            self.solid((-2, h, lane), "register")
            self.diode((-3, h, lane), WEST, "support_register")
        self.solid((-4, h, z), "register")
        self.diode((-4, h, z + 4), WEST, "support_clock")
        self.solid((-5, h, z + 4), "clock")
        self.wall_torch((-5, h, z + 3), NORTH)
        self.diode((-5, h, z + 2), NORTH, "support_clock")
        lock = (-5, h, z + 1)
        self.diode(lock, NORTH, "support_clock")
        gate = (-5, h, z)
        copper = self.design.bulb(name)
        if copper:
            self.solid((-5, h - 1, z), "support_register")
            self.put(gate, "comparator[facing=east,mode=subtract]")
            store = (-6, h, z)
            self.put(store, "waxed_copper_bulb")
            self.diode((-7, h, z), WEST, "support_register", comparator=True)
        else:
            store = gate
            self.diode(store, WEST, "support_register")
            self.diode((-6, h, z), WEST, "support_register")
        x = -8 if copper else -7
        tap = (x, h, z)
        span = self.design.internal_span if self.design.banks[name]["clock"] else None
        if span:
            self.diode(tap, WEST, "support_register")
            tap = fastline.registered(self, tap, name, span, reverse=True)
            x = tap[0]
        self.put(tap, "iron_trapdoor[half=bottom,facing=east]")
        self.role = "return"
        for b in range(y + 1, h):
            self.put((x, b, z), "observer[facing=up]")
        q = (x, y, z)
        self.put(q, "waxed_copper_bulb")
        self.diode((x + 1, y, z), EAST, "support_register", comparator=True)
        pickup = (x + 2, y, z)
        if out:
            self.outputs[out] = pickup
            self.put(pickup, LAMP)
        else:
            self.solid(pickup, "register")
        self.diode((x + 3, y, z), EAST, "support_register")
        if span:
            root = fastline.registered(self, (x + 3, y, z), name, span)
            self.solid(root, "register")
            if copper:
                self.diode((-4, y, z), EAST, "support_register")
        else:
            self.solid((x + 4, y, z), "register")
        if copper or span:
            self.diode((-3, y, z), EAST, "support_register")
            self.solid((-2, y, z), "register")
        else:
            self.diode((-2, y, z), EAST, "support_register")
        self.diode((-1, y, z), EAST, "support_register")
        self.registers[name] = dict(q=q, store=store, lock=lock)
        if copper:
            self.registers[name].update(storage="copper_bulb", gate=gate)


def build(design, process):
    graph = design.fabric()
    plan = fabric.plan(fabric.cover(graph))
    pack = packing.Placement(plan, sweeps=0, compact=False)
    # One pair of egress lanes (D, write) per stored bit. Place Q under D.
    # Reserve the right-hand track for clock detector sides or reset delays.
    used = set()

    def fix(bit, z):
        pack.coord[0, bit] = pack.fixed[0, bit] = z
        used.add(z)

    for i, bit in enumerate(graph.state_bits.values()):
        fix(bit, i * 4)
    z = 0
    for name in [*design.clocks, *design.resets]:
        if design.rings and name in design.clocks:
            z = 2 + 8 * design.clocks.index(name)
        while z in used or z + 1 in used:
            z += 1
        fix(graph.inputs[name], z)
        used.add(z + 1)
        if name in design.resets:
            fix(graph.inputs[LATE + name], z + 1)
    z = 0
    for bit in [
        *(
            v
            for k, v in graph.inputs.items()
            if k not in design.clocks and k not in design.resets and not k.startswith(LATE)
        ),
        *plan.c.ties,
    ]:
        while z in used:
            z += 1
        fix(bit, z)
    for sweep in range(3):
        pack.reorder(sweep)
    pack.spans = {k: pack.span(k) for k in pack.keys}
    pack.validate()
    chip = Bank(pack, process, design)
    return dict(
        format="minechip/event-layout-1",
        top=design.top,
        brand="MineChip",
        inputs=chip.inputs,
        outputs=chip.outputs,
        registers=chip.registers,
        clock=None,
        clocks=design.clocks,
        detectors=chip.detectors,
        **({"rings": chip.rings} if chip.rings else {}),
        reset_pairs=chip.reset_pairs,
        step=STEP,
        initial_state=design.graph.initial_state,
        idle_state=design.initial,
        low=chip.low,
        high=chip.high,
        size=chip.size,
        spawn=[-11, 70, 0],
        world_name=f"MineChip  ·  {design.top}  |  Java 26.4",
        stages=chip.stages,
        cells=chip.cells,
        vias=chip.vias,
        **(
            {"event_links": dict(internal_span=design.internal_span, reset_span=design.reset_span)}
            if design.internal_span or design.reset_span
            else {}
        ),
        events=chip.events,
        blocks=[[*p, b, chip.tags[p], chip.classes[p]] for p, b in chip.blocks.items()],
    )
