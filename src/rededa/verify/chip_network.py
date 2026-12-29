"""Boundary LVS and GT vectors for a physically assembled network of hard macros."""

from __future__ import annotations

from .. import anvil, delivery, emission, lvs
from ..export import xyz
from ..pnr.chip_network import portmap, expand
from ..pnr.logic_link import require
from . import device_lab as lab, preview
from .levels import settled, passive_levels
from .logic_link import walk
from .ticks import Network


def boundary(extractor, path):
    """Recover the ordered active wire, delay and polarity from the sink socket."""
    e = extractor
    reader = tuple(path["reader"])
    driver = tuple(path["driver"])
    launch = tuple(path["launch"])
    require(
        e.kind(launch) == lvs.LAMP and e.kind(reader) == e.kind(driver) == "repeater",
        "missing boundary diode",
    )
    require(
        e.driven[tuple(path["socket"])] == [reader] and e.power(launch) == e.pin(driver),
        "pin window has another driver",
    )
    q = reader
    steps = []
    polarity = 1
    seen = set()
    while q != driver:
        require(
            q not in seen
            and q not in e.locks
            and e.kind(q) in lvs.TORCH | {"repeater"}
            and len(e.inputs_by_device[q]) == 1,
            f"short or non-unary route at {q}",
        )
        seen.add(q)
        steps.append(q)
        if e.kind(q) in lvs.TORCH:
            polarity *= -1
        q = e.inputs_by_device[q][0]
    delay = sum(e.delay[t] for t in steps)
    require(
        polarity == 1 and delay == e.arr[reader] - e.arr[driver], "wrong route delay or polarity"
    )
    return dict(
        source=path["source"],
        target=path["target"],
        delay_rt=delay,
        driver=driver,
        reader=reader,
        devices=list(reversed(steps)),
        inverting=False,
    )


def program(layout):
    inputs = list(layout["inputs"])
    clock = layout.get("clock")
    if not clock and len(inputs) <= 6:
        yield from walk(len(inputs))
        return
    current = dict.fromkeys(inputs, 0)

    def value():
        return "".join(str(current[k]) for k in inputs)

    def pulse():
        if clock:
            current[clock] = 1
            yield value()
            current[clock] = 0
            yield value()

    yield value()
    yield from pulse()
    data = [key for key in current if key != clock]
    for bit in (1, 0):
        for key in data:
            current[key] = bit
            yield value()
            yield from pulse()
    if clock:
        for _ in range(6):
            yield from pulse()


def make_cases(layout, spec, masters, e, phy, probes):
    links, order = expand(masters, spec["connections"])
    external = portmap(masters, links)
    feeding = {dst: src for src, dst in links}
    regname = lambda inst, key: f"u_{inst}.{key}"
    q = {k: layout.get("idle_state", {}).get(k, 0) for k in layout["registers"]}
    previous = 0
    rows = []

    def evaluate(inputs):
        nets = {}
        outputs = {}
        future = {}
        for inst in order:
            m = masters[inst]
            drive = {}
            for pin in m.physical.graph["inputs"]:
                key = inst, pin
                drive[pin] = nets[feeding[key]] if key in feeding else inputs[external[key]]
            stored = {k: q[regname(inst, k)] for k in m.physical.graph["state"]}
            actual = m.physical.values(drive, stored)
            for name, v in actual["outputs"].items():
                nets[inst, name] = v
                if (inst, name) in external:
                    outputs[external[inst, name]] = v
            future.update({regname(inst, k): v for k, v in actual["next"].items()})
        require(
            phy.values(inputs, q) == {"outputs": outputs, "next": future},
            "top-level extraction differs from child contracts",
        )
        return nets, outputs, future

    for drive in program(layout):
        inputs = dict(zip(layout["inputs"], map(int, drive), strict=True))
        current = inputs.get(layout.get("clock"), 0)
        nets, outputs, future = evaluate(inputs)
        if current and not previous:
            q = future
            nets, outputs, _ = evaluate(inputs)
        previous = current
        levels = settled(e, inputs, q)
        for path in layout["chip_network"]:
            v = nets[tuple(path["source"])]
            require(
                levels[tuple(path["driver"])] == levels[tuple(path["reader"])] == v,
                "boundary level mismatch",
            )
        item = dict(
            drive=drive,
            observed="".join(str(outputs[name]) for name in layout["outputs"]),
            probes="".join("f" if levels[p] else "0" for p in probes),
        )
        if q:
            item["state"] = "".join(str(q[k]) for k in layout["registers"])
        rows.append(item)
    return rows


