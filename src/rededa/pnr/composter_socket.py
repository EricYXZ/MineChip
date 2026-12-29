"""Adapt the compact multilevel ROM to an already fixed, binary CPU port.

This is a physical packaging experiment. The CPU's six address connections
and all thirty-two first-layer terminals are fixed, including their order.
Each group of three ADC outputs shares a row. Three heights carry these
signals west, then a Z plane and a common X plane fan them out to the
two-block-pitch binary risers. No analog node leaves the read-only tile.
"""

from __future__ import annotations

import math

from .. import composter_rom, signal_strength
from .breakout import lift
from ..clocktree import straight
from ..voxel import Chip


def _check(ok, msg):
    if not ok:
        raise ValueError("composter adapter: " + msg)


class _Routing:
    put = Chip.put
    solid = Chip.solid
    wall_torch = Chip.wall_torch
    diode = Chip.diode

    def __init__(self, palette):
        self.palette = palette
        self.blocks = {}
        self.tags = {}
        self.classes = {}
        self.tag = "ROM"
        self.role = "input"


def connect(pins, words, palette):
    x, y = pins["x"], pins["y"]
    _check(
        type(x) is int and type(y) is int and -64 <= y <= 265, "invalid adapter origin or height"
    )
    az = pins["address_z"]
    dz = pins["data_z"]
    _check(
        len(az) == len(pins["inputs"]) == len(pins["address_q"]) == len(pins["address_probes"]) == 6
        and all(type(v) is int for v in az)
        and all(b - a >= 6 and not (b - a) % 2 for a, b in zip(az, az[1:])),
        "expected six ordered address tracks with even spacing of at least six",
    )
    _check(
        all(tuple(p) == (x + 1, y, z) for p, z in zip(pins["address_probes"], az, strict=True)),
        "address probes must face the decoder inputs",
    )
    _check(
        len(pins["rails"]) == 32 and all(len(p) == 3 for p in pins["rails"]),
        "expected 32 first-layer contacts",
    )
    xt = pins["rails"][0][0]
    _check(
        len(dz) == 32
        and all(type(v) is int for v in dz)
        and dz[0] == az[-1] + 4
        and all(b - a >= 2 and (b - a) % 2 == 0 for a, b in zip(dz, dz[1:])),
        "expected ordered binary contacts at even pitches",
    )
    _check(
        all(list(p) == [xt, y + 54, z] for p, z in zip(pins["rails"], dz, strict=True)),
        "irregular first-layer contacts",
    )
    _check(
        x - xt >= 136 and (x - xt) % 2 == 0,
        "expected a pitch-two binary lift west of the word lines",
    )
    # A tightly packed board can place the binary risers closer than the
    # ADC edge. Keep the westbound lanes clear of the converter, then
    # return the missing even distance on the existing upper shelf.
    escape = min(xt, x - 146)
    local_z = az[0]
    macro = composter_rom.make(words, y=y, z=0, address_z=[v - local_z for v in az], controls=False)
    route = _Routing(palette)

    def mirror(q):
        return (x - q[0], q[1], q[2] + local_z)

    def put(q, block, tag, role):
        route.tag = tag
        route.role = role
        route.put(q, block)

    for u, h, v, block, tag, role in macro["blocks"]:
        if "facing=east" in block:
            block = block.replace("facing=east", "facing=west")
        elif "facing=west" in block:
            block = block.replace("facing=west", "facing=east")
        put(mirror((u, h, v)), block, tag, role)
    columns = []
    # Color intervals instead of reserving five tracks per digit. A short
    # early escape can reuse a column as soon as the last Z run ends.
    ends = {}
    for lane in range(composter_rom.LANES):
        items = macro["outputs"][3 * lane : 3 * lane + 3]
        start = mirror(items[0])[2]
        group = []
        col = escape - 3
        for j in reversed(range(len(items))):
            low, high = sorted((start, dz[3 * lane + j]))
            while any(not (b + 2 <= low or high + 2 <= a) for a, b in ends.get(col, ())):
                col -= 2
            group.append(col)
            ends.setdefault(col, []).append((low, high))
            col -= 2
        columns.extend(reversed(group))
    for bit, q in enumerate(macro["outputs"]):
        lane, j = divmod(bit, 3)
        route.tag = f"ROM.return[{bit}]"
        route.role = "input"
        src = mirror(q)
        # Reuse a track only when the preceding digit's interval has ended.
        # Increasing X with j keeps taller exits outside the lower west runs.
        col = columns[bit]
        shelf = y + 10 + 4 * j
        a = lift(route, src, shelf, "input")
        b = col, shelf, src[2]
        route.solid(b, "input")
        straight(route, a, b, "input", "support_io")
        c = lift(route, b, y + 22, "input")
        d = col, y + 22, dz[bit]
        if c != d:
            route.solid(d, "input")
            straight(route, c, d, "input", "support_io")
        e = lift(route, d, y + 26, "input")
        f = xt - 3, y + 26, dz[bit]
        if e != f:
            route.solid(f, "input")
            straight(route, e, f, "input", "support_io")
        # Three diagonal inversions correct the odd height difference.
        u, h, v = f
        for _ in range(3):
            u += 1
            route.wall_torch((u, h, v), (1, 0))
            h += 1
            route.solid((u, h, v), "input")
        top = lift(route, (u, h, v), y + 53, "input")
        route.put((top[0], top[1] + 1, v), "redstone_torch")
    result = dict(
        format="minechip/composter-port-1",
        x=x,
        y=y,
        address_z=list(az),
        axes=[z + local_z for z in macro["axes"]],
        inputs=[mirror(q) for q in macro["inputs"]],
        address_probes=pins["address_probes"],
        address_q=pins["address_q"],
        data_probes=[mirror(q) for q in macro["probes"]],
        rails=pins["rails"],
        analog=[mirror(q) for q in macro["analog"]],
        cells=[[mirror(q) for q in row] for row in macro["cells"]],
        bare_blocks=len(macro["blocks"]),
        blocks=len(route.blocks),
    )
    _check(
        list(map(list, result["inputs"])) == list(map(list, pins["inputs"])), "address pad mismatch"
    )
    coords = list(zip(*route.blocks))
    result["size"] = [max(a) - min(a) + 1 for a in coords]
    result["volume"] = math.prod(result["size"])
    rows = [[*q, b, route.tags[q], route.classes[q]] for q, b in route.blocks.items()]
    return result, rows


