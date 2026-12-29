"""Electrical and timing checks for independent event inputs and local storage."""

from __future__ import annotations

from graphlib import TopologicalSorter, CycleError

from .. import anvil, lvs
from ..frontend.events import STEP, require
from .preview import devices_for
from . import event_links
from .ticks import Network


def _one(items, p):
    require(len(items) == 1, f"expected one driver at {p}")
    return items[0]


def _diodes(e, p, stop):
    """Walk only unbranched non-inverting rear paths to the specified source."""
    seen = set()
    delay = 0
    while p != stop:
        require(
            p not in seen and e.kind(p) == "repeater" and p not in e.locks,
            f"broken or gated clock/reset feeder at {p}",
        )
        seen.add(p)
        delay += e.delay[p]
        p = _one(e.inputs_by_device[p], p)
    return delay, seen


class Extracted:
    def __init__(self, layout, blocks=None, *, sizing=False):
        self.layout = layout
        self.inputs = {k: tuple(p) for k, p in layout["inputs"].items()}
        self.states = {k: tuple(r["q"]) for k, r in layout["registers"].items()}
        self.idle = {k: layout["idle_state"].get(k, 0) for k in self.states}
        self.clocks = {k: tuple(p) for k, p in layout["detectors"].items()}
        extra = {"RUN." + k: tuple(r["run"]) for k, r in layout.get("rings", {}).items()}
        self.e = e = lvs.Extractor({**layout, "inputs": {**layout["inputs"], **extra}}, blocks)
        self.bulbs = {
            k: tuple(r["store"])
            for k, r in layout["registers"].items()
            if r.get("storage") == "copper_bulb"
        }
        # Read the primary state bulb and its remote feedback copy as
        # one state variable. Derive both physical contacts independently.
        for name, point in self.bulbs.items():
            e.require(point, lvs.BULB)
            require(point not in e.qpins, "overlapping copper storage")
            e.qpins[point] = name
        e.trace_devices()
        for name, point in self.bulbs.items():
            del e.qpins[point]
            e.inputs_by_device[point] = (self.states[name],)
        self.outputs = e.outputs
        self.deps = e.inputs_by_device
        self.links = {}
        self.pulses = {}
        self.returns = {}
        self.routes = {}
        self.resets = {}
        from . import event_clock

        self.feeds = event_clock.bind(self)
        self._control()
        self._storage()
        try:
            self.order = tuple(TopologicalSorter(self.deps).static_order())
        except CycleError as exc:
            raise ValueError("events: combinational cycle outside storage") from exc
        require(set(self.order) == set(self.deps), "missing driver")
        self._timing()
        event_links.bind(self)
        self.rail_watches = event_links.watches(self)
        if not sizing:
            event_clock.qualify(self)
        self.graph = self._binary()
        self.levels = self.steady({}, self.idle)
        self.devices = devices_for(e, self.levels)

    def _control(self):
        e = self.e
        require(
            set(e.subtract)
            == set(self.clocks.values())
            | {tuple(self.layout["registers"][k]["gate"]) for k in self.bulbs}
            and list(self.clocks) == self.layout["clocks"]
            and len(e.subtract) == len(self.clocks) + len(self.bulbs),
            "unplanned or missing edge detector",
        )
        for name, cmp in self.clocks.items():
            source = self.feeds.get(name, {}).get("feed", self.inputs[name])
            rear, side = self.deps[cmp]
            a, fast = _diodes(e, rear, source)
            b, slow = _diodes(e, side, source)
            require(
                b - a == 4 and a == 2 and not fast.intersection(slow),
                f"{name}: require isolated 2/6 RT rise detector",
            )
            path = {source, *fast, *slow}
            for p, parents in self.deps.items():
                require(
                    p in path or p == cmp or not path.intersection(parents),
                    f"{name}: raw clock enters data fabric at {p}",
                )
            extra = self.feeds.get(name, {}).get("manual_rt", 0)
            a, b = a + extra, b + extra
            self.pulses[name] = dict(
                source=source, detector=cmp, fast_rt=a, slow_rt=b, width_gt=2 * (b - a)
            )
        for name, pair in self.layout["reset_pairs"].items():
            front, back = map(tuple, pair)
            pin, offset = event_links.reset(self, name, front)
            a, first = _diodes(e, front, pin)
            b, second = _diodes(e, back, pin)
            a, b = a + offset, b + offset
            require(not first.intersection(second) and b > a, f"{name}: reset delay loss")
            self.resets[name] = dict(front=front, back=back, fast_rt=a, slow_rt=b)

    def _storage(self):
        e = self.e
        seen, taps = set(), set()
        for name, q in self.states.items():
            e.require(q, lvs.BULB)
            obs = _one(e.power(q), q)
            height = 0
            while e.kind(obs) == "observer":
                require(e.facing(obs) == lvs.UP and obs not in seen, f"invalid observer at {obs}")
                seen.add(obs)
                height += 1
                obs = lvs.shift(obs, lvs.UP)
            require(height >= 2, "short return shaft")
            tap = obs
            e.require(tap, lvs.TRAP)
            taps.add(tap)
            iso = _one(e.power(tap), tap)
            iso, extra = event_links.isolation(self, name, iso)
            store = _one(self.deps[iso], iso)
            r = self.layout["registers"][name]
            if name in self.bulbs:
                gate = _one(e.power(store), store)
                require(
                    e.kind(iso) == "comparator"
                    and e.bulb_reads.get(iso) == self.bulbs[name]
                    and store == self.bulbs[name]
                    and gate in e.subtract
                    and gate == tuple(r["gate"])
                    and e.subtract[gate] == tuple(r["lock"])
                    and e.prop(store, "powered", "false") == "false",
                    f"{name}: wrong copper receiver, readout or pulse mask",
                )
                d, lock = self.deps[gate]
                self.returns[name] = dict(
                    q=q,
                    store=store,
                    tap=tap,
                    isolation=iso,
                    d=d,
                    lock=lock,
                    observers=height,
                    return_rt=height + e.delay[iso] + extra,
                    gate=gate,
                    storage="copper_bulb",
                )
                continue
            require(
                e.kind(iso) == "repeater"
                and iso not in e.locks
                and store in e.locks
                and e.kind(store) == "repeater"
                and store == tuple(r["store"])
                and e.locks[store] == tuple(r["lock"]),
                f"{name}: open column or misplaced lock contact",
            )
            lock = e.locks[store]
            require(
                e.kind(lock) == "repeater" and e.delay[store] == 1,
                f"{name}: lock requires a 1 RT storage cell",
            )
            d = _one(self.deps[store], store)
            self.returns[name] = dict(
                q=q,
                store=store,
                tap=tap,
                isolation=iso,
                d=d,
                lock=lock,
                observers=height,
                return_rt=height + e.delay[iso] + extra,
            )
        for kind, expected in (
            ("observer", seen | e.observers),
            (lvs.TRAP, taps),
            (
                lvs.BULB,
                set(self.states.values())
                | set(self.bulbs.values())
                | {pair[0] for pair in e.rec.values()},
            ),
            (lvs.WALL, set()),
            (lvs.RAIL, e.rails),
        ):
            require(
                {p for p, b in e.kinds.items() if b == kind} == expected,
                f"unexpected {kind} population",
            )
        require(
            set(e.locks) == {r["store"] for r in self.returns.values() if "gate" not in r}
            and len(e.bulb_reads) == len(self.states) + len(self.bulbs)
            and len(self.states) == len(e.locks) + len(self.bulbs),
            "storage sites not one-to-one",
        )

    def _timing(self):
        """Bound the earliest possible feedback against the latest lock closure."""
        e = self.e
        paths = {}
        special = set(self.clocks.values()) | {
            r[k] for r in self.resets.values() for k in ("front", "back")
        }
        for p in self.order:
            incoming = {}
            delta = e.delay.get(p, 0)
            for parent in self.deps[p]:
                for pin, (a, b) in paths[parent].items():
                    lo, hi = incoming.get(pin, (a + delta, b + delta))
                    incoming[pin] = (min(lo, a + delta), max(hi, b + delta))
            if not self.deps[p] or p in special:
                incoming[p] = (0, 0)
            paths[p] = incoming
        self.paths = paths
        clock_pins = set(self.clocks.values())
        all_q = set(self.states.values())
        for name, r in self.returns.items():
            load = paths[r["lock"]]
            data = paths[r["d"]]
            require(
                not data.keys() & clock_pins and not load.keys() & all_q,
                f"{name}: clock used as data or feedback through a write gate",
            )
            domains = [k for k, p in self.clocks.items() if p in load]
            require(len(domains) <= 1, f"{name}: mixed clocks at a write port")
            clock = domains[0] if domains else None
            arrival = 0
            if clock:
                a, b = load[self.clocks[clock]]
                require(a == b, f"{name}: reconvergent clock skew")
                arrival = a + self.pulses[clock]["fast_rt"] + 1
            self.routes[name] = dict(
                clock=clock, open_rt=arrival, close_rt=arrival + 4 if clock else None
            )
            for pin, reset in self.resets.items():
                f, b = reset["front"], reset["back"]
                if b not in load:
                    continue
                require(f in load and b in data and f in data, f"{name}: missing reset interlock")
                assertion = reset["slow_rt"] + load[b][0] - (reset["fast_rt"] + data[f][1])
                release = reset["slow_rt"] + data[b][0] - (reset["fast_rt"] + load[f][1])
                require(min(assertion, release) >= 2, f"{name}: reset setup/hold too short")
                self.routes[name].update(
                    reset=pin, assert_slack_rt=assertion, release_slack_rt=release
                )
        self.crossings = []
        for name, r in self.returns.items():
            routes = self.routes
            act = routes[name]
            for producer, origin in self.returns.items():
                distance = paths[r["d"]].get(origin["q"])
                if not distance:
                    continue
                source = routes[producer]
                require(act["clock"] and source["clock"], f"{name}: transparent feedback")
                arrival = source["open_rt"] + 1 + origin["return_rt"] + distance[0]
                margin = arrival - act["close_rt"]
                require(margin >= 2, f"{producer} to {name}: same-step hold margin {margin} RT")
                self.crossings.append(
                    dict(
                        source=producer,
                        destination=name,
                        hold_slack_rt=margin,
                        cross_domain=source["clock"] != act["clock"],
                    )
                )
        require(
            {r["clock"] for r in self.routes.values() if r["clock"]} == set(self.clocks),
            "unloaded clock input",
        )
        wire = max(hi for v in paths.values() for _, hi in v.values())
        control = max([7, *(r["slow_rt"] for r in self.resets.values())])
        longest_return = max(r["return_rt"] for r in self.returns.values())
        self.delay = control + 2 * wire + 1 + longest_return
        self.period = 2 * self.delay + 32

    def _binary(self):
        e, nodes, ids, positions = self.e, {}, {}, {}

        def alloc(p, op, *pins):
            n = len(nodes) + 1
            nodes[n] = (op, pins)
            positions[n] = p
            return n

        for p in self.order:
            parents = [ids[x] for x in self.deps[p]]
            if p in e.inputs:
                node = alloc(p, "IN")
            elif p in e.qpins:
                node = alloc(p, "STATE")
            elif e.kind(p) == lvs.TIE:
                node = alloc(p, "FALSE")
            elif p in e.subtract and p not in self.clocks.values():
                node = alloc(p, "AND", parents[0], -parents[1])
            elif p in e.subtract:
                # The two branches have just been proved to be a rising-only
                # pulse. The formal input denotes an edge, never CLK level.
                node = alloc(p, "BUF", parents[0])
            else:
                node = alloc(p, "OR" if len(parents) > 1 else "BUF", *parents)
                if e.kind(p) in lvs.TORCH:
                    node = alloc(p, "NOT", node)
            ids[p] = node
        next_bits = {}
        for name, r in self.returns.items():
            store = r["store"]
            if name in self.bulbs:
                power, q = ids[r["gate"]], ids[r["q"]]
                change = alloc(store, "AND", -q, power)
                keep = alloc(store, "AND", q, -power)
                next_bits[name] = alloc(store, "OR", change, keep)
                continue
            hold = ids[r["lock"]]
            old = alloc(store, "AND", hold, ids[r["q"]])
            new = alloc(store, "AND", -hold, ids[r["d"]])
            next_bits[name] = alloc(store, "OR", old, new)
        return dict(
            **({"sources": self.feeds} if self.feeds else {}),
            **(
                {"registered_links": self.links, "rail_guard": self.rail_check}
                if self.links
                else {}
            ),
            nodes=nodes,
            positions=positions,
            clock=STEP,
            next=next_bits,
            state={k: ids[p] for k, p in self.states.items()},
            inputs={k: ids[p] for k, p in self.inputs.items()},
            outputs={k: ids[p] for k, p in self.outputs.items()},
            initial_state=self.layout["initial_state"],
            detectors=self.pulses,
            reset_pairs=self.resets,
            contacts=self.returns,
            timing=self.routes,
            crossings=self.crossings,
        )

    def steady(self, inputs, state, *, edge=False):
        e = self.e
        v = {**e.idle_ring, **{p: inputs.get(k, 0) for p, k in e.inputs.items()}}
        v.update({p: state[k] for k, p in self.states.items()})
        for k, r in self.returns.items():
            v[r["store"]] = state[k]
            v[r["tap"]] = state[k]
        for p in self.order:
            if p in v:
                continue
            pins = self.deps[p]
            if p in e.subtract and p not in self.clocks.values():
                v[p] = int(v[pins[0]] and not v[pins[1]])
            elif p in e.subtract:
                v[p] = int(edge and v[pins[0]])
            else:
                v[p] = int(any(v[t] for t in pins)) ^ int(e.kind(p) in lvs.TORCH)
        if self.links:
            from .levels import passive_levels

            passive_levels(e, v)
        return v

    def parked(self):
        e, v = self.e, self.levels
        data = {}
        signals = {}
        flag = lambda b: "true" if b else "false"
        for p, raw in e.b.items():
            kind, attrs = lvs.parse(raw)
            props = attrs.copy()
            if kind in lvs.TORCH or kind in (lvs.LAMP, lvs.BULB):
                props["lit"] = flag(v[p])
            if kind in lvs.DIODES or kind in ("lever", lvs.TRAP, lvs.RAIL):
                props["powered"] = flag(v[p])
            if kind == lvs.TRAP:
                props["open"] = flag(v[p])
            if kind in ("observer", lvs.BULB):
                props["powered"] = "false"
            if kind == "repeater":
                props["locked"] = flag(p in e.locks and v[e.locks[p]])
            if kind == "comparator":
                signals[p] = 15 * v[p]
            data[p] = anvil._state(kind, props)
        return data, signals

    def waveform(self, rows):
        changes = []
        for i, row in enumerate(rows):
            for k, p in self.inputs.items():
                changes.append((i * self.period + 1, p, 15 * row[k]))
        probes = {**self.inputs, **self.outputs, **self.rail_watches}
        probes.update({"root." + k: r["root"] for k, r in self.feeds.items()})
        for tag, points in (
            ("edge", self.clocks),
            ("q", self.states),
            ("lock", {k: r["lock"] for k, r in self.returns.items()}),
        ):
            probes.update({tag + "." + k: p for k, p in points.items()})
        probes.update({"bulb." + k: q for k, q in self.bulbs.items()})
        probes.update({"toggle." + k: self.returns[k]["gate"] for k in self.bulbs})
        network = Network(self.devices, probes=probes, trace_limit=100000, event_limit=10000000)
        return network.run(changes, len(rows) * self.period)
