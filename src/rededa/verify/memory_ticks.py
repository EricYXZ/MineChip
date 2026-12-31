"""Recover physical SRAM locks and return shafts after the formal memory cut."""

from __future__ import annotations

from collections import defaultdict
from graphlib import TopologicalSorter

from .. import lvs


def bind(e, stats):
    """Use real storage cuts while computing a parked device image.

    Word-cell extraction substitutes the D of temporary capture cells when
    proving a complete transition. GT simulation must keep the actual Q, lock,
    door, shaft, bulb and comparator until the next physical sample.
    """
    paths = stats["clock_paths"] | stats.get("capture_paths", {})
    e.reg = {name: dict(path) for name, path in paths.items()}
    for path in paths.values():
        e.inputs_by_device[path["q"]] = ()
    e.order = tuple(TopologicalSorter(e.inputs_by_device).static_order())
    outputs = e.qpins | e.sample_pins
    for reader, (bulb, sensor) in e.rec.items():
        if reader in e.external_links:
            link = e.external_links[reader]
            # RUN's manual inhibit may already be outside the parked data
            # DAG. Its full physical wall still belongs to the preview.
            lvs.expect(
                link["receiver"] == bulb and link["observer"] == sensor
                and link["contact"] not in outputs
                and (e.inputs_by_device.get(reader) == (link["launch"],)
                     or reader in getattr(e, "idle_ring", {})),
                "RAM.EXTERNAL", reader, "external wall aliases stored data",
            )
            continue
        (q,) = e.inputs_by_device[reader]
        lvs.expect(q in outputs, "RAM.TAP", reader, "unrecognized stored receiver")
        path = e.reg[outputs[q]]
        # Both return styles were checked by word-cell LVS, including the
        # unique strong driver of this door. No event metadata is trusted.
        wall = e.kind(lvs.shift(sensor, lvs.UP)) == lvs.WALL
        tap = lvs.shift(q, lvs.SIDE["south"], 1 if wall else 2)
        lvs.expect(
            tap in e.wall_uses and e.power(tap) == (q,), "RAM.TAP", q, "missing storage transmitter"
        )
        path.update(observer=sensor, tap=tap)


