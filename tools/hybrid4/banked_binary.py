"""Fixed technology control for the isolated byte-enabled strength array.

Bind logical roles by the memory master interface order, independently
recover every physical contact, and apply the exact same pin stream as on
the voltage trial. Counts of changing devices exclude passive junctions.
They are not neighbor calls, a server rate or an admission decision.
"""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
from struct import Struct
from types import SimpleNamespace

from rededa.pnr import near_bank, near_bank_lvs
from rededa.verify import levels, preview, ticks
from rededa.verify.memory_ticks import WordMonitor
from tools.weave3_micro.meter import digest, require

from . import bank_guard, banked_voltage_gt as wave, lab_io as io


def port_map(master, e):
    # This constructor's standard order is byte enables, WA, data, RA, CLK.
    # No user HDL names or asserted spelling of a generated pin is used.
    pins = {name: q for q, name in e.inputs.items()}
    outputs = tuple(e.outputs[k] for k in master.outputs)
    storage = tuple(e.reg[k]["q"] for k in master.registers)
    width = master.spec.width
    groups = master.spec.groups
    num = master.spec.addr_bits
    source = [pins[k] for k in master.inputs]
    start = num + groups
    require(len(source) == 1+width+groups+2*num and source[-1] == pins[e.clock]
            and len(set(outputs)) == width and len(set(storage)) == 8*width
            and tuple(master.spec.rows) == tuple(range(8)), "unexpected array interface")
    reordered = (source[start:start+width] + source[groups:start] +
                 source[start+width:-1] + source[:groups] + source[-1:])
    require(len(set(reordered)) == len(pins) == len(source), "misordered binary contacts")
    return SimpleNamespace(inputs=reordered, outputs=outputs, width=width, q=storage)


def _simulate(e, phy, interface, operations, span, target, reverse, replay):
    initial = levels.settled(e, {}, {})
    levels.passive_levels(e, initial)
    devices = dict(sorted(preview.devices_for(e, initial).items(), reverse=reverse))
    monitor = WordMonitor(phy.stats, devices, {}, 65536, ())
    index = {p: i for i, p in enumerate(sorted(devices))}
    live = {p: dev.initial for p, dev in devices.items()}
    drives, refs = wave._plan(interface, operations, span, full_clock=True)
    if reverse:
        drives.reverse()
    event = Struct("<IIB")
    raw = bytearray()
    endpoint = set(interface.q) | set(interface.outputs)
    seen, counts, excess = Counter(), Counter(), Counter()
    expected = sum(mask.bit_count() * 8 for _, _, _, mask in operations)
    observed = []
    first = {}
    high = 0

    def finish(phase):
        _, words, r, _, _ = refs[phase]
        width = interface.width
        actual = [sum((1 << (i%width)) for i in range(k*width, (k+1)*width)
                      if live[interface.q[i]]) for k in range(8)]
        output = sum(1 << bit for bit, p in enumerate(interface.outputs) if live[p])
        require(tuple(actual) == words and output == words[r], f"binary state divergence at {phase}")
        observed.append((output, output, actual))
        for p, n in seen.items():
            if n > 1:
                kind = "output" if p in interface.outputs else "state"
                excess[kind] += n-1
                first.setdefault(kind, (phase, p, n))
        seen.clear()

    class Watch:
        pulse_nodes = frozenset()
        current = 0

        def changed_at(self, net, p, value):
            nonlocal high
            phase, tick = divmod(net.now-1, span)
            while self.current < phase:
                finish(self.current)
                self.current += 1
            monitor.changed_at(net, p, value)
            require(live[p] != value, "repeated change")
            live[p] = value
            counts[devices[p].kind] += 1
            if p in endpoint:
                seen[p] += 1
            high = max(high, tick)
            raw.extend(event.pack(net.now, index[p], value))
            if len(raw) >= 65536:
                record(raw)
                raw.clear()

    obs = Watch()
    with wave._raw(target, replay) as record:
        run = ticks.Network(devices, monitor=obs, event_limit=10_000_000).run(drives, len(refs)*span)
        record(raw)
    for k in range(obs.current, len(refs)):
        finish(k)
    require(monitor.opened == monitor.closed == expected and not monitor.active
            and not run["pending"] and not run["warning_counts"],
            f"uncommitted word windows {monitor.opened}/{expected}, {run['warning_counts']}")
    return dict(reverse=reverse, phases=len(refs), operations=len(operations),
                windows=monitor.opened, pulse_count=len(monitor.pulses), span_gt=span,
                last_gt=high, changes=dict(counts), events=sum(counts.values()),
                order=io.sha(sorted(devices)), stimuli=io.sha(drives), trace=digest(target),
                observations=io.sha(observed), excess_edges=dict(excess), first=first)


def active(changes):
    return sum(n for kind, n in changes.items() if kind not in ("source", "wire", "lamp"))


def run(folder, candidate, *, replay=False):
    folder, candidate = Path(folder), Path(candidate)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    tested = io.read(candidate / "result.json")
    width = tested["width"]
    span = tested["clocked"]["half_gt"]
    cases = wave.operations(width)[:tested["limit"]]
    require(width == 32 and tested["operations"] == io.sha(cases)
            and tested["status"] == "SCREENED" and span == 350,
            "incompatible clock or operations")
    master = near_bank.make(range(8), width, width//8, south_read=True, south_data=True)
    e, phy = near_bank_lvs._probe(master)
    interface = port_map(master, e)
    before = bank_guard.metrics(master, (e, phy))
    runs = []
    for i, proposal in enumerate(tested["exposures"]):
        reference = _simulate(e, phy, interface, cases, span, folder / f"events-{i}.bin.gz",
                              bool(i), replay)
        require(reference["observations"] == proposal["observations"] and
                reference["windows"] == 4*proposal["windows"]
                and reference["phases"] == proposal["phases"]
                and reference["reverse"] == proposal["reverse"], "mismatched state or exposure")
        reference.update(binary_changes=active(reference["changes"]),
                         voltage_changes=active(proposal["kinds"]))
        runs.append(reference)
        print(reference, flush=True)
    require(len(runs) == 2, "both event orders are required")
    data = dict(format="minechip/byte-control-1", status="MEASURED", scored=False,
                trial=digest(candidate / "result.json"), operations=tested["operations"],
                control=before, control_with_levers=len(master.blocks)+len(interface.inputs),
                candidate_with_levers=tested["clocked"]["blocks"], exposures=runs)
    return io.freeze(folder / "result.json", data, replay)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("candidate", type=Path)
    p.add_argument("folder", type=Path)
    p.add_argument("--replay", action="store_true")
    args = p.parse_args(argv)
    result = run(args.folder, args.candidate, replay=args.replay)
    print(result["status"], result["control_with_levers"], result["candidate_with_levers"])


if __name__ == "__main__":
    main()