def verify(info, rows, words):
    """Take the six probe positions as boundary inputs and verify every external bit."""
    words = tuple(words)
    _check(
        len(words) == 64 and all(type(w) is int and 0 <= w < 2**32 for w in words),
        "expected 64 unsigned 32-bit words",
    )
    contacts = list(map(tuple, info["address_probes"]))
    _check(
        len(set(contacts)) == len(contacts) == 6
        and len(info["data_probes"]) == len(info["rails"]) == 32
        and len(info["analog"]) == 11,
        "incomplete probe set",
    )
    controls = [[*p, "lever[face=wall,facing=east]", "test", "lever"] for p in contacts]
    probes = [*info["data_probes"], *info["rails"], *info["analog"]]
    _check(
        len(set(contacts + list(map(tuple, probes)))) == len(contacts) + len(probes),
        "overlapping probe coordinates",
    )
    net = signal_strength.compile_network([*rows, *controls], probes)
    for i, w in enumerate(words):
        values, _ = net.simulate({p: bool(i >> j & 1) for j, p in enumerate(contacts)})
        expected = [15 * (w >> b & 1) for b in range(32)]
        _check(values[:32] == values[32:64] == expected, f"incorrect binary output at address {i}")
        digits = [(w >> (3 * b)) & 7 for b in range(11)]
        _check(
            values[64:] == [8 if d == 7 else d for d in digits],
            f"wrong analog value at address {i}",
        )
    return dict(status="PASS", addresses=len(words), bits=32 * len(words), delay_rt=net.delay_rt)


def recover(blocks, info):
    """Decode all saved composter positions on the mirrored CPU board."""
    from .. import anvil, composter_adc

    _check(len(info["cells"]) == 64, "word count")
    result = []
    for i, row in enumerate(info["cells"]):
        _check(len(row) == 11, "wrong digit count")
        value = 0
        for lane, site in enumerate(row):
            pos = tuple(site)
            expected = (
                info["x"] - 2 * (i + 2),
                info["y"] + 6,
                info["axes"][lane] + (-1 if (i + lane) % 2 else 1),
            )
            _check(pos == expected, "changed digit coordinate")
            name, attrs = anvil._parse(blocks.get(pos, "air"))
            level = int(attrs.get("level", 0))
            _check(
                name == "composter" and level in composter_adc.LEVELS,
                f"missing or unstable digit at {pos}",
            )
            value |= composter_adc.LEVELS.index(level) << (3 * lane)
        _check(value < 2**32, "nonzero padding bit")
        result.append(value)
    return tuple(result)


