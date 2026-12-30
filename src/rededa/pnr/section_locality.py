"""Explore vertical 16-cube phase using actual GT signal transitions.

A phase moves every voxel rigidly. No horizontal column, net or clock period
changes. Scores are workload-specific and are not wall-clock measurements.
"""

from __future__ import annotations

from collections import Counter

from ..verify import lvs
from ..verify.levels import passive_levels, settled
from ..verify.preview import devices_for
from ..verify.ticks import Network


def phases(weight, *, low_y, high_y, min_y=-64, max_y=319):
    """Rank each legal modulo-16 vertical phase by signal concentration.

    A section receives one vote per level transition at any device in it.
    The inverse Simpson index is the number of equally loaded sections which
    would have the same concentration. Integer comparison avoids tie noise.
    """
    if not weight or any(type(v) is not int or v <= 0 for v in weight.values()):
        raise ValueError("expected positive transition counts")
    if not min_y <= low_y <= high_y <= max_y or any(not low_y <= q[1] <= high_y for q in weight):
        raise ValueError("invalid original vertical extent")
    total = sum(weight.values())
    rows = []
    for phase in range(16):
        # A die at the build ceiling may only be translated down. Use one
        # legal representative per phase, with the original at offset zero.
        offset = phase if high_y + phase <= max_y else phase - 16
        if low_y + offset < min_y:
            continue
        votes = Counter()
        for (x, y, z), count in weight.items():
            votes[(x // 16, (y + offset) // 16, z // 16)] += count
        sum_sq = sum(v * v for v in votes.values())
        rows.append(
            dict(
                dy=offset,
                sections=len(votes),
                signals=total,
                sum_sq=sum_sq,
                largest=max(votes.values()),
                effective_sections=total**2 / sum_sq,
            )
        )
    return sorted(rows, key=lambda r: (-r["sum_sq"], r["sections"], abs(r["dy"]), r["dy"]))


class _Observer:
    pulse_nodes = frozenset()

    def __init__(self, root, start, stop):
        self.root = root
        self.start = start
        self.stop = stop
        self.counts = Counter()
        self.rises = 0

    def changed_at(self, net, p, value):
        if self.start <= net.now < self.stop:
            self.counts[p] += 1
            if p == self.root and value:
                self.rises += 1


def profile(layout, *, inputs=None, edges=40, min_y=-64, max_y=319):
    """Extract a powered single-clock circuit and score only full RUN cycles."""
    if type(edges) is not int or not 1 <= edges <= 256:
        raise ValueError("expected 1..256 sampled cycles")
    if (
        layout.get("format") not in ("weave/2", "weave/3")
        or not layout.get("oscillator")
        or layout.get("memories")
        or layout.get("sram")
        or layout.get("near_banks")
    ):
        raise ValueError("section trial needs a single ordinary clocked logic grid")
    e = lvs.Extractor(layout)
    extracted = e.extract()
    values = settled(e, {}, layout.get("initial_state") or {})
    passive_levels(e, values)
    devices = devices_for(e, values)
    pins = {name: p for p, name in e.inputs.items() if name != e.clock}
    inputs = inputs or {}
    if inputs.keys() - pins.keys() or any(
        type(v) is not int or v not in (0, 1) for v in inputs.values()
    ):
        raise ValueError("unknown or non-binary RUN input")
    drives = [(0, pins[k], 15 * v) for k, v in sorted(inputs.items())]
    period = e.oscillator["period_gt"]
    run = extracted.stats["settle_gt"] + 8
    drives.append((run, e.ctl, 15))
    start = run + 2 * period
    monitor = _Observer(tuple(e.oscillator["root"]), start, start + edges * period)
    network = Network(devices, monitor=monitor, trace_limit=2, event_limit=10_000_000)
    trace = network.run(drives, monitor.stop - 1)
    if monitor.rises != edges or trace["warning_counts"].get("TORCH_BURNOUT"):
        raise ValueError("invalid measured edge count or torch burnout in locality preview")
    return phases(
        monitor.counts, low_y=layout["low"][1], high_y=layout["high"][1], min_y=min_y, max_y=max_y
    )
