"""Offline experiment: suppress toggling on inactive binary write bitlines.

The master remains a bank of independent locked one-bit Q cells. Discover
columns, data injection points and common positive write factors in the
extracted netlist. Never select a signal by its text, installed data, or
a controller's name. No production generator imports this trial module.
"""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, replace

from rededa.pnr import near_bank_lvs
from rededa.verify import lvs


def require(condition, reason):
    if not condition:
        raise ValueError("write-bitline experiment: " + reason)


@dataclass(frozen=True)
class Column:
    data: tuple[int, int, int]
    enable: tuple[int, int, int]
    junction: tuple[int, int, int]
    storage: tuple[tuple[int, int, int], ...]


class Truth:
    """Exact local cofactoring over extracted binary gates, without clock assumptions."""

    def __init__(self, physical):
        self.nodes = physical.graph["nodes"]
        self.support = {}
        self.cache = {}
        for p in physical.order:
            op, parents = self.nodes[p]
            self.support[p] = (
                frozenset((p,))
                if op in ("IN", "STATE")
                else frozenset().union(*(self.support[q] for q in parents))
            )

    def table(self, root):
        pins = tuple(sorted(self.support[root]))
        require(
            1 <= len(pins) <= 8 and all(self.nodes[n][0] == "IN" for n in pins),
            "control cone is not a small external decode",
        )
        count = 1 << len(pins)
        mask = (1 << count) - 1
        if pins not in self.cache:
            self.cache[pins] = {
                n: sum(1 << a for a in range(count) if (a >> j) & 1) for j, n in enumerate(pins)
            }
        values = self.cache[pins]

        def visit(n):
            if n not in values:
                op, parents = self.nodes[n]
                require(op in ("FALSE", "TRUE", "BUF", "NOT", "OR"), "unexpected cofactor gate")
                v = mask if op == "TRUE" else 0
                for q in parents:
                    v |= visit(q)
                values[n] = mask ^ v if op == "NOT" else v
            return values[n]

        return pins, visit(root)


def discover(extractor, physical):
    """Identify the data-side inverter shared by every physical row of each column."""
    e = extractor
    truth = Truth(physical)
    inputs = {physical.ids[p]: p for p in e.inputs if p in physical.ids}
    held = defaultdict(list)
    heads = {}
    positives = {}
    for key, row in e.reg.items():
        require(
            row["q"] in e.locks and row["q"] == row["slave"] and "master" not in row,
            "expected a side-locked bank",
        )
        point = row["d"]
        path = []
        torches = []
        while point not in e.inputs:
            require(
                point not in path
                and point not in e.locks
                and e.kind(point) in lvs.TORCH | {"repeater"},
                "mixed or cyclic pre-existing D",
            )
            path.append(point)
            if e.kind(point) in lvs.TORCH:
                torches.append(point)
            parents = e.inputs_by_device[point]
            require(len(parents) == 1, "D already has an additional driver")
            (point,) = parents
        require(
            len(torches) == 2 and e.kind(torches[-1]) == "redstone_torch",
            "not a shared complement-and-restore bitline",
        )
        head = lvs.shift(torches[-1], lvs.UP)
        require(
            e.driven[head] == [torches[-1]] and heads.setdefault(point, head) == head,
            "column has multiple inverted inlets",
        )
        ids, word = truth.table(physical.graph["write_enable"][key])
        require(word.bit_count() == 1, "each cell must have one fully decoded write condition")
        active = word.bit_length() - 1
        factors = {inputs[node] for i, node in enumerate(ids) if active >> i & 1}
        if point not in positives:
            positives[point] = factors
        else:
            positives[point] &= factors
        held[point].append(row["q"])
    columns = []
    for p, taps in sorted(held.items()):
        require(
            len(positives[p]) == 1 and len(taps) >= 2,
            "missing or ambiguous common positive write factor",
        )
        (enable,) = positives[p]
        require(enable not in held, "the write mask aliases an input data bit")
        columns.append(Column(p, enable, heads[p], tuple(sorted(taps))))
    require(columns and len({len(c.storage) for c in columns}) == 1, "ragged storage columns")
    return tuple(columns)