class WordMonitor:
    """Observe *actual* low lock intervals, including disabled or late word lines.

    The monitor has no way to store a bit or schedule a tick. A changed
    physical contact is the only cause of a recorded edge.
    """

    def __init__(self, stats, devices, watch, trace_limit, selected):
        self.states = stats["clock_paths"]
        self.captures = stats.get("capture_paths", {})
        self.paths = self.states | self.captures
        self.active = {}
        self.windows = []
        self.limit = min(65536, trace_limit * 4)
        self.opened = self.changed = self.closed = 0
        self.locks = defaultdict(list)
        self.data = defaultdict(list)
        self.q = {}
        self.last_data = {}
        self.channels = {}
        self.pulses = []
        self.widths = {}
        self.rising = {}
        self.copper = set()
        self.paired = set()
        for name, r in self.paths.items():
            if "master" in r:
                self.paired.add(name)
                continue
            if r.get("storage") == "copper_bulb":
                self.copper.add(name)
                lock, data = r["gate"], r["mask"]
            else:
                lock, data = r["lock"], r["d"]
            self.locks[lock].append(name)
            self.data[data].append(name)
            self.q[r["q"]] = name
            lvs.expect(
                devices[lock].initial == (0 if name in self.copper else 15),
                "RAM.IDLE", r["q"], "open gate at power up"
            )
        timing = stats["cts"]
        self.mixed = "bank_pulses" in timing
        sources = timing["bank_pulses"] if self.mixed else timing["pulse_sources"]
        for i, row in enumerate(sources):
            p = tuple(row["position"])
            label = "@sample" if p == timing.get("sample_source") else f"@commit[{i}]"
            self.widths[p] = row["width_rt"] * 2
            self.channels[label] = p
        if selected is None:
            selected = [next(iter(bank)) for bank in (self.captures, self.states) if bank]
        for name in selected:
            if name not in self.paths:
                raise ValueError(f"unknown RAM state or capture {name}")
            r = self.paths[name]
            if name in self.paired:
                for key in ("master", "slave"):
                    (side,) = devices[r[key]].side
                    self.channels[f"@{key}_lock:{name}"] = side
                kinds = ("d", "q")
            else:
                kinds = ("gate", "mask", "q") if name in self.copper else ("lock", "d", "q")
            for kind in kinds:
                self.channels[f"@{kind}:{name}"] = r[kind]
        if watch.keys() & self.channels.keys():
            raise ValueError("RAM signal name conflicts with an external pin")
        watch.update(self.channels)
        self.pulse_nodes = self.locks.keys() | self.widths.keys()

    def changed_at(self, net, point, value):
        gt = net.now
        if point in self.widths:
            if value:
                self.rising[point] = gt
            else:
                start = self.rising.pop(point, None)
                if start is None or gt - start != self.widths[point]:
                    net._alert(
                        "RAM_PULSE_WIDTH", point, opened_gt=start, expected_gt=self.widths[point]
                    )
                if len(self.pulses) < self.limit:
                    self.pulses.append(dict(position=point, open_gt=start, close_gt=gt))
        if point in self.locks:
            for name in self.locks[point]:
                r = self.paths[name]
                toggle = name in self.copper
                q, d = r["q"], r["mask"] if toggle else r["d"]
                if bool(value) == toggle:
                    self.opened += 1
                    before = int(bool(net.values[q]))
                    row = dict(
                        name=name,
                        phase="toggle" if toggle else "capture" if name in self.captures else "commit",
                        **({"gate": point} if toggle else {"lock": point}),
                        q=q,
                        d=d,
                        open_gt=gt,
                        close_gt=None,
                        before=before,
                        data=1 - before if toggle else int(bool(net.values[d])),
                        writes=0,
                        first_write_gt=None,
                        after=None,
                    )
                    self.active[name] = row
                    if len(self.windows) < self.limit:
                        self.windows.append(row)
                    elif self.opened == self.limit + 1:
                        net._alert("RAM_TRACE_TRUNCATED", point, records=self.limit)
                    if self.last_data.get(d) == gt:
                        net._alert("RAM_SETUP", d, name=name)
                else:
                    row = self.active.pop(name)
                    self.closed += 1
                    row.update(close_gt=gt, after=int(bool(net.values[q])))
                    width = 2 * (r["close_rt"] - r["open_rt"])
                    if gt - row["open_gt"] != width:
                        net._alert(
                            "RAM_WINDOW_WIDTH",
                            point,
                            name=name,
                            width_gt=gt - row["open_gt"],
                            expected_gt=width,
                        )
                    if row["after"] != row["data"] or row["writes"] > 1:
                        net._alert("RAM_WRITE", q, name=name)
                    if self.mixed and row["writes"] and (
                        row["first_write_gt"] != row["open_gt"] + (0 if toggle else 2)
                    ):
                        net._alert("RAM_WRITE_TIME", q, name=name)
        if point in self.data:
            self.last_data[point] = gt
            for name in self.data[point]:
                if name in self.active:
                    net._alert("RAM_DATA_HOLD", point, name=name)
        if point in self.q:
            name = self.q[point]
            self.changed += 1
            if name not in self.active:
                net._alert("RAM_LOCKED_WRITE", point, name=name)
                return
            row = self.active[name]
            row["writes"] += 1
            if row["first_write_gt"] is None:
                row["first_write_gt"] = gt

    def report(self, network):
        def state(bank):
            return {name: int(bool(network.values[r["q"]])) for name, r in bank.items()}

        return dict(
            channels=list(self.channels),
            final_state=state(self.states),
            capture_state=state(self.captures),
            memory=dict(
                stored_bits=len(self.states),
                capture_bits=len(self.captures),
                pulses=self.pulses,
                windows=self.windows,
                opened=self.opened,
                closed=self.closed,
                active=len(self.active),
                q_changes=self.changed,
                **(dict(paired_bits=len(self.paired), copper_bits=len(self.copper),
                        word_bits=len(self.states) - len(self.paired) - len(self.copper))
                   if self.paired or self.copper else {}),
            ),
        )
