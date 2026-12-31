"""Isolated, physically extracted 4-bit retention loop and its full write decoder.

D is driven at the rear input of the actual write subtractor. The decoder,
including address, enable and clock, is left in circuit. Only diagnostics
are produced. There is no model of a computer, its routing, or Java speed.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from types import SimpleNamespace

from rededa.export import anvil
from rededa.pnr import signal_strength as ss
from rededa.verify.ticks import Device, Network
from tools.weave3_micro.meter import require

from . import mem_extract
from .workload import bits

_MODES = ("write", "disabled", "miss")
_START = 33


def snapshot(board):
    """Permit independent extraction from a portable, non-executable voxel image."""
    return dict(
        format="minechip/retained-voxels-1",
        depth=board.depth,
        width=board.width,
        reads=board.reads,
        inputs=board.inputs,
        outputs=board.outputs,
        blocks=[[p, raw] for p, raw in sorted(board.blocks.items())],
        probes=[
            [key, pos] for key, pos in sorted(board.probes.items(), key=lambda kv: repr(kv[0]))
        ],
    )


def restore(raw):
    require(raw["format"] == "minechip/retained-voxels-1", "unknown retained image")
    blocks = {tuple(p): state for p, state in raw["blocks"]}
    probes = {tuple(k) if isinstance(k, (list, tuple)) else k: tuple(q) for k, q in raw["probes"]}
    require(
        len(blocks) == len(raw["blocks"]) and len(probes) == len(raw["probes"]),
        "duplicate voxel or probe in retained image",
    )
    return SimpleNamespace(
        depth=raw["depth"],
        width=raw["width"],
        reads=raw["reads"],
        inputs=list(map(tuple, raw["inputs"])),
        outputs=list(map(tuple, raw["outputs"])),
        blocks=blocks,
        probes=probes,
    )


def _priority(blocks, p):
    """Java priority for a diode pointing into another non-opposing diode."""

    def front(site):
        kind, props = anvil._parse(blocks.get(site, "air"))
        if kind not in ("comparator", "repeater"):
            return None
        return ss._add(site, ss._neg(ss._FACING[props.get("facing", "north")]))

    ahead = front(p)
    return ahead is not None and front(ahead) not in (None, p)


@dataclass(frozen=True)
class Ring:
    board_sha256: str
    key: tuple
    modes: dict
    points: tuple
    loop: tuple
    q: tuple
    write: tuple
    feedback: tuple
    retained: tuple
    wgate: tuple
    fgate: tuple
    data: tuple
    clock: tuple
    enable: tuple
    address: tuple
    write_rt: int
    feedback_rt: int
    classes: tuple
    write_lead_rt: int = 0

    def delays(self):
        return tuple(self.modes["write"][p].delay_rt for p in (self.wgate, self.fgate))

    def describe(self):
        index = {p: i for i, p in enumerate(self.points)}
        return dict(
            contacts_sha256=self.board_sha256,
            cell=self.key,
            all_cell_delay_classes=self.classes,
            write_rt=self.write_rt,
            feedback_rt=self.feedback_rt,
            delays=self.delays(),
            write_open_rt=self.write_rt - self.write_lead_rt,
            modes=list(self.modes),
            devices=[
                [
                    p,
                    d.kind,
                    [index[q] for q in d.rear],
                    [index[q] for q in d.side],
                    d.delay_rt,
                    d.prioritize,
                    [self.modes[mode][p].initial for mode in self.modes],
                ]
                for p, d in self.modes["write"].items()
            ],
            sites={
                tag: index[getattr(self, tag)]
                for tag in (
                    "q",
                    "write",
                    "feedback",
                    "retained",
                    "wgate",
                    "fgate",
                    "data",
                    "clock",
                    "enable",
                )
            },
            loop=[index[p] for p in self.loop],
            address=[index[p] for p in self.address],
        )


def extract(board, row=0, lane=0):
    """Cut the D driver only. All gating comes from real lever contacts."""
    e = mem_extract.Extracted(board)
    require(
        e.reads == 1 and not e.read_inhibited and (row, lane) in e.cells,
        "expected one dedicated asynchronous physical sense port",
    )
    cell = e.cells[row, lane]
    data, wgate = e.eq[cell.write][1]
    fgate = e.eq[cell.feedback][1][1]
    address = tuple(e.inputs[e.width : e.width + e.aw])
    controls = {e.we, e.clock, *address}
    scope = set()
    todo = [cell.junction]
    while todo:
        p = todo.pop()
        if p in scope:
            continue
        scope.add(p)
        if p != data:
            todo.extend(e.eq[p][1])
    points = tuple(sorted(scope))
    require(
        controls | {data} <= scope and not (set(e.inputs) - controls) & scope,
        "missing physical write control or extra input",
    )
    require(
        set(cell.loop) <= scope
        and sum(e.eq[p][0] in ("subtract", "compare") for p in cell.loop) == 4,
        "expected a four-comparator storage loop",
    )
    require(e.support[data].isdisjoint(controls), "write data recirculates through the decoder")
    eq = {p: (op, e.deps[p], arg, d) for p, (op, _, arg, d) in e.eq.items()}
    lo, hi = mem_extract._phase_distance(eq, e.order, e.clock)
    classes = Counter()
    for other in e.cells.values():
        wg, fg = (e.eq[p][1][1] for p in (other.write, other.feedback))
        require(lo[wg] == hi[wg] and lo[fg] == hi[fg], "ambiguous clock-to-mask delays")
        classes[lo[wg], lo[fg]] += 1

    def settled(mode, clock):
        wa = row ^ int(mode == "miss")
        drive = "0" * e.width + bits(wa, e.aw) + bits(row, e.aw)
        drive += f"{int(mode != 'disabled')}{int(clock)}0"
        return e.levels(drive, "0" * e.width, (0,) * e.depth)

    modes = {}
    for mode in _MODES:
        live = settled(mode, False)
        active = settled(mode, True)
        require(
            (live[wgate], live[fgate]) == (15, 0)
            and (active[wgate], active[fgate]) == ((0, 15) if mode == "write" else (15, 0)),
            "physical word mask polarity or address mismatch",
        )
        devices = {}
        for p in points:
            op, src, _, delay = e.eq[p]
            if p == data or op in ("lever", "constant"):
                devices[p] = Device("source", initial=live[p])
                continue
            split = op in ("subtract", "compare")
            devices[p] = Device(
                "wire" if op == "max" else op,
                src[:1] if split else src,
                src[1:] if split else (),
                max(1, delay),
                live[p],
                prioritize=_priority(e.blocks, p),
            )
        modes[mode] = devices
    return Ring(
        e.digest,
        (row, lane),
        modes,
        points,
        tuple(sorted(cell.loop)),
        cell.junction,
        cell.write,
        cell.feedback,
        cell.retained,
        wgate,
        fgate,
        data,
        e.clock,
        e.we,
        address,
        lo[wgate],
        lo[fgate],
        tuple((w, f, n) for (w, f), n in sorted(classes.items())),
    )


def retune(ring, write, feedback):
    """Only vary two legal, physically present one-to-four RT repeaters."""
    require(
        all(type(v) is int and 1 <= v <= 4 for v in (write, feedback)),
        "invalid mask repeater delay",
    )
    old_w, old_f = ring.delays()
    modes = {}
    for mode, template in ring.modes.items():
        chosen = modes[mode] = template.copy()
        for p, delay in ((ring.wgate, write), (ring.fgate, feedback)):
            require(
                chosen[p].kind == "repeater" and not chosen[p].side,
                "cannot tune a non-repeater or locked mask",
            )
            chosen[p] = replace(chosen[p], delay_rt=delay)
    return replace(
        ring,
        modes=modes,
        write_rt=ring.write_rt + write - old_w,
        feedback_rt=ring.feedback_rt + feedback - old_f,
    )


def trial(ring, old, data, width_rt, *, reverse=False, priority=True, mode="write", hold_gt=None):
    """Run a pulse or two back-to-back writes with the enable held high.

    hold_gt changes the analog input by its complement at a signed offset
    from the nominal *local* write mask closure, after the decoder latency.
    Negative offsets are deliberate failures at the aperture boundary.
    """
    require(type(width_rt) is int and 1 <= width_rt <= 48, "invalid local pulse width")
    require(all(type(v) is int and 0 <= v < 16 for v in (old, data)), "invalid storage level")
    require(
        mode in (*_MODES, "repeat")
        and (
            hold_gt is None or (mode == "write" and type(hold_gt) is int and -16 <= hold_gt <= 24)
        ),
        "invalid storage operation",
    )
    template = ring.modes["write" if mode == "repeat" else mode]
    devices = {}
    for p in reversed(ring.points) if reverse else ring.points:
        d = template[p]
        value = old if p in ring.loop else data if p == ring.data else d.initial
        devices[p] = replace(d, initial=value, prioritize=priority and d.prioritize)
    idx = {p: i for i, p in enumerate(ring.points)}
    close = _START + 2 * (width_rt + ring.write_rt)
    interval = 2 * (max(ring.write_rt, ring.feedback_rt) + width_rt + 24)
    starts = [_START] if mode != "repeat" else [_START, _START + interval]
    drives = [(t + dt, ring.clock, v) for t in starts for dt, v in ((0, 15), (2 * width_rt, 0))]
    if hold_gt is not None or mode == "repeat":
        drives.append((close + (6 if hold_gt is None else hold_gt), ring.data, 15 - data))
    drives.sort(key=lambda item: item[0])
    if reverse:
        drives.reverse()
    until = starts[-1] + interval
    events = []
    changes = {p: [] for p in (*ring.loop, ring.write, ring.wgate, ring.fgate)}

    class Watch:
        pulse_nodes = frozenset()

        def changed_at(self, network, point, value):
            events.append([network.now, idx[point], value])
            if point in changes:
                changes[point].append((network.now, value))

    network = Network(devices, monitor=Watch(), event_limit=100_000)
    result = network.run(drives, until)
    inhibited = mode in ("miss", "disabled")
    targets = [old if inhibited else data]
    if mode == "repeat":
        targets.append(15 - data)
    gate_ok = True
    windows = []
    for p, rt, levels in (
        (ring.wgate, ring.write_rt, (0, 15)),
        (ring.fgate, ring.feedback_rt, (15, 0)),
    ):
        lead = ring.write_lead_rt if p == ring.wgate else 0
        expected = (
            []
            if inhibited
            else [
                (t + 2 * (rt + (width_rt if i else -lead)), level)
                for t in starts
                for i, level in enumerate(levels)
            ]
        )
        gate_ok &= changes[p] == expected
        windows.append(changes[p])
    settled = True
    extra = Counter()
    for p in ring.loop:
        value = old
        for start, target in zip(starts, targets, strict=True):
            edits = [v for t, v in changes[p] if start <= t < start + interval]
            required = int(value != target)
            extra[p] += max(0, len(edits) - required)
            if edits:
                value = edits[-1]
            settled &= value == target
        settled &= network.values[p] == targets[-1]
    settled &= not network.values[ring.write] and network.values[ring.wgate] == 15
    settled &= (
        not network.values[ring.fgate] and not result["pending"] and not result["warning_counts"]
    )
    return dict(
        old=old,
        data=data,
        mode=mode,
        width_rt=width_rt,
        delays=ring.delays(),
        reverse=reverse,
        priority=priority,
        hold_gt=hold_gt,
        drives=[[t, idx[p], v] for t, p, v in drives],
        until_gt=until,
        events=events,
        windows=windows,
        gate_ok=gate_ok,
        settled=settled,
        final=[network.values[p] for p in ring.loop],
        pending=result["pending"],
        warnings=result["warnings"],
        extra_q_edges=extra[ring.q],
        extra_loop_edges=sum(extra.values()),
    )