def _entry(master, e, q):
    return tuple(master.inputs[e.inputs[q]])


def _delay_line(master, e, c, *, fold=False):
    """Return a minimum-cardinality retiming on the actual private D approach."""
    x, y, z = _entry(master, e, c.data)
    sx, sy, sz = _entry(master, e, c.enable)
    a, level, head = c.junction
    distance = abs(head - z)
    require(
        x == a and z == sz and level - y == 2 and not distance % 2,
        "D approach is not an aligned horizontal wire",
    )
    # The last control diode and the first data inverter each cost one RT.
    target = (level - sy) // 2 + (distance - 2) // 2 + abs(x - sx) // 2
    direction = 1 if head > z else -1
    line = [(x, y, z + direction * i) for i in range(1, distance)]
    base = [p for p in line if e.kind(p) == "repeater"]
    spares = [
        p for p in line if lvs.conductor(e.kind(p)) and e.kind(lvs.shift(p, lvs.DOWN)) == "air"
    ]
    bend = 0
    extra = []
    if fold and target > 4 * (len(base) + len(spares)):
        # Move only the passive D inlet four levels down. Two opposed
        # runs and two vertical inverters restore the true polarity at
        # the original electrode before any write or read contact.
        target -= 2
        missing = (target + 3) // 4 - len(base) - len(spares)
        bend = max(2, (missing + 1) // 2 + 1)
        require(bend <= distance, "matched input cannot fit the two-deck approach")
        extra = [((x, y - 4, z + i * direction), direction) for i in range(1, bend)]
        extra.extend(((x, y - 2, z + i * direction), -direction) for i in range(bend - 1, 0, -1))
    need = max(0, (target + 3) // 4 - len(base) - len(extra))
    require(
        need <= len(spares) and target >= len(base) + need,
        f"private D approach needs {target} RT but holds only {4 * (len(base) + len(spares))}",
    )
    inject = set(spares[:need])
    total = len(base) + need + len(extra)
    nodes = extra + [(p, direction) for p in line if p in base or p in inject]
    durations = [target // total + int(i < target % total) for i in range(total)]
    require(1 <= min(durations) <= max(durations) <= 4, "invalid physical retiming")
    return [
        (p, d, delay, p not in base) for (p, d), delay in zip(nodes, durations, strict=True)
    ], bend


def rebind(columns, left, right):
    """Bind the same external data/control identities after moving input electrodes."""
    positions = {name: p for p, name in right.inputs.items()}
    return tuple(
        replace(c, data=positions[left.inputs[c.data]], enable=positions[left.inputs[c.enable]])
        for c in columns
    )


def build(master, *, balance=False):
    """Make a physically separate variant. Reject unavailable or ambiguous corridors."""
    e, original = near_bank_lvs._probe(master)
    columns = discover(e, original)
    by_group = defaultdict(list)
    for col in columns:
        by_group[col.enable].append(col)
    trial = deepcopy(master)
    trial.tag, trial.role = "GUARD", "gate"
    for control, group in sorted(by_group.items()):
        seat = _entry(master, e, control)
        x, y, z = seat
        positions = {c.junction[1:] for c in group}
        require(len(positions) == 1, "the bitlines do not share a physical row")
        ((level, head),) = positions
        require(
            all(_entry(master, e, c.data)[2] == z for c in group) and head != z,
            "different input faces require a separate control corridor",
        )
        require(level > y and (level - y) % 4 == 2, "inverted write strobe cannot rise directly")
        direction = 1 if head > z else -1
        stripe = head - 2 * direction
        require((stripe - z) * direction >= 2, "insufficient clearance for the group root")
        # One inverter per two blocks, with odd parity at the top. The
        # original write path, storage, readout and clock are unchanged.
        roof = seat
        for _ in range((level - y) // 2):
            roof = trial._rise(roof)
        hub = (x, level, stripe)
        trial._line(roof, hub)
        xs = [c.junction[0] for c in group]
        for edge in sorted({min(xs + [x]), max(xs + [x])} - {x}):
            require(not (edge - x) % 2, "gate bus is off pitch")
            trial._line(hub, (edge, level, stripe), "x")
        for col in group:
            a, b, k = col.junction
            trial.diode((a, b, k - direction), (0, direction), "support_z")
    trial.refresh()
    require(master.blocks.items() <= trial.blocks.items(), "an existing cell was changed")
    if balance:
        for c in columns:
            line, bend = _delay_line(master, e, c, fold=balance == "fold")
            if bend:
                x, y, z = _entry(master, e, c.data)
                end = z + line[0][1] * bend
                trial.inputs[e.inputs[c.data]] = x, y - 4, z
                trial.solid((x, y - 4, z), "input")
                trial.solid((x, y - 4, end), "z")
                trial._rise((x, y - 4, end))
                trial.solid((x, y - 2, z), "z")
                trial.put((x, y - 1, z), "redstone_torch")
            for p, sign, delay, added in line:
                if added:
                    if p in master.blocks:
                        require(lvs.conductor(e.kind(p)), "new timing site already occupied")
                        del trial.blocks[p], trial.tags[p], trial.classes[p]
                    trial.diode(p, (0, sign), "support_z", delay=delay)
                else:
                    require(p not in e.locks and e.dirs[p] == (0, 0, -sign), "non-unary D approach")
                    trial.blocks[p] = trial.blocks[p].replace(
                        "delay=" + str(e.delay[p]), "delay=" + str(delay)
                    )
        trial.refresh()
    checked = validate(trial, columns, source=e)
    if balance:
        x, _ = checked
        for c in columns:
            a, b = x.driven[c.junction]
            require(x.arr[a] == x.arr[b], "unequal physical D and enable arrival")
    return trial, columns, checked


def validate(master, columns, *, source=None):
    """Prove each guarded D is the conjunction, and no address/byte reaches another bit."""
    e, physical = near_bank_lvs._probe(master)
    if source is not None:
        columns = rebind(columns, source, e)
    truth = Truth(physical)
    cells = {r["q"]: r for r in e.reg.values()}
    owners = {p for col in columns for p in col.storage}
    require(
        owners == cells.keys() and sum(len(c.storage) for c in columns) == len(owners),
        "duplicated or missing physical state",
    )
    for c in columns:
        require(len(e.driven[c.junction]) == 2, "missing or cross-fed write guard")
        wanted = sorted((physical.ids[c.data], physical.ids[c.enable]))
        for q in c.storage:
            r = cells[q]
            support, mask = truth.table(physical.ids[r["d"]])
            require(
                list(support) == wanted and mask == 8,
                "wrong byte, inactive voltage or data polarity",
            )
    return e, physical


def _ranges(e, targets):
    paths = {q: (0, 0) for q in targets}
    for p in reversed(e.order):
        if p in paths:
            lo, hi = paths[p]
            lo += e.delay.get(p, 0)
            hi += e.delay.get(p, 0)
            for parent in e.inputs_by_device[p]:
                a, b = paths.get(parent, (lo, hi))
                paths[parent] = min(a, lo), max(b, hi)
    return paths


def metrics(master, pair=None):
    """A control can physically reach D and lock. Charge both timing budgets."""
    e, physical = pair or near_bank_lvs._probe(master)
    data = _ranges(e, [r["d"] for r in e.reg.values()])
    control = _ranges(e, [r["lock"] for r in e.reg.values()])
    read = _ranges(e, e.outputs.values())
    starts = []
    for point in sorted(e.inputs):
        if e.inputs[point] == e.clock:
            continue
        windows = []
        for label, table, guard in (
            ("data", data, 13),
            ("control", control, 12),
            ("read", read, 0),
        ):
            if point not in table:
                continue
            lo, hi = table[point]
            windows.append(
                dict(
                    role=label,
                    min_rt=lo,
                    max_rt=hi,
                    setup_rt=hi + guard if guard else 0,
                    hold_rt=max(0, 7 - lo) if guard else 0,
                )
            )
        require(windows, "unconnected bank input")
        starts.append(dict(port=point, paths=windows))
    contacts = [p for s in starts for p in s["paths"]]
    shape = tuple(hi - lo + 1 for lo, hi in zip(master.low, master.high, strict=True))
    return dict(
        blocks=len(master.blocks),
        size=shape,
        volume=shape[0] * shape[1] * shape[2],
        projected_area=shape[0] * shape[2],
        q_bits=len(e.reg),
        devices=len(e.order),
        write_rt=physical.stats["cts"]["insertion_rt"],
        setup_rt=max(row["setup_rt"] for row in contacts),
        hold_rt=max(row["hold_rt"] for row in contacts),
        read_rt=max(hi for _, hi in (read[r["q"]] for r in e.reg.values())),
        address_read_rt=max(row["max_rt"] for row in contacts if row["role"] == "read"),
        data_rt=max(row["max_rt"] for row in contacts if row["role"] == "data"),
        control_rt=max(row["max_rt"] for row in contacts if row["role"] == "control"),
        dual_role_pins=sum(len(s["paths"]) > 1 for s in starts),
        inputs=starts,
    )


def estimate(master, e, columns, *, balance=False):
    """Predict the extra route footprint and every enable-to-D path before emission.

    This upper-bound screen excludes the cost of reaching the master in
    the rest of a chip. Voxel count includes glass, private buffers and all
    tap conductors. Delay is measured to the physical D driver's output.
    """
    by_group = defaultdict(list)
    for c in columns:
        by_group[c.enable].append(c)
    storage = {r["q"]: r["d"] for r in e.reg.values()}
    records = []
    for gate, group in sorted(by_group.items()):
        x, y, z = _entry(master, e, gate)
        _, level, head = group[0].junction
        direction = 1 if head > z else -1
        stripe = head - 2 * direction
        xs = [x, *(c.junction[0] for c in group)]
        lifts = (level - y) // 2
        feed = abs(stripe - z) // 2
        sides = (max(xs) - min(xs)) // 2
        extra_devices = extra_blocks = 0
        if balance:
            for c in group:
                line, bend = _delay_line(master, e, c, fold=balance == "fold")
                extra_devices += sum(added for *_, added in line) + 2 * int(bool(bend))
                extra_blocks += sum(
                    (1 if p in master.blocks else 2) for p, _, _, added in line if added
                )
                extra_blocks += 6 * int(bool(bend))
        costs = []
        for c in group:
            first = lifts + feed + abs(c.junction[0] - x) // 2 + 1
            for q in c.storage:
                d = storage[q]
                require(
                    d[0] == c.junction[0]
                    and e.kind(d) == "redstone_torch"
                    and not (d[2] - head) % 2,
                    "invalid physical bitline spacing",
                )
                costs.append(first + abs(d[2] - head) // 2 + 1)
        records.append(
            dict(
                control=gate,
                columns=len(group),
                cells=len(costs),
                min_rt=min(costs),
                max_rt=max(costs),
                added_devices=lifts + feed + sides + len(group) + extra_devices,
                added_blocks=2 * lifts + 3 * (feed + sides) + 2 * len(group) + extra_blocks,
            )
        )
    return dict(
        groups=records,
        added_blocks=sum(r["added_blocks"] for r in records),
        added_devices=sum(r["added_devices"] for r in records),
        max_guard_rt=max(r["max_rt"] for r in records),
    )


def check_estimate(baseline, candidate, model):
    """Check each analytical estimate against the independently re-extracted DAG."""
    require(
        candidate["blocks"] - baseline["blocks"] == model["added_blocks"]
        and candidate["devices"] - baseline["devices"] == model["added_devices"],
        "wrong area or active device prediction",
    )
    require(
        all(
            candidate[k] == baseline[k]
            for k in ("size", "read_rt", "address_read_rt", "write_rt", "control_rt", "q_bits")
        ),
        "guard changed read, clock, storage or bounding box",
    )
    actual = {r["port"]: r["paths"] for r in candidate["inputs"]}
    for group in model["groups"]:
        data = [path for path in actual[group["control"]] if path["role"] == "data"]
        require(
            len(data) == 1 and all(data[0][k] == group[k] for k in ("min_rt", "max_rt")),
            "predicted control-to-data delay disagrees with extraction",
        )
