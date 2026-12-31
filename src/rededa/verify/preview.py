"""Convert a checked Weave layout to the GT preflight model, without RTL vectors."""

from __future__ import annotations

from .. import lvs
from .levels import passive_levels, rail_sources, settled, wall_taps
from .ticks import Device, Network


def extract(layout, initial=None):
    if layout.get("format") not in ("weave/2", "weave/3"):
        raise ValueError("GT preview requires an extracted Weave layout")
    e = lvs.Extractor(layout)
    checked = e.extract()
    if layout.get("sram") or layout.get("memories"):
        from .memory_ticks import bind

        bind(e, checked.stats)
    values = settled(e, {}, initial or layout.get("idle_state", {}))
    passive_levels(e, values)
    return devices_for(e, values), checked.stats


def devices_for(e, values):
    """Restore transient contacts, including locks and every physical observer."""
    walls = wall_taps(e)
    devices = {}
    hybrid=getattr(e,"hybrid_rom",None)
    live=hybrid.levels(values) if hybrid else {}
    for p, kind in e.kinds.items():
        delay = 1
        rear = side = ()
        if hybrid and p in hybrid.devices:
            action,_,_,dt=hybrid.eq[p]
            rear,side=hybrid.arcs[p]
            op="source" if action=="constant" else action
            delay=max(1,dt)
        elif kind in ("lever", lvs.TIE):
            op = "source"
        elif kind in lvs.TORCH or kind in ("repeater", lvs.LAMP):
            op = "torch" if kind in lvs.TORCH else ("lamp" if kind == lvs.LAMP else kind)
            rear = e.pin(p)
            if kind == "repeater":
                delay = e.delay[p]
                side = (e.locks[p],) if p in e.locks else ()
        elif kind == "observer":
            op = "observer"
            rear = (lvs.shift(p, e.facing(p)),)
        elif kind == lvs.BULB:
            op = "bulb"
            rear = e.power(p)
        elif kind == "comparator":
            op = e.prop(p, "mode", "compare")
            if p in e.subtract:
                a, b = e.inputs_by_device[p]
                rear, side = (a,), (b,)
            elif p in e.bulb_reads:
                rear = (e.bulb_reads[p],)
            else:
                rear = (e.rec[p][0],)
        elif kind == lvs.TRAP:
            op = "trapdoor"
            rear = e.power(p)
        elif kind == lvs.WALL:
            op = "wall"
            rear = (walls[p],)
        elif kind == lvs.RAIL:
            op = "rail"
            rear = rail_sources(e, p)
        else:
            continue
        prioritize = False
        if kind in lvs.DIODES:
            # Java raises tick priority when a diode points straight into
            # another diode, except for mutually facing outputs.
            front = lvs.shift(p, e.dirs[p], -1)
            prioritize = e.kind(front) in lvs.DIODES and lvs.shift(front, e.dirs[front], -1) != p
        devices[p] = Device(
            op, rear, side, delay, live.get(p,15 * int(values.get(p, 0))), prioritize=prioritize
        )
    return devices


def preview(
    layout,
    *,
    inputs=None,
    state=None,
    steps=0,
    stimulus=None,
    until=None,
    probes=(),
    trace_limit=4096,
    watch_state=None,
):
    """Generate safe manual pulses or replay precisely timed explicit lever edges."""
    devices, stats = extract(layout, state)
    pins = {name: tuple(q) for name, q in layout["inputs"].items()}
    clock = layout.get("clock")
    outputs = {k: tuple(v) for k, v in layout["outputs"].items()}
    if layout.get("oscillator"):
        if "RUN" in pins:
            raise ValueError("RUN conflicts with a user-defined input")
        pins["RUN"] = tuple(layout["oscillator"]["run"])
    if set(pins) & set(outputs):
        raise ValueError("ambiguous input and output probe names")
    watch = {**pins, **outputs}
    for point in probes:
        p = tuple(point)
        if len(p) != 3 or p not in devices:
            raise ValueError(f"no active device at {point}")
        watch[",".join(map(str, p))] = p
    monitor = None
    if layout.get("sram") or layout.get("memories") or stats["cts"].get("bank_pulses"):
        from .memory_ticks import WordMonitor

        monitor = WordMonitor(stats, devices, watch, trace_limit, watch_state)
    elif watch_state:
        raise ValueError("--watch-state needs a memory array or mixed memory project")
    if len(watch) * trace_limit > 4_000_000:
        raise ValueError("too many GT probes, reduce --trace-limit")
    drives = []

    def drive(t, values):
        if not isinstance(values, dict):
            raise ValueError("expected a GT input object")
        for name, bit in values.items():
            if name not in pins or type(bit) is not int or bit not in (0, 1):
                raise ValueError(f"unknown GT lever or invalid binary input: {name}")
            drives.append((t, pins[name], 15 * bit))

    hold = max(8, stats["settle_gt"] + 8)
    if stimulus is not None:
        if inputs or steps or not isinstance(stimulus, list) or len(stimulus) > 65536:
            raise ValueError("use either timed --stimulus or generated lever and clock steps")
        for row in stimulus:
            if (
                not isinstance(row, dict)
                or set(row) != {"gt", "inputs"}
                or type(row["gt"]) is not int
                or row["gt"] < 0
            ):
                raise ValueError("each GT event requires nonnegative gt and inputs")
            drive(row["gt"], row["inputs"])
        horizon = max((r["gt"] for r in stimulus), default=0) + hold
    else:
        if type(steps) is not int or not 0 <= steps <= 256 or (steps and not clock):
            raise ValueError("steps need a physical clock and a count in 0..256")
        drive(0, inputs or {})
        for i in range(steps):
            drive((2 * i + 1) * hold, {clock: 1})
            drive((2 * i + 2) * hold, {clock: 0})
        horizon = (2 * steps + 1) * hold
    network = Network(devices, probes=watch, trace_limit=trace_limit, monitor=monitor)
    result = network.run(drives, horizon if until is None else until)
    if monitor is not None:
        result.update(monitor.report(network))
    result.update(
        inputs=list(pins),
        outputs=list(outputs),
        coordinates=watch,
        hold_gt=hold,
        clock=clock,
        final_outputs={n: int(network.values[q] > 0) for n, q in outputs.items()},
    )
    return result
