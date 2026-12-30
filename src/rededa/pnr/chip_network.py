"""Hard-macro wiring with fixed, isolated pin corridors and three-level crossovers."""

from __future__ import annotations

from collections import defaultdict
from graphlib import TopologicalSorter, CycleError

from .. import gold, lvs
from .logic_link import require, pin_name, identifier, box

FORMAT = "minechip/link-network-1"


def members(master, label, direction):
    """Select one contact or a complete packed bus in least significant bit order."""
    if label in master.layout[direction + "s"]:
        return [label]
    port = master.ports.get(label)
    require(port and port["direction"] == direction, f"no {direction} port {master.top}.{label}")
    return [k for k, _ in gold._bit_names(label, port)]


def expand(masters, connections):
    names = list(masters)

    def parse(text, default, direction):
        owner, sep, port = text.partition(".")
        if not sep:
            owner, port = default, owner
        require(owner in masters, f"unknown instance {owner}")
        return [(owner, n) for n in members(masters[owner], port, direction)]

    links = []
    assigned = set()
    graph = {k: set() for k in masters}
    for pair in connections:
        require(
            isinstance(pair, str) and pair.count(":") == 1, "use instance.output:instance.input"
        )
        a, b = pair.split(":")
        sources = parse(a, names[0], "output")
        targets = parse(b, names[1], "input")
        require(len(sources) == len(targets), f"bus width mismatch on {pair}")
        for src, dst in zip(sources, targets):
            require(dst not in assigned, f"duplicate driver for {dst[0]}.{dst[1]}")
            require(
                dst[1] != masters[dst[0]].layout.get("clock"),
                "cannot drive a clock from a data net",
            )
            require(src[0] != dst[0], "self connections belong inside the master")
            assigned.add(dst)
            graph[dst[0]].add(src[0])
            links.append((src, dst))
    require(
        links and set(name for edge in links for name, _ in edge) == set(masters),
        "each master must have a connection",
    )
    try:
        order = list(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        raise ValueError("logic link: combinational feedback between hard macros") from exc
    return links, order


def portmap(masters, links):
    """Unbound contacts become external ports, preserving the original bit order."""
    names = {}
    occupied = set()
    used = {p for edge in links for p in edge}
    for inst, master in masters.items():
        for direction in ("inputs", "outputs"):
            for pin in master.layout[direction]:
                if (inst, pin) in used:
                    continue
                name = pin_name(inst, pin)
                require(name not in occupied, f"ambiguous flattened name {name}")
                names[inst, pin] = name
                occupied.add(name)
    return names


def reference(top, masters, links):
    """Build an independent RTL top with the child definitions and parameter overrides."""
    names = portmap(masters, links)
    wires = {}
    for src, dst in links:
        wires[dst] = wires.setdefault(src, f"mc_route_{len(wires)}")
    declarations = [f"    wire {n};" for n in dict.fromkeys(wires.values())]
    ports = []
    bodies = []
    definitions = {}
    for inst, master in masters.items():
        for label, unit in master.units.items():
            require(
                label != top and definitions.setdefault(label, unit) == unit,
                f"ambiguous RTL definition {label}, rename the conflicting unit",
            )
        bindings = []
        for k, port in master.ports.items():
            kind = port["direction"]
            bits = []
            for pin, _ in gold._bit_names(k, port):
                if (inst, pin) in names:
                    name = names[inst, pin]
                    ports.append(f"{kind} wire {name}")
                else:
                    name = wires[inst, pin]
                bits.append(name)
            signal = bits[0]
            if len(bits) > 1:
                signal = f"mc_bus_{inst}_{len(bindings)}"
                declarations.append(f"    wire [{len(bits) - 1}:0] {signal};")
                for j, bit in enumerate(bits):
                    lhs, rhs = (
                        (f"{signal}[{j}]", bit) if kind == "input" else (bit, f"{signal}[{j}]")
                    )
                    declarations.append(f"    assign {lhs} = {rhs};")
            bindings.append(f".{k}({signal})")
        bodies.append(f"    {master.invocation} u_{inst} ({', '.join(bindings)});")
    return "\n".join(
        [
            *definitions.values(),
            f"module {top}({', '.join(ports)});",
            *declarations,
            *bodies,
            "endmodule",
            "",
        ]
    )


def _shift(q, delta):
    return lvs.shift(q, delta)


def _opposite(direction):
    return next(
        face for face, vec in lvs.SIDE.items() if all(a == -b for a, b in zip(vec, direction))
    )


class Wiring:
    """Every wire has isolated strong-power endpoints. No dust or unguarded observers."""

    def __init__(self, palette):
        self.palette = palette
        self.blocks = {}
        self.owner = "link"
        self.die = {}

    def put(self, p, b, role="wire"):
        require(p not in self.blocks, f"physical collision at {p} in {self.owner}")
        self.blocks[p] = (b, self.owner, role)

    def solid(self, p):
        self.put(p, self.palette["input"])

    def diode(self, p, direction):
        self.put(_shift(p, lvs.DOWN), self.palette["support_io"], "support")
        self.put(p, f"repeater[delay=1,facing={_opposite(direction)}]")

    def up(self, p, y, *, attached=False):
        require(y >= p[1] and (y - p[1]) % 2 == 0, "vertical routing parity error")
        while p[1] < y:
            self.put(_shift(p, lvs.UP), "redstone_torch")
            p = lvs.shift(p, lvs.UP, 2)
            if not attached or p[1] != y:
                self.solid(p)
        return p

    def wire(self, a, b):
        if a == b:
            return
        length = sum(abs(x - y) for x, y in zip(a, b))
        require(
            a[1] == b[1] and (a[0] == b[0] or a[2] == b[2]) and length >= 2,
            f"invalid horizontal link {a} to {b}",
        )
        d = tuple((y - x) // length for x, y in zip(a, b))
        for i in range(1, length):
            q = lvs.shift(a, d, i)
            if i % 2 or i == length - 1:
                self.diode(q, d)
            else:
                self.solid(q)

    def lead(self, pad, post_x, depth):
        """Fan out on the actual face. The test lever is the only replaced device."""
        d = lvs.SIDE[pad["facing"]]
        send = pad["kind"] == "output"
        q = tuple(pad["socket"])
        start = lvs.shift(q, d, depth)
        post = (post_x, start[1], start[2])
        self.solid(post)
        if post != start:
            self.solid(start)
            self.wire(start, post) if send else self.wire(post, start)
        self.wire(q, start) if send else self.wire(start, q)
        return post

    def route(self, start, stop, z, h):
        """A separate lateral lane per bit crosses two perpendicular approach planes."""
        require(stop[1] - start[1] >= 14, "insufficient headroom for terminal crossover")
        h += (h - start[1]) % 2
        odd = (stop[1] - start[1]) % 2
        invert = ((stop[1] - start[1]) // 2 + odd) % 2
        a = start[0], h, z
        a = self.up(a, h + 4)
        d = (1 if stop[0] > start[0] else -1, 0, 0)
        face = _opposite(tuple(-v for v in d))
        if odd:
            q = _shift(a, d)
            self.put(q, f"redstone_wall_torch[facing={face}]")
            a = _shift(q, lvs.UP)
            self.solid(a)
        if invert:
            self.put(_shift(a, d), f"redstone_wall_torch[facing={face}]")
            self.diode(lvs.shift(a, d, 2), d)
            a = lvs.shift(a, d, 3)
            self.solid(a)
        b = stop[0], a[1], z
        self.solid(b)
        self.wire(a, b)
        b = self.up(b, b[1] + 4)
        c = stop[0], b[1], stop[2]
        self.solid(c)
        self.wire(b, c)
        self.up(c, stop[1], attached=True)


def place(spec, masters):
    """Keep the sequential master in place and allocate exterior tracks for all ports."""
    require(identifier(spec["top"]) and len(masters) >= 2, "invalid network top or master count")
    span = spec["span"]
    require(type(span) is int and 7 <= span <= 256, "use a span of 7..256")
    links, order = expand(masters, spec["connections"])
    names = portmap(masters, links)
    clocked = [k for k, m in masters.items() if m.layout.get("clock")]
    require(len(clocked) <= 1, "use one clocked core with a combinational peripheral network")
    root = clocked[0] if clocked else next(iter(masters))
    pdk = masters[root].pdk
    require(all(m.pdk == pdk for m in masters.values()), "different process profiles")
    c = Wiring(pdk["palette"])
    offsets = {}
    towers = {}
    margins = {}
    lane_depth = {}
    connected = {p for link in links for p in link}
    for inst, m in masters.items():
        used = [p for p in m.layout["pads"] if (inst, p["name"]) in connected]
        groups = defaultdict(list)
        for pad in used:
            groups[pad["facing"]].append(pad)
        width = 0
        for face, group in groups.items():
            # Stagger north and south escapes on the side furthest from the body.
            group.sort(
                key=lambda p: (
                    -p["contact"][0],
                    -p["contact"][1] if p["kind"] == "output" else p["contact"][1],
                )
            )
            for i, p in enumerate(group):
                depth = 4 + 4 * i
                lane_depth[inst, p["name"]] = depth
                if face in ("east", "west"):
                    towers[inst, p["name"]] = lvs.shift(p["socket"], lvs.SIDE[face], depth)[0]
                width = max(width, depth)
        extension = width
        for p in used:
            if p["facing"] not in ("east", "west"):
                extension += 4
                towers[inst, p["name"]] = m.layout["high"][0] + extension
        margins[inst] = extension + 4
    # Logical rank determines the order, not the placement. Translate all
    # coordinates back into the fixed core frame after solving the constraints.
    x = 0
    offsets = {}
    for inst in order:
        m = masters[inst]
        offset_x = x + margins[inst] - m.layout["low"][0]
        predecessors = [(a, b) for a, b in links if b[0] == inst]
        ys = [offsets[a[0]][1] + masters[a[0]].layout["outputs"][a[1]][1] for a, _ in predecessors]
        ty = 0
        if ys:
            ty = max(ys) + 16 - min(m.layout["inputs"][b[1]][1] for _, b in predecessors)
        offsets[inst] = (offset_x, ty, 0)
        x = m.layout["high"][0] + offset_x + margins[inst] + span
    origin = offsets[root]
    offsets = {k: tuple(v - u for v, u in zip(t, origin)) for k, t in offsets.items()}
    frozen = spec.get("anchors", {})
    for inst, anchor in frozen.items():
        require(inst in masters, "missing fixed master")
        offsets[inst] = tuple(anchor["offset"])
    contacts = {}
    views = {}
    external = {"inputs": {}, "outputs": {}}
    pads = []
    clock = None
    registers = {}
    events = []
    state = {}
    protected = set()
    initial = {}
    extra = {}
    destinations = {dst for _, dst in links}
    for inst, m in masters.items():
        t = offsets[inst]
        require(len(t) == 3 and all(type(v) is int for v in t), "invalid placement anchor")

        def move(q):
            return _shift(q, t)

        c.owner = inst
        replaced = {tuple(m.layout["inputs"][pin]) for k, pin in destinations if k == inst}
        points = []
        for x, y, z, raw, tag, role in m.layout["blocks"]:
            if (x, y, z) in replaced:
                continue
            q = move((x, y, z))
            points.append(q)
            c.owner = inst + "." + tag
            c.put(q, raw, role)
        footprint = {k: move(m.layout[k]) for k in ("low", "high")}
        c.die[inst] = footprint
        views[inst] = dict(
            module=m.top,
            offset=t,
            keepout=footprint,
            signoff_sha256=m.seal,
            blocks=len(points),
            delay_rt=m.physical.stats["delay_rt"],
            rotation=0,
            pins=[],
        )
        for p in m.layout["pads"]:
            pin = p["name"]
            shifted = dict(p, contact=move(p["contact"]), socket=move(p["socket"]))
            views[inst]["pins"].append(shifted)
            if p["kind"] == "run":
                pads.append(shifted)
                continue
            if (inst, pin) in connected:
                require(
                    p["kind"] != "output" or p["socket"] == p["contact"],
                    "need a strong output lamp",
                )
                contacts[inst, pin] = shifted
                if p["kind"] == "input":
                    protected.update((shifted["contact"], _shift(shifted["contact"], lvs.DOWN)))
                continue
            name = names[inst, pin]
            group = "outputs" if p["kind"] == "output" else "inputs"
            external[group][name] = shifted["contact"]
            pads.append(dict(shifted, name=name))
        if m.layout.get("clock"):
            require(t == (0, 0, 0), "the clocked core must retain its placement")
            clock = names[inst, m.layout["clock"]]
            registers = {f"u_{inst}.{k}": v for k, v in m.layout["registers"].items()}
            state = {
                f"u_{inst}.{k}": m.layout.get("idle_state", {}).get(k, 0)
                for k in m.layout["registers"]
            }
            initial = {f"u_{inst}.{k}": v for k, v in m.layout.get("initial_state", {}).items()}
            events = m.layout["events"]
            for key in ("oscillator", "program_rom", "clock_link"):
                if m.layout.get(key):
                    extra[key] = m.layout[key]
    require(external["outputs"], "no visible output lamps")
    existing = set(c.blocks)
    sites = {}
    for key, pad in contacts.items():
        inst, pin = key
        c.owner = f"LINK.{inst}.{pin}"
        sites[key] = c.lead(pad, towers[key] + offsets[inst][0], lane_depth[key])
    require(len(set(p[0] for p in sites.values())) == len(sites), "overlapping approach columns")
    zmin = min(min(p[2] for p in c.blocks), min(die["low"][2] for die in c.die.values())) - 6
    paths = []
    heights = {src: sites[src][1] + 4 for src, _ in links}
    lanes = [zmin - i * 6 - (zmin - sites[src][2]) % 2 for i, (src, _) in enumerate(links)]
    for src in heights:
        c.owner = f"LINK.{src[0]}.{src[1]}"
        root = c.up(sites[src], heights[src])
        for z in sorted((z for z, (sender, _) in zip(lanes, links) if src == sender), reverse=True):
            tap = root[0], root[1], z
            c.solid(tap)
            c.wire(root, tap)
            root = tap
    for i, (src, dst) in enumerate(links):
        c.owner = f"LINK.net{i}"
        a = sites[src]
        b = sites[dst]
        c.route(a, b, lanes[i], heights[src])
        paths.append(
            dict(
                source=list(src),
                target=list(dst),
                launch=contacts[src]["contact"],
                driver=_shift(contacts[src]["contact"], lvs.SIDE[contacts[src]["facing"]]),
                reader=contacts[dst]["contact"],
                socket=contacts[dst]["socket"],
                lane=lanes[i],
            )
        )
    for pos in c.blocks.keys() - existing:
        if pos in protected:
            continue
        for bounds in c.die.values():
            require(
                not all(a <= v <= b for a, b, v in zip(bounds["low"], bounds["high"], pos)),
                f"wire enters master keepout at {pos}",
            )
    bounds = box(c.blocks)
    require(
        pdk["min_y"] <= bounds["low"][1] <= bounds["high"][1] <= pdk["max_y"],
        "placement exceeds build height",
    )
    if initial:
        extra.update(initial_state=initial, idle_state=state)
    return dict(
        format="weave/3",
        top=spec["top"],
        brand="MineChip",
        **external,
        clock=clock,
        registers=registers,
        pads=pads,
        events=events,
        masters=views,
        chip_network=paths,
        stages=[],
        cells=[],
        vias=[],
        **bounds,
        size=[b - a + 1 for a, b in zip(bounds["low"], bounds["high"])],
        spawn=[bounds["low"][0] - 4, 59, bounds["low"][2] - 4],
        yaw=-45,
        pitch=-55,
        blocks=[[*p, *parts] for p, parts in c.blocks.items()],
        **extra,
    )