def parked(info, rows):
    """Reconstruct the physical quiescent state with all six PC bits at zero."""
    from .. import anvil, lvs

    contacts = list(map(tuple, info["address_probes"]))
    controls = [[*p, "lever[face=wall,facing=east]", "test", "lever"] for p in contacts]
    devices = [tuple(b[:3]) for b in rows if b[3].partition("[")[0] in lvs.TORCH | lvs.DIODES]
    values, _ = signal_strength.simulate(
        [*rows, *controls], dict.fromkeys(contacts, False), devices
    )
    levels = dict(zip(devices, values, strict=True))
    result, signals = {}, {}
    for x, y, z, state, *_ in rows:
        q = x, y, z
        name, attrs = anvil._parse(state)
        props = attrs.copy()
        if q in levels:
            field = "lit" if name in lvs.TORCH else "powered"
            props[field] = "true" if levels[q] else "false"
            if name == "comparator":
                signals[q] = levels[q]
        result[q] = anvil._state(name, props)
    return result, signals


def timing(layout, blocks, info, delay):
    """Bound all new arrival times between unchanged physical cut terminals.

    The six address routes terminate at the old PC probes. Charge *every*
    data bit the full worst-case ROM delay from the latest PC arrival.
    Follow actual downstream edges to every next-state input, retaining
    the original requirement for all logic that does not cross the socket.
    """
    from .. import lvs

    e = lvs.Extractor(layout, blocks)
    stats = e.extract().stats
    t = stats["cts"]
    launch = max(e.arr[tuple(p)] for p in info["address_probes"])
    delta = {tuple(p): 0 for p in info["rails"]}
    for q in e.order:
        if q in delta:
            continue
        times = [delta[v] for v in e.inputs_by_device[q] if v in delta]
        if times:
            delta[q] = max(times) + e.delay.get(q, 0)
    after = max(delta[r["d"]] - r["master_rt"] + 2 for r in e.reg.values() if r["d"] in delta)
    bound = launch + delay + after
    _check(t["skew_rt"] == 0 and launch + delay > t["insertion_rt"], "invalid matched clock tree")
    _check(not set(e.outputs.values()) & delta.keys(), "unregistered I/O path")
    half = max(layout["oscillator"]["half_rt"], (bound + t["guard_rt"] + 1) // 2)
    _check(2 * half - 4 > launch + delay, "no stable external readout window")
    return dict(
        launch_rt=launch,
        macro_rt=delay,
        downstream_rt=after,
        feedback_rt=bound,
        guard_rt=t["guard_rt"],
        half_rt=half,
        period_gt=4 * half,
        slack_rt=2 * half - bound,
        manual_gt=2 * max(stats["delay_rt"], launch + delay + max(delta.values())) + 48,
    )


def slow_ring(blocks, layout, palette, half, *, audit=None):
    """Resize only the existing west/east feedback run, keeping all clock sinks."""
    from types import SimpleNamespace
    from .. import anvil, clocktree

    ctrl = layout["oscillator"]
    x, y, z = ctrl["feedback"]

    def segment(t):
        route = _Routing(palette)
        route.pack = SimpleNamespace(lamp_panel=layout.get("lamp_panel", "8x16"))
        route.clock = layout["clock"]
        route.inputs = {}
        route.pads = []
        clocktree.ring(route, x, y, z - 2, 0, t, north=True)
        _check(route.oscillator["half_rt"] == t, "unattainable feedback length")
        return {
            p: anvil._state(*anvil._parse(b))
            for p, b in route.blocks.items()
            if route.tags[p] == "OSC" and p[2] >= z and (p[0] > x + 3 or p[2] > z)
        }

    old, new = segment(ctrl["half_rt"]), segment(half)
    for p, state in old.items():
        _check(blocks.pop(p, None) == state, f"nonstandard feedback course at {p}")
    _check(not blocks.keys() & new.keys(), "insufficient feedback routing space")
    blocks.update(new)
    ctrl.update(half_rt=half, period_gt=4 * half)
    if audit is not None:
        audit.update(
            original=len(old),
            final=len(new),
            removed=len(old.keys() - new.keys()),
            added=len(new.keys() - old.keys()),
            changed=sum(old[p] != new[p] for p in old.keys() & new.keys()),
        )
    return len(new) - len(old)
