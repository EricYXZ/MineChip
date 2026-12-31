"""An independent clock-spine witness from unlabelled blocks and physical watch changes."""

from __future__ import annotations

from collections import defaultdict

from rededa.export import anvil
from tools.weave3_micro.meter import require

_DIRECTIONS = {"west": (-1, 0), "east": (1, 0), "north": (0, -1), "south": (0, 1)}


def _field(raw, key):
    kind, attrs = anvil._parse(raw)
    value = attrs.get(key, anvil._defaults(kind).get(key))
    require(value in ("true", "false"), f"unobserved {kind}.{key}")
    return value == "true"


def _path(blocks, pins, x, z, ys):
    def kind(q):
        return blocks.get(q, "air").partition("[")[0]

    high = max(ys)
    require(len(ys) == high - min(ys) + 1, "discontinuous wall shaft")
    doors = [
        (x + dx, high, z + dz)
        for dx, dz in _DIRECTIONS.values()
        if kind((x + dx, high, z + dz)) == "iron_trapdoor"
    ]
    require(len(doors) == 1, "missing or ambiguous wall actuator")
    door = doors[0]
    dx, dz = door[0] - x, door[2] - z
    control = (x + 4 * dx, high - 1, z + 4 * dz)
    diode = (x + 2 * dx, high - 1, z + 2 * dz)
    require(
        control in pins and kind(control) == "lever" and kind(diode) == "repeater",
        "wall control is not a direct capture strobe",
    )
    posts = [(x, y, z) for y in sorted(ys)]
    taps = []
    for p in posts:
        for face, (u, v) in _DIRECTIONS.items():
            q = (x - u, p[1], z - v)
            if kind(q) != "observer":
                continue
            bulb = (x - 2 * u, p[1], z - 2 * v)
            reader = (x - 3 * u, p[1], z - 3 * v)
            require(
                anvil._parse(blocks[q])[1].get("facing") == face
                and kind(bulb) == "waxed_copper_bulb"
                and kind(reader) == "comparator",
                "unpaired observer or bulb",
            )
            taps.append((p, q, bulb, reader))
    require(taps, "untapped capture wall")
    return dict(
        pin=pins.index(control),
        lever=control,
        repeater=diode,
        trapdoor=door,
        posts=posts,
        taps=taps,
        edges=[],
    )


class WallAudit:
    """Bind every transition to its actuator, wall column, observers and receivers."""

    def __init__(self, board):
        shafts = defaultdict(list)
        for (x, y, z), raw in board.blocks.items():
            if raw.partition("[")[0] == "deepslate_brick_wall":
                shafts[x, z].append(y)
        self.paths = [
            _path(board.blocks, board.inputs, x, z, ys) for (x, z), ys in sorted(shafts.items())
        ]
        self.fields = {}
        for row in self.paths:
            for name in ("lever", "repeater", "trapdoor"):
                self.fields[row[name]] = ("powered",)
            self.fields[row["trapdoor"]] = ("powered", "open")
            for p in row["posts"]:
                self.fields[p] = ("up",)
            for _, observer, bulb, reader in row["taps"]:
                self.fields[observer] = ("powered",)
                self.fields[bulb] = ("powered", "lit")
                self.fields[reader] = ("powered",)
        self.previous = "0" * len(board.inputs)
        self.transitions = defaultdict(list)
        self.max_skew = 0

    def note(self, point, tick, before, after):
        for key in self.fields.get(point, ()):
            old, new = _field(before, key), _field(after, key)
            if old != new:
                self.transitions[point, key].append((tick, new))

    def sample(self, index, start, drive):
        for entry in self.paths:
            pin = entry["pin"]
            bit = drive[pin] == "1"
            change = drive[pin] != self.previous[pin]

            def check(p, attr, pulse=False):
                edges = self.transitions.get((p, attr), [])
                expected = ([True, False] if pulse else [bit]) if change else []
                require(
                    [v for _, v in edges] == expected,
                    f"phase {index} wall {p} {attr} changed {edges}, expected {expected}",
                )
                return [t - start for t, _ in edges]

            lever = check(entry["lever"], "powered")
            repeater = check(entry["repeater"], "powered")
            door = check(entry["trapdoor"], "open")
            require(door == check(entry["trapdoor"], "powered"), "trapdoor power/position mismatch")
            posts = [check(p, "up") for p in entry["posts"]]
            if change:
                require(
                    lever == [0]
                    and repeater == door
                    and all(t == door for t in posts)
                    and door[0] > 0,
                    "non-monotone actuator or skewed wall descent",
                )
            taps = []
            for p, observer, bulb, reader in entry["taps"]:
                pulse = check(observer, "powered", True)
                power = check(bulb, "powered", True)
                toggle = check(bulb, "lit")
                out = check(reader, "powered")
                if change:
                    require(
                        pulse[0] > door[0]
                        and pulse[1] - pulse[0] == 2
                        and power == pulse
                        and toggle == pulse[:1]
                        and out[0] >= toggle[0],
                        f"phase {index} tap {p}: bad observer, bulb or receiver delay",
                    )
                    taps.append([*pulse, *power, *toggle, *out])
            if change:
                arrivals = [row[-1] for row in taps]
                skew = max(arrivals) - min(arrivals)
                self.max_skew = max(skew, self.max_skew)
                require(not skew, f"phase {index} capture readback skew {skew} GT")
                entry["edges"].append(
                    dict(
                        phase=index,
                        drive_gt=start,
                        high=bit,
                        lever_gt=lever[0],
                        driver_gt=repeater[0],
                        door_gt=door[0],
                        posts_gt=[ev[0] for ev in posts],
                        taps_gt=taps,
                    )
                )
        self.previous = drive
        self.transitions.clear()

    def result(self, *, parked=True):
        for entry in self.paths:
            require(
                not parked or (len(entry["edges"]) >= 2 and not entry["edges"][-1]["high"]),
                "wall must be exercised and then parked low",
            )
        return dict(
            columns=self.paths,
            max_tap_skew_gt=self.max_skew,
            tap_fields=["observer_on", "observer_off", "bulb_on", "bulb_off", "toggle", "reader"],
            observer_pulses=sum(len(e["taps"]) * len(e["edges"]) for e in self.paths),
            bulb_toggles=sum(len(e["taps"]) * len(e["edges"]) for e in self.paths),
        )
