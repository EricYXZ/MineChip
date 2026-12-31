"""Physical package pin checks for block layouts with external contacts.

Treat port names and terminal coordinates as a proposed correspondence only.
The material, mounting face, load, direction, isolation, actual exposed edge
and source are determined from the blocks, never from net or class tags.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping

from .. import lvs


def require(condition, code, pos, reason):
    if not condition:
        raise lvs.RuleError("PAD." + code, pos, reason)


def _pos(pos):
    require(
        isinstance(pos, (list, tuple))
        and len(pos) == 3
        and all(type(x) is int for x in pos),
        "POSITION",
        None,
        f"invalid block position {pos!r}",
    )
    return tuple(pos)


def _cone(graph, sinks):
    """Reverse reachability across signed edges. State Q cuts the feedback."""
    todo = [abs(n) for n in graph[sinks].values()]
    seen = set()
    while todo:
        node = todo.pop()
        if node in seen:
            continue
        seen.add(node)
        require(node in graph["nodes"], "GRAPH", None, f"missing node {node}")
        op, args = graph["nodes"][node]
        if op not in {"STATE", "IN"}:
            todo.extend(abs(v) for v in args)
    return seen


class _Surface:
    """Query one terminal neighborhood at a time without duplicating the LVS index."""

    def __init__(self, layout, *, bounds=None):
        # The in-memory placer stores a coordinate map. Serialized and
        # read-back layouts use an explicit sequence of voxel records.
        raw = layout["blocks"]
        self.blocks = raw if isinstance(raw, Mapping) else lvs.layout_blocks(layout)
        require(self.blocks, "EMPTY", None, "no package blocks")
        self.distributed = layout.get("distributed_io", False)
        require(type(self.distributed) is bool, "MODE", None, "invalid distributed IO selector")
        self.registers = layout.get("registers", {})
        self.taps = {}
        self.paths = {}
        self.output_routes = {
            _pos(row["contact"]): row for row in layout.get("io_package", {}).get("routes", ())
            if row["kind"] == "output" and row["mode"] == "route"
        }
        self.package = layout.get("io_package")
        self.logic_paths = {}
        if self.distributed:
            for name, reg in self.registers.items():
                if "slave" in reg and ("master" in reg or "feedback" in reg):
                    key = "branch" if "branch" in reg else "feedback" if "feedback" in reg else "q"
                    self.taps.setdefault(_pos(reg[key]), []).append((name, key))
        self.limit = {}
        for name, delta in lvs.SIDE.items():
            axis = 0 if delta[0] else 2
            sign = delta[axis]
            limit = (max(sign * p[axis] for p in self.blocks) if bounds is None
                     else sign * bounds[int(sign > 0)][axis])
            self.limit[name] = (axis, limit, sign)

    def at(self, p):
        return lvs.parse(self.blocks.get(p, "air"))

    def strong(self, socket):
        sources = set()
        for delta in lvs.DIRECTIONS:
            q = lvs.shift(socket, delta)
            kind, props = self.at(q)
            front = lvs.FACING.get(props.get("facing", "north"))
            if (
                kind in lvs.DIODES | {"observer"}
                and delta == front
                or kind in lvs.TORCH
                and delta == lvs.DOWN
            ):
                sources.add(q)
            elif kind == "lever":
                normal = {"wall": front, "floor": lvs.UP, "ceiling": lvs.DOWN}.get(
                    props.get("face", "wall")
                )
                if normal == delta:
                    sources.add(q)
        return sources

    def lamp_sources(self, p):
        """A lamp responds both to adjacent solid blocks and weak direct power."""
        sources = self.strong(p)
        for delta in lvs.DIRECTIONS:
            q = lvs.shift(p, delta)
            kind, props = self.at(q)
            if lvs.conductor(kind):
                sources.update(self.strong(q))
            elif kind == "lever":
                sources.add(q)
            elif kind in lvs.TORCH:
                normal = (
                    lvs.UP
                    if kind == "redstone_torch"
                    else lvs.FACING.get(props.get("facing", "north"))
                )
                if delta != normal:
                    sources.add(q)
        return sources

    def loads(self, socket):
        """First receivers of power from the lever's conductive support."""
        receivers = set()
        for delta in lvs.DIRECTIONS:
            q = lvs.shift(socket, delta)
            kind, props = self.at(q)
            back = lvs.FACING.get(props.get("facing", "north"))
            if (
                kind in lvs.DIODES
                and back
                and lvs.shift(q, back) == socket
                or kind == "redstone_torch"
                and delta == lvs.UP
                or kind == "redstone_wall_torch"
                and delta == back
                or kind in {lvs.LAMP, lvs.TRAP, lvs.RAIL, lvs.BULB}
            ):
                receivers.add(q)
        return receivers

    def _unlocked(self, p):
        _, props = self.at(p)
        back = lvs.SIDE.get(props.get("facing", "north"))
        require(back is not None, "FACE", p, "invalid output diode orientation")
        require(
            props.get("locked", "false") == "false"
            and not any(self.at(q)[0] in lvs.DIODES and p[1] == q[1]
                        and (q[0] - p[0]) * back[0] + (q[2] - p[2]) * back[2] == 0
                        for q in self.strong(p)),
            "LOCK", p, "a distributed output cannot have a side lock",
        )
        below = self.at(lvs.shift(p, lvs.DOWN))[0]
        require(lvs.conductor(below) or lvs.glass(below), "SUPPORT", p, "unsupported output")
        return back

    def _die_output(self, p, socket, behind, *, logic=False):
        """Check the actual gate landing or walk the positive Q path."""
        kind, props = self.at(p)
        require(kind == "repeater" and props.get("delay", "1") == "1",
                "REPEATER", p, "expected one-RT distributed output repeater")
        require(socket == behind == lvs.shift(p, self._unlocked(p)),
                "FACE", p, "output must point away from its immediate socket")
        owners = self.taps.get(socket, ())
        prefix = []
        if p in self.output_routes:
            from .hybrid_package import output_path
            root, chain, _ = output_path(self, p, socket, self.output_routes[p])
            # Walk back from the positive contact. A torch's *output* has the
            # current phase, only its input and earlier drivers change phase.
            phase = False
            for q in chain[1:]:
                prefix.append((q, phase))
                phase ^= self.at(q)[0] in lvs.TORCH
            require(not phase, "POLARITY", p, "inverted package extension")
        else:
            root = socket
        if logic:
            require(not owners, "REGISTER", socket, "logic contact aliases a registered tap")
            sources = self.strong(root)
            require(len(sources) == 1 and self.at(next(iter(sources)))[0] in lvs.TORCH,
                    "DRIVER", root, "logic landing needs its own vertical inverter")
            self.logic_paths[p] = [p, *(q for q, _ in prefix), next(iter(sources))]
            self.paths[p] = prefix
            return dict(device="repeater", delay_rt=1, tap="logic")
        require(len(owners) == 1, "REGISTER", socket, "expected one registered Q or branch")
        [(name, key)] = owners
        reg = self.registers[name]
        base = _pos(reg.get("feedback", reg["q"]))
        if key == "branch":
            require(base != socket, "REGISTER", socket, "branch aliases its own Q")
        at, inverted, seen = root, False, set()
        path = prefix
        while True:
            require(at not in seen, "LOOP", at, "loop between Q and output contact")
            seen.add(at)
            material = self.at(at)[0]
            require(lvs.conductor(material) and material not in (lvs.TIE, lvs.LAMP),
                    "SOCKET", at, "non-conductive or display socket")
            sources = self.strong(at)
            require(len(sources) == 1, "DRIVER", at, "one isolated strong source required")
            (source,) = sources
            kind, props = self.at(source)
            path.append((source, inverted))
            if at == base:
                require(kind in lvs.DIODES and not inverted, "POLARITY", at,
                        "output must reproduce the positive registered Q")
                break
            if kind in lvs.TORCH:
                inverted = not inverted
                if kind == "redstone_torch":
                    at = lvs.shift(source, lvs.DOWN)
                else:
                    facing = lvs.SIDE.get(props.get("facing", "north"))
                    require(facing is not None, "FACE", source, "invalid branch inverter")
                    at = lvs.shift(source, facing, -1)
            else:
                require(kind == "repeater", "DRIVER", source, "unsupported Q branch driver")
                at = lvs.shift(source, self._unlocked(source))
        self.paths[p] = path
        return dict(device="repeater", delay_rt=1, register=name, tap=key)

    def check_register(self, pin, result):
        """Independently trace the extracted output to its positive state cut."""
        graph = result.graph
        name = pin["register"]
        p = tuple(pin["contact"])
        stored = graph["state"].get(name)
        reg = self.registers[name]
        actual = result.stats["clock_paths"].get(name, {})
        if "feedback" in reg:
            require(stored and actual.get("storage") == reg.get("storage") == "locked_repeater"
                    and actual.get("column_height") and actual.get("receiver")
                    and _pos(reg["slave"]) == _pos(reg["q"]) == _pos(actual.get("q"))
                    and _pos(reg["lock"]) == _pos(actual.get("lock")),
                    "REGISTER", p, "gated feedback differs from LVS")
        else:
            require(stored and all(_pos(reg[k]) == _pos(actual.get(k)) for k in ("master", "slave")),
                    "REGISTER", p, "registered source differs from LVS")
        expected = [p, *(q for q, _ in self.paths[p])]
        node = graph["outputs"][pin["name"]]
        seen, sites, inverted = set(), [], False
        while True:
            require(node in graph["nodes"] and node not in seen,
                    "GRAPH", p, "missing or cyclic registered output path")
            seen.add(node)
            site = _pos(graph["positions"][node])
            sites.append(site)
            require(result.ids.get(site) == node, "GRAPH", site, "unbound output device")
            op, args = graph["nodes"][node]
            if node == stored:
                require(op == "STATE" and not args and not inverted
                        and site == _pos(actual["q"]) and sites[:len(expected)] == expected,
                        "GRAPH", p, "output and registered Q path disagree")
                return
            require(op in ("NOT", "BUF") and len(args) == 1 and args[0] > 0
                    and (op == "NOT") == (self.at(site)[0] in lvs.TORCH)
                    and result.deps.get(site) == (_pos(graph["positions"][args[0]]),),
                    "GRAPH", site, "output is not an isolated registered level")
            inverted ^= op == "NOT"
            node = args[0]

    def inspect(self, pad):
        name, kind = pad["name"], pad["kind"]
        p, s = _pos(pad["contact"]), _pos(pad["socket"])
        face = pad["facing"]
        require(face in lvs.SIDE, "FACE", p, "expected a horizontal outward normal")
        normal = lvs.SIDE[face]
        edge = lvs.shift(p, normal)
        require(
            self.at(edge)[0] == "air",
            "BLOCKED",
            edge,
            f"{name} cannot be reached from outside",
        )
        axis, limit, sign = self.limit[face]
        distributed = self.distributed and kind == "output"
        require(
            (distributed and self.package is None) or sign * p[axis] == limit,
            "EXTERIOR",
            p,
            f"{name} is inset from the {face} package edge",
        )
        behind = lvs.shift(p, normal, -1)
        body, props = self.at(p)
        material = self.at(s)[0]
        require(
            lvs.conductor(material) and material != lvs.TIE,
            "SOCKET",
            s,
            f"{name} has no conductive socket ({material})",
        )
        sources = self.strong(s)
        loads = set()
        details = {}
        if distributed:
            require(pad.get("source") in (None, "logic"), "MAP", p, "invalid output source")
            details = self._die_output(p, s, behind, logic=pad.get("source") == "logic")
        elif kind == "output":
            require(
                body == lvs.LAMP,
                "LAMP",
                p,
                f"expected output lamp for {name}, got {body}",
            )
            require(
                s in {p, behind}, "SOCKET", s, f"{name} lamp does not touch its socket"
            )
            require(
                len(sources) == 1 and self.lamp_sources(p) == sources,
                "DRIVER",
                p,
                f"{name} requires one isolated strong source at {s}",
            )
            if s == p:
                require(
                    behind in sources,
                    "FACE",
                    p,
                    f"{name} has no inward driver on this face",
                )
        else:
            require(
                body == "lever", "LEVER", p, f"expected lever for {name}, got {body}"
            )
            require(
                props.get("face", "wall") == "wall"
                and props.get("facing", "north") == face
                and s == behind,
                "MOUNT",
                p,
                f"{name} is not mounted on the specified inner face",
            )
            require(
                sources == {p},
                "DRIVER",
                s,
                f"{name} is not the unique strong source of its socket",
            )
            loads = self.loads(s)
            for link in (self.package or {}).get("links", ()):
                if link.get("feed") != "column" or _pos(link["contact"]) != p:
                    continue
                source = _pos(link["source"])
                require(
                    self.at(source)[0] == lvs.TRAP
                    and source in {lvs.shift(p, d) for d in lvs.SIDE.values()},
                    "LOAD", p, "the observer column has no adjacent trigger",
                )
                loads.add(source)
        return {
            **details,
            "name": name,
            "kind": kind,
            "contact": list(p),
            "socket": list(s),
            "facing": face,
            "material": material,
            "drivers": [list(x) for x in sorted(sources)],
            "loads": [list(x) for x in sorted(loads)],
        }


