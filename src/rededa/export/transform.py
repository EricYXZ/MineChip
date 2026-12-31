"""Rigid export transforms. Coordinates are always relative to the new low corner."""

from __future__ import annotations

from functools import lru_cache

from .. import anvil
from .construction import COLORS

DIRECTIONS = ("north", "east", "south", "west")
SOLIDS = {f"{color}_{kind}" for kind in ("concrete", "terracotta", "wool") for color in COLORS}
SOLIDS.remove("black_terracotta")  # The LVS zero tie is an electrical primitive.
GLASS = {color + "_stained_glass" for color in COLORS} | {"glass"}
ANGLES = (0, 90, 180, 270)


def replacements(values):
    if isinstance(values, dict):
        values = list(values.items())
    result = {}
    for item in values:
        if isinstance(item, str):
            item = item.split("=")
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ValueError("use --replace OLD=NEW with two non-electrical color blocks")
        old, new = item
        if (
            not isinstance(old, str)
            or not isinstance(new, str)
            or not any({old, new} <= family for family in (SOLIDS, GLASS))
            or old in result
        ):
            raise ValueError(f"unsafe or duplicate color substitution {old!r} -> {new!r}")
        result[old] = new
    return dict(sorted(result.items()))


def rotate(point, size, turns):
    x, y, z = point
    w, _, d = size
    for _ in range(turns % 4):
        x, z, w, d = d - 1 - z, x, d, w
    return x, y, z


@lru_cache(maxsize=8192)
def rotate_state(state, turns):
    name, props = anvil._parse(state)
    if not turns or not props:
        return state
    directions = {d: DIRECTIONS[(i + turns) % 4] for i, d in enumerate(DIRECTIONS)}
    rotated = {}
    for key, value in props.items():
        if key in ("facing", "horizontal_facing"):
            value = directions.get(value, value)
        elif key == "axis" and turns % 2:
            value = {"x": "z", "z": "x"}.get(value, value)
        elif key == "rotation":
            value = str((int(value) + 4 * turns) % 16)
        elif key == "shape" and name.endswith("rail"):
            if value.startswith("ascending_"):
                value = "ascending_" + directions[value[10:]]
            elif value in ("north_south", "east_west"):
                if turns % 2:
                    value = "north_south" if value == "east_west" else "east_west"
            else:
                # Curved rails use N/S before E/W.
                sides = {directions[s] for s in value.split("_")}
                value = "_".join(d for d in ("north", "south", "east", "west") if d in sides)
        elif key == "orientation":
            value = "_".join(directions.get(s, s) for s in value.split("_"))
        rotated[directions.get(key, key)] = value
    return anvil._state(name, rotated)


def transform(layout, blocks, entities, low, high, angle, colors):
    if type(angle) is not int or angle not in ANGLES:
        raise ValueError("rotation must be 0, 90, 180 or 270 degrees")
    if not angle and not colors:
        return blocks, entities, high
    turns = angle // 90
    size = tuple(b - a + 1 for a, b in zip(low, high, strict=True))

    def move(p):
        local = (p[0] - low[0], p[1] - low[1], p[2] - low[2])
        x, y, z = rotate(local, size, turns)
        return x + low[0], y + low[1], z + low[2]

    extractable = layout.get("format") in ("weave/2", "weave/3", "minechip/hex-layout-1", "minechip/event-layout-1")
    if colors and not extractable:
        raise ValueError("color replacement requires a Weave layout with extractable LVS")
    states = set(blocks.values())
    missing = colors.keys() - {s.partition("[")[0] for s in states}
    if missing:
        raise ValueError("unused color substitution: " + ", ".join(sorted(missing)))
    table = {s: rotate_state(colors.get(s, s), turns) for s in states}
    converted = {move(p): table[s] for p, s in blocks.items()}
    new_size = size[::-1] if turns % 2 else size
    new_high = tuple(a + n - 1 for a, n in zip(low, new_size, strict=True))

    # The register and RAM decoders describe cells in a fixed local frame.
    # Read the transformed voxels back in that frame and compare the actual
    # DAG (including every Q, D and driver), not just the material count.
    if extractable:
        def recover(cells):
            if layout.get("format") == "minechip/event-layout-1":
                from ..verify.events import Extracted
                network = Extracted(layout, cells)
                return network.graph, network.delay
            if layout.get("format") == "minechip/hex-layout-1":
                from ..verify.hex import Extracted
                network = Extracted(layout, cells)
                return network.graph, network.delay
            from .. import lvs
            result = lvs.extract(layout, cells)
            return result.graph, result.stats["delay_rt"]

        before, delay = recover(blocks)
        if turns:

            def unframe(p):
                x, y, z = p[0] - low[0], p[1] - low[1], p[2] - low[2]
                if turns == 1:
                    x, z = z, size[2] - 1 - x
                elif turns == 2:
                    x, z = size[0] - 1 - x, size[2] - 1 - z
                else:
                    x, z = size[0] - 1 - z, x
                return x + low[0], y + low[1], z + low[2]

            frame = {unframe(p): rotate_state(s, -turns) for p, s in converted.items()}
        else:
            frame = converted
        after, measured = recover(frame)
        if before != after or delay != measured:
            raise ValueError("transformed layout changes extracted logic or timing")
        layout["_transform_lvs"] = dict(
            status="PASS", delay_rt=measured, nodes=len(after["nodes"])
        )
    else:
        layout["_transform_lvs"] = dict(status="UNAVAILABLE", reason="non-Weave layout")
    layout["_source_size"] = size
    layout["_turns"] = turns
    return converted, {move(p): v for p, v in entities.items()}, new_high


def rotate_ports(ports, layout):
    turns = layout.get("_turns", 0)
    if not turns:
        return

    def pin(p):
        return list(rotate(p, layout["_source_size"], turns))

    for direction in ("inputs", "outputs"):
        ports[direction] = {name: pin(p) for name, p in ports[direction].items()}
    if "run" in ports:
        ports["run"] = pin(ports["run"])
    for key in ("program_rom", "composter_rom"):
        rom = ports.get(key)
        if not rom:
            continue
        for bus in ("address_probes", "data_probes"):
            rom[bus] = [pin(p) for p in rom[bus]]
        if key == "composter_rom":
            rom["cells"] = [[pin(p) for p in row] for row in rom["cells"]]
        else:
            for contact in rom.get("contacts", ()):
                contact["position"] = pin(contact["position"])
            x, y, step = rom.pop("word_0_x"), rom.pop("mask_y"), rom.pop("word_step_x")
            rom["word_0_bits"] = [pin((x, y, z)) for z in rom.pop("bit_z")]
            rom["word_step"] = [
                b - a for a, b in zip(pin((x, y, 0)), pin((x + step, y, 0)), strict=True)
            ]
