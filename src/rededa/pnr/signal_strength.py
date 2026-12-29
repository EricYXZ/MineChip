"""Static Java redstone strength from the placed, directed block rows.

The analysis starts at the requested probes, follows every possible driver
and ignores role labels and stored powered/lit flags. It models acyclic,
dust-free circuits. Delay is the longest path in redstone ticks, including
the selected diode or torch. A transient pulse or torch burnout is outside
this settled model.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

_UP = (0, 1, 0)
_DOWN = (0, -1, 0)
_FACING = {
    "east": (1, 0, 0),
    "west": (-1, 0, 0),
    "south": (0, 0, 1),
    "north": (0, 0, -1),
}
_DIRECTIONS = (*_FACING.values(), _UP, _DOWN)
_COLORS = "white orange magenta light_blue yellow lime pink gray light_gray cyan purple blue brown green red black".split()
_SOLID = {
    "stone",
    "smooth_stone",
    "cobblestone",
    "deepslate",
    "stone_bricks",
    "dirt",
    "quartz_block",
    "smooth_quartz",
    "iron_block",
    "gold_block",
    "diamond_block",
    "emerald_block",
    "lapis_block",
    "coal_block",
    "obsidian",
    "bedrock",
    "terracotta",
    "bricks",
    "sandstone",
    "granite",
    "diorite",
    "andesite",
    *(color + suffix for color in _COLORS for suffix in ("_concrete", "_terracotta", "_wool")),
    *(
        wood + "_planks"
        for wood in "oak spruce birch jungle acacia dark_oak mangrove cherry bamboo crimson warped pale_oak".split()
    ),
}
_GLASS = {"glass", "tinted_glass", *(c + "_stained_glass" for c in _COLORS)}
_DIODES = {"compare", "subtract", "repeater"}
_DEFAULTS = {
    "redstone_torch": {"lit": "true"},
    "redstone_wall_torch": {"lit": "true", "facing": "north"},
    "lever": {"powered": "false", "face": "wall", "facing": "north"},
    "repeater": {"powered": "false", "locked": "false", "delay": "1", "facing": "north"},
    "comparator": {"powered": "false", "mode": "compare", "facing": "north"},
    "composter": {"level": "0"},
    "barrel": {"facing": "north", "open": "false"},
}


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _pos(value):
    _require(
        isinstance(value, (tuple, list)) and len(value) == 3 and all(type(v) is int for v in value),
        f"invalid block coordinate {value!r}",
    )
    return tuple(value)


def _add(p, delta):
    return p[0] + delta[0], p[1] + delta[1], p[2] + delta[2]


def _neg(d):
    return -d[0], -d[1], -d[2]


@lru_cache(maxsize=512)
def _parse(raw):
    name, sep, rest = raw.removeprefix("minecraft:").partition("[")
    if not sep:
        if name in _SOLID:
            return "solid", None, 0
        if name in _GLASS:
            return "glass", None, 0
        if name in ("air", "void_air", "cave_air"):
            return "air", None, 0
        if name == "redstone_block":
            return "power", None, 15
    _require(name in _DEFAULTS, f"unsupported strength primitive {raw!r}")
    props = _DEFAULTS[name].copy()
    if sep:
        _require(rest.endswith("]"), f"invalid block syntax: {raw}")
        fields = set()
        for item in rest[:-1].split(","):
            k, _, value = item.partition("=")
            _require(k in props and k not in fields and value, f"invalid block property: {raw}")
            fields.add(k)
            props[k] = value
    for k in ("lit", "powered"):
        _require(props.get(k, "false") in ("true", "false"), f"invalid {k}: {raw}")
    if name == "barrel":
        _require(props["facing"] == "up" and props["open"] == "false", f"expected a closed top-loading barrel: {raw}")
        return "barrel", None, 0
    if name == "composter":
        _require(props["level"] in "0 1 2 3 4 5 6 8".split(), f"unstable composter: {raw}")
        return "composter", None, int(props["level"])
    if name == "redstone_torch":
        return "torch", _DOWN, 1
    _require(props["facing"] in _FACING, f"invalid direction: {raw}")
    face = _FACING[props["facing"]]
    if name == "redstone_wall_torch":
        return "torch", _neg(face), 1
    if name == "lever":
        attach = {"floor": _DOWN, "ceiling": _UP, "wall": _neg(face)}
        _require(props["face"] in attach, f"invalid lever attachment: {raw}")
        return "lever", attach[props["face"]], 0
    # Java's diode 'facing' property points to the rear input.
    if name == "repeater":
        _require(props["locked"] == "false", f"locked repeater: {raw}")
        _require(props["delay"] in ("1", "2", "3", "4"), f"invalid delay: {raw}")
        return "repeater", face, int(props["delay"])
    _require(props["mode"] in ("compare", "subtract"), f"invalid comparator mode: {raw}")
    return props["mode"], face, 1


class _Layout:
    def __init__(self, rows, *, barrels=()):
        self.barrels = frozenset(barrels)
        self.cells = {}
        self.controls = set()
        for row in rows:
            _require(isinstance(row, (list, tuple)) and len(row) >= 4, "invalid block row")
            p = _pos(row[:3])
            raw = row[3]
            _require(
                isinstance(raw, str) and p not in self.cells, f"invalid or overlapping block at {p}"
            )
            self.cells[p] = raw
            if raw.removeprefix("minecraft:").partition("[")[0] == "lever":
                self.controls.add(p)

    def at(self, p):
        return _parse(self.cells.get(p, "air"))

    def support(self, p, delta):
        block = _add(p, delta)
        _require(
            self.at(block)[0] in ("solid", "glass"), f"missing attachment or support at {block}"
        )
        return block

    def drivers(self, p):
        # Only a directed diode, an attached lever, or a torch directly
        # below can strongly energize an ordinary solid in this subset.
        # A second solid can never forward this charge.
        for delta in _DIRECTIONS:
            q = _add(p, delta)
            kind, face, _ = self.at(q)
            if (
                (kind in _DIODES and face == delta)
                or (kind == "lever" and face == _neg(delta))
                or (kind == "torch" and delta == _DOWN)
            ):
                yield q

    def equation(self, p):
        kind, face, arg = self.at(p)
        if kind == "barrel":
            _require(p in self.barrels, f"undeclared analog port at {p}")
            return "barrel", (), p, 0
        if kind in ("power", "composter", "glass"):
            return "constant", (), arg, 0
        if kind == "solid":
            return "max", tuple(self.drivers(p)), 0, 0
        if kind == "lever":
            self.support(p, face)
            return kind, (), p, 0
        if kind == "torch":
            return kind, (self.support(p, face),), 0, 1
        _require(kind in _DIODES, f"missing device at {p}")
        self.support(p, _DOWN)
        back = _add(p, face)
        rear, direction, _ = self.at(back)
        _require(rear != "air", f"undriven rear input at {p}")
        _require(rear not in _DIODES or direction == face, f"misdirected rear diode at {p}")
        _require(rear != "torch" or direction != _neg(face), f"invalid torch attachment at {p}")
        _require(
            rear not in ("composter", "barrel") or kind != "repeater", f"repeater cannot read {rear} at {p}"
        )
        sides = []
        dx, _, dz = face
        for delta in ((dz, 0, dx), (-dz, 0, -dx)):
            side = _add(p, delta)
            other, d, _ = self.at(side)
            if other in _DIODES and d == delta:
                _require(kind != "repeater", f"possible repeater side lock at {p}")
                sides.append(side)
            elif other == "power" and kind != "repeater":
                sides.append(side)
        # A rear container through a conductor overrides signal 0..14.
        # A direct charge of 15 takes precedence over that container.
        override = -1
        if kind != "repeater" and rear == "solid":
            beyond, _, level = self.at(_add(back, face))
            _require(beyond != "barrel", f"indirect barrel connection at {p}")
            if beyond == "composter":
                override = level
        return kind, (back, *sides), override, arg


@dataclass(frozen=True, slots=True)
class Network:
    """An immutable evaluation order for repeated lever vectors."""

    _ops: tuple
    _controls: frozenset
    _probes: tuple
    delay_rt: int

    def simulate(self, levers):
        """Return probe strengths in caller order and the longest delay in RT."""
        _require(isinstance(levers, dict), "expected a lever position mapping")
        for key, value in levers.items():
            _require(
                _pos(key) in self._controls and type(value) is bool, f"invalid lever setting {key}"
            )
        values = []
        for op, pins, arg in self._ops:
            if op == "constant":
                result = arg
            elif op == "lever":
                _require(arg in levers, f"missing lever setting at {arg}")
                result = 15 if levers[arg] else 0
            elif op == "max":
                result = max((values[i] for i in pins), default=0)
            elif op == "torch":
                result = 0 if values[pins[0]] else 15
            elif op == "repeater":
                result = 15 if values[pins[0]] else 0
            else:
                rear = values[pins[0]]
                if arg >= 0 and rear < 15:
                    rear = arg
                side = max((values[i] for i in pins[1:]), default=0)
                if op == "compare":
                    result = rear if rear >= side else 0
                else:
                    result = max(0, rear - side)
            values.append(result)
        return [values[i] for i in self._probes], self.delay_rt


def compile_network(rows, probes) -> Network:
    """Resolve the fan-in of all probes once. Reject feedback and unknown contacts."""
    layout = _Layout(rows)
    requested = [_pos(q) for q in probes]
    _require(requested, "expected at least one signal probe")
    indices, visiting, ops, arrival = {}, set(), [], []
    for root in requested:
        stack = [(root, None)]
        while stack:
            p, equation = stack.pop()
            if p in indices:
                continue
            if equation is None:
                _require(p not in visiting, f"combinational feedback at {p}")
                visiting.add(p)
                equation = layout.equation(p)
                stack.append((p, equation))
                stack.extend((q, None) for q in equation[1] if q not in indices)
            else:
                visiting.remove(p)
                op, sources, arg, delay = equation
                pins = tuple(indices[q] for q in sources)
                arrival.append(delay + max((arrival[i] for i in pins), default=0))
                indices[p] = len(ops)
                ops.append((op, pins, arg))
    outputs = tuple(indices[p] for p in requested)
    return Network(
        tuple(ops), frozenset(layout.controls), outputs, max(arrival[i] for i in outputs)
    )


def simulate(rows, levers, probes):
    """Evaluate a single vector against the device geometry, with no game runtime."""
    return compile_network(rows, probes).simulate(levers)