def verify(layout, result=None):
    """Check package geometry and reachability against an existing LVS result.

    Missing package metadata is allowed for legacy designs. Once a pad list
    is present every external port must have exactly one corresponding pad.
    A declared unused input remains a working physical switch and is marked NC.
    """
    if "pads" not in layout:
        require(not layout.get("distributed_io"), "MAP", None,
                "distributed IO requires a complete pin map")
        return {
            "status": "SKIP",
            "reason": "no package pin map",
            "contacts": 0,
            "nc": [],
        }
    surface = _Surface(layout)
    if surface.distributed:
        require(not layout.get("display") and not layout.get("lamp_panel"),
                "DISPLAY", None, "distributed IO cannot include a display")
        lamp = next((p for p in surface.blocks if surface.at(p)[0] == lvs.LAMP), None)
        require(lamp is None, "LAMP", lamp, "distributed IO requires a bare die")
    clock = layout.get("clock")
    expected = {
        ("clock" if k == clock else "input", k): _pos(p)
        for k, p in layout["inputs"].items()
    }
    expected.update({("output", k): _pos(p) for k, p in layout["outputs"].items()})
    osc = layout.get("oscillator")
    if osc:
        expected["run", "RUN"] = _pos(osc["run"])
        require(
            clock in layout["inputs"]
            and _pos(osc["clock"]) == expected["clock", clock],
            "CLOCK",
            None,
            "oscillator is bound to another step input",
        )
    require(
        len(expected) == len(set(expected.values())),
        "ALIAS",
        None,
        "two ports share a physical terminal",
    )
    used = set()
    pins = []
    require(
        isinstance(layout["pads"], (list, tuple)), "MAP", None, "expected a pad list"
    )
    for pad in layout["pads"]:
        require(
            isinstance(pad, dict)
            and {"name", "kind", "contact", "socket", "facing"} <= pad.keys(),
            "MAP",
            None,
            "incomplete pad record",
        )
        key = (pad["kind"], pad["name"])
        p = _pos(pad["contact"])
        require(
            key in expected and expected[key] == p,
            "BIND",
            p,
            f"unbound or misplaced pin {key}",
        )
        require(key not in used, "ALIAS", p, f"duplicate pad {key}")
        used.add(key)
        pins.append(surface.inspect(pad))
    require(
        used == expected.keys(),
        "MISSING",
        None,
        f"missing pads {sorted(set(expected) - used)}",
    )
    if result is None:
        result = lvs.extract(layout, surface.blocks)
    graph = result.graph
    require(
        set(graph["inputs"]) == set(layout["inputs"]) - {clock}
        and graph["clock"] == clock
        and set(graph["outputs"]) == set(layout["outputs"]),
        "GRAPH",
        None,
        "port set differs from LVS",
    )
    out_cone = _cone(graph, "outputs")
    next_cone = _cone(graph, "next")
    nc = []
    for pin in pins:
        p = tuple(pin["contact"])
        name, kind = pin["name"], pin["kind"]
        if kind in {"input", "output"}:
            node = graph[kind + "s"][name]
            require(
                result.ids.get(p) == node and tuple(graph["positions"][node]) == p,
                "GRAPH",
                p,
                f"{name} physical and graph terminals disagree",
            )
        if kind == "output":
            require(
                set(result.deps.get(p, ())) == {tuple(pin["drivers"][0])},
                "GRAPH",
                p,
                f"{name} has a different output driver in LVS",
            )
            if surface.distributed and pin["tap"] == "logic":
                path = surface.logic_paths[p]
                for q, driver in zip(path, path[1:]):
                    op, args = graph["nodes"][result.ids[q]]
                    require(op == ("NOT" if surface.at(q)[0] in lvs.TORCH else "BUF")
                            and tuple(args) == (result.ids.get(driver),),
                            "GRAPH", q, "incorrect package output projection")
                require(graph["nodes"][result.ids[path[-1]]][0] == "NOT",
                        "GRAPH", p, "output must reproduce its extracted logic driver")
            elif surface.distributed:
                surface.check_register(pin, result)
            pin["connection"] = "driven"
            continue
        if kind == "input":
            reachable = []
            if node in out_cone:
                reachable.append("output")
            if node in next_cone:
                reachable.append("next")
            pin["reaches"] = reachable
            if not reachable:
                pin["connection"] = "NC"
                nc.append(name)
                continue
        require(pin["loads"], "LOAD", p, f"no receiver on {name}'s powered socket")
        # The validated oscillator's RUN branch is cut out of the data DAG.
        if kind != "run":
            # A rail receiver is collapsed to a single lever -> comparator
            # edge only after the unbranched rail span and bulb are verified.
            via_rail = any(
                surface.at(tuple(q))[0] == lvs.RAIL for q in pin["loads"]
            ) and any(
                args == (p,) and surface.at(device)[0] == "comparator"
                for device, args in result.deps.items()
            )
            # The dense feed has no launch repeater. Its only mechanical
            # load is the hinge beneath the lever seat. LVS has recovered
            # that wall, so the first data node is the physical reader.
            via_wall = any(
                (link.get("feed") == "column" or (
                    link.get("feed") == "lever"
                    and _pos(link["source"]) == lvs.shift(_pos(pin["socket"]), lvs.DOWN)
                ))
                and _pos(link["contact"]) == p
                and list(link["source"]) in pin["loads"]
                and surface.at(_pos(link["source"]))[0] == lvs.TRAP
                and result.deps.get(_pos(link["reader"])) == (p,)
                for link in (surface.package or {}).get("links", ())
            )
            require(
                via_rail or via_wall or any(p in result.deps.get(tuple(q), ()) for q in pin["loads"]),
                "LOAD",
                p,
                f"{name} has no physical first-stage receiver in LVS",
            )
        pin["connection"] = "control" if kind in {"clock", "run"} else "connected"
    counts = Counter(p["kind"] for p in pins)
    return {
        **({"distributed_io": True} if surface.distributed else {}),
        "status": "PASS",
        "contacts": len(pins),
        "inputs": counts["input"],
        "outputs": counts["output"],
        "clocks": counts["clock"],
        "run": counts["run"],
        "connected_inputs": counts["input"] - len(nc),
        "nc": sorted(nc),
        "pins": pins,
    }


def publish(out, layout, physical):
    """Bind the emitted package contacts to an independently extracted array.

    Standalone mask ROM and word SRAM bypass the usual placement search.
    Keep the full map under the same name and the same compact report schema
    used by logic and hierarchical builds. Closure re-reads both from disk.
    """
    from ..export import dump

    pins = verify(layout, physical)
    dump(out / "pin-map.json", pins)
    return {k: v for k, v in pins.items() if k != "pins"}