def predict(layout, e, period, probes, states, rows):
    values = settled(e, {}, layout.get("idle_state", {}))
    passive_levels(e, values)
    devices = preview.devices_for(e, values)
    changes = []
    for index, row in enumerate(rows):
        for j, p in enumerate(layout["inputs"].values()):
            if row["drive"][j] != rows[index - 1]["drive"][j]:
                changes.append((index * period + 1, tuple(p), 15 * int(row["drive"][j])))
    outputs = list(map(tuple, layout["outputs"].values()))
    points = outputs + states + probes
    net = Network(
        devices, probes=dict(enumerate(points)), event_limit=10_000_000, trace_limit=100000
    )
    result = net.run(changes, period * len(rows))
    require(not (set(result["warning_counts"]) - {"GLITCH"}), "incomplete or unstable GT network")
    i = 0
    frames = result["samples"]
    for index, row in enumerate(rows):
        while i + 1 < len(frames) and frames[i + 1]["gt"] <= (index + 1) * period:
            i += 1
        expected = [15 * int(x) for x in row["observed"] + row.get("state", "")] + [
            int(x, 16) for x in row["probes"]
        ]
        actual = [frames[i]["signals"][j] for j in range(len(points))]
        require(
            expected == actual,
            f"transient disagreement at sample {index} {row['drive']}: {expected[:16]} != {actual[:16]}",
        )
    return {
        k: result[k]
        for k in (
            "predicted_changes",
            "peak_changes_per_gt",
            "changes_by_kind",
            "warning_counts",
            "pending",
        )
    }


def commands(layout):
    """Respect the sign-off order for master latches and delayed feedback receivers."""
    delayed = set()
    presets = set()
    folded = any(v["kind"] == "column" or v.get("folded") for v in layout["events"])
    for key, r in layout["registers"].items():
        if "slave" not in r:
            continue
        x, y, z = r["d"]
        delayed.add((x, y - 1, z) if folded else (x - 1, y, z))
        if layout.get("initial_state", {}).get(key):
            presets.add(tuple(r["slave"]))

    def order(row):
        x, y, z, raw = row[:4]
        return emission.layer(raw), -y if raw.startswith("observer") else y, x, y, z

    batches = [[], [], []]
    for x, y, z, b, *_ in sorted(layout["blocks"], key=order):
        pos = x, y, z
        batch = 1 if pos in presets else 2 if pos in delayed or emission.layer(b) == 6 else 0
        batches[batch].append(f"setblock {xyz(pos)} minecraft:{b}")
    result = batches[0]
    for group in batches[1:]:
        if group:
            result.extend(["# @settle", *group])
    return result


def model(layout, spec, masters):
    e = lvs.Extractor(layout)
    phy = e.extract()
    paths = [boundary(e, item) for item in layout["chip_network"]]
    probes = list(dict.fromkeys(q for p in paths for q in (p["driver"], p["reader"])))
    states = []
    for name in layout["registers"]:
        reg = e.reg[name]
        states.append(
            reg["q"]
            if reg.get("storage") == "copper_bulb"
            else e.rec[reg.get("receiver", reg["q"])][0]
        )
    period = max(
        64, phy.stats["settle_gt"] + max(24, next(iter(masters.values())).pdk["clock_guard_gt"])
    )
    vectors = make_cases(layout, spec, masters, e, phy, probes)
    forecast = dict(
        status="PASS",
        scope="offline-gt",
        links=paths,
        link_delay_rt=max(p["delay_rt"] for p in paths),
        directed_transitions=max(0, len(vectors) - 1),
        exhaustive_transitions=not states and len(layout["inputs"]) <= 6,
    )
    forecast.update(predict(layout, e, period, probes, states, vectors))
    blocks = {p: anvil._state(*anvil._parse(raw)) for p, raw in e.b.items()}
    signals = delivery._park(layout, blocks)
    board = lab.Board(
        layout["top"],
        layout["inputs"],
        layout["outputs"],
        blocks,
        vectors,
        period,
        commands(layout),
        probes=probes,
        states=states,
        initial=vectors[0].get("state", ""),
    )
    return board, phy, signals, forecast
