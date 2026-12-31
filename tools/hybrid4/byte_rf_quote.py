"""Quote and preflight an electrically matched, direct asynchronous Java pair.

This is a scheduling input only. It starts no JVM. A and B see the same
single WE, independent address buses, clock, initial empty memory and lamp
loads. A different physical binary master must have its own comparison.
"""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
from struct import Struct
from types import SimpleNamespace

from rededa import logic, rtl
from rededa.pnr import near_bank, near_bank_lvs
from rededa.synth import cluster_logic
from rededa.verify import levels, preview, ticks
from rededa.verify.memory_ticks import WordMonitor
from tools.weave3_micro.meter import digest, require

from . import bank_guard, banked_voltage_gt as wave, byte_lab_board as loads
from . import byte_rf_gt as gt, byte_rf_lvs, byte_rf_proof as proof, byte_rf_study as study
from . import byte_rf_tiles as tiles, lab_io as io, mem_extract, retained_timing


def prepare_control(s):
    require(
        s.decision() == "mirror_1r1w"
        and s.width == 32
        and s.write_bits == s.read_bits[0]
        and s.write_codes == s.read_codes[0],
        "cannot substitute an unmatched binary interface",
    )
    m = near_bank.make(s.write_codes, s.width, 1, south_read=True, south_data=True)
    e, phy = near_bank_lvs._probe(m)
    pins = {name: p for p, name in e.inputs.items()}
    order = [pins[name] for name in m.inputs]
    n = s.write_bits
    require(
        m.spec.addr_bits == n
        and m.write_width_rt == 4
        and len(order) == s.width + 2 * n + 2
        and e.inputs[order[-1]] == e.clock,
        "incompatible hold, write aperture or addressing",
    )
    inputs = (
        order[n + 1 : n + 1 + s.width]
        + order[1 : n + 1]
        + order[n + 1 + s.width : -1]
        + [order[0], order[-1]]
    )
    outputs = [e.outputs[name] for name in m.outputs]
    q = [e.reg[name]["q"] for name in m.registers]
    require(
        len(q) == len(set(q)) == s.state_bits
        and len(inputs) == len(set(inputs))
        and set(q) == e.locks.keys()
        and len(outputs) == s.width,
        "incorrect physical Q correspondence",
    )
    return SimpleNamespace(master=m, e=e, phy=phy, inputs=inputs, outputs=outputs, q=q)


def _miter(board):
    e, m, net = board.e, board.master, board.phy.graph
    g = rtl.Graph()
    g.clock = e.clock
    pins = [e.inputs[p] for p in board.inputs]
    require(pins[-1] == e.clock and set(pins[:-1]) == net["inputs"].keys(), "foreign binary pin")
    g.inputs = {k: g.make("IN", k) for k in pins[:-1]}
    states = [e.qpins[p] for p in board.q]
    g.state_bits = {k: g.make("IN", k) for k in states}
    g.initial_state = {}
    logicg = logic.Logic(g, "ripple")
    data = tuple(g.inputs.values())
    width, n = m.spec.width, m.spec.addr_bits
    wa, ra, we = data[width : width + n], data[width + n : -1], data[-1]

    def select(address, row):
        return g.make("AND", *(pin if row >> i & 1 else -pin for i, pin in enumerate(address)))

    terms = [[] for _ in range(width)]
    actual = {}
    g.next_bits = {}
    g.outputs = {}
    for i, name in enumerate(states):
        r, j = divmod(i, width)
        code = m.spec.rows[r]
        q = g.state_bits[name]
        enabled = g.make("AND", we, select(wa, code))
        g.next_bits[name] = logicg.choose(enabled, (data[j],), (q,))[0]
        terms[j].append(g.make("AND", select(ra, code), q))
        g.outputs[f"open{i}"] = enabled
        actual[f"open{i}"] = net["write_enable"][name]
    g.outputs.update({key: g.make("OR", *row) for key, row in zip(m.outputs, terms, strict=True)})
    physical = dict(net, outputs={**net["outputs"], **actual})
    return cluster_logic._reference(g), physical, len(g.outputs) + len(states)


def launch_limits(e):
    """Latest setup and earliest release at each physical gate, in RT."""
    cmin, cmax = mem_extract._phase_distance(e.cut, e.order, e.clock)
    opened, _, closed = e.metrics["aperture_rt"]
    installed = opened + 3
    rows = []
    controls = (*e.wa, e.we)
    for pin in (*e.data, *controls):
        lo, hi = mem_extract._phase_distance(e.cut, e.order, pin)
        bounds = []
        for (r, j), cell in e.cells.items():
            if pin in e.data:
                if pin not in e.data[j * 4 : j * 4 + 4]:
                    continue
                checks = [(e.write_drive[r, j], opened, closed)]
            else:
                wg = e.masks[r, j]["write"]
                fg = e.masks[r, j]["feedback"]
                nodes = retained_timing._control_meetings(e, wg, pin, cmin, lo)
                require(
                    nodes == retained_timing._control_meetings(e, fg, pin, cmin, lo),
                    "word and feedback qualifiers do not meet at the same site",
                )
                checks = [(p, cmin[p], cmax[p]) for p in sorted(nodes)]
            for point, begin, end in checks:
                bounds.append(
                    (hi[point] + 1 + opened - begin, end + 4 + 3 - opened - lo[point], r, j, point)
                )
        require(bounds, "missing write input or timing path")
        a = max(bounds, key=lambda row: row[0])
        b = max(bounds, key=lambda row: row[1])
        rows.append(
            dict(
                pin=pin,
                setup_before_open_rt=a[0],
                hold_after_open_rt=b[1],
                setup_endpoint=a[2:],
                hold_endpoint=b[2:],
            )
        )
    setup = max(r["setup_before_open_rt"] for r in rows)
    hold = max(r["hold_after_open_rt"] for r in rows)
    return dict(
        setup_before_open_rt=setup,
        hold_after_open_rt=hold,
        gate_insertion_rt=installed,
        ready_before_clk_rt=setup - installed,
        stable_after_clk_rt=hold + installed,
        clock_to_read_rt=e.metrics["clock_to_read_rt"] + 3,
        requirements=rows,
    )


def material(blocks, sockets, ports, step):
    lamps = loads._lamps(blocks, sockets, step)
    raw = dict(blocks)
    raw.update(dict.fromkeys(lamps, "redstone_lamp"))
    size = [max(a) - min(a) + 1 for a in zip(*raw, strict=True)]
    return dict(
        blocks=len(raw),
        core_without_test_levers=len(blocks) - len(ports),
        external_levers=len(ports),
        display_lamps=len(lamps),
        size=size,
        chunks=len({(x // 16, z // 16) for x, _, z in raw}),
        layout_sha256=io.sha(sorted(raw.items())),
        pins_sha256=io.sha([ports, lamps]),
    )


def inspect_wave(control, e, ops, path, reverse, span, replay):
    """Count every raw W3 driver, including terminal glitches and unsettled apertures."""
    setup = levels.settled(control.e, {}, {})
    levels.passive_levels(control.e, setup)
    devices = dict(sorted(preview.devices_for(control.e, setup).items(), reverse=reverse))
    monitor = WordMonitor(control.phy.stats, devices, {}, 65536, ())
    ids = {p: i for i, p in enumerate(sorted(devices))}
    drives, checks = gt._plan(e, control, ops, span)
    if reverse:
        drives.reverse()
    live = {p: d.initial for p, d in devices.items()}
    terminals = set(control.outputs) | set(control.q)
    seen = Counter()
    totals = Counter()
    raw = bytearray()
    codec = Struct("<IIB")
    expected = excess = unsettled = high = 0
    prior = 0
    phase = 0
    failures = {}

    def finish(k):
        nonlocal expected, excess, unsettled, prior
        _, wa, ra, we, rising, _, after = checks[k]
        val = dict(zip(e.spec.read_codes[0], after, strict=True)).get(ra, 0)
        expected += (val ^ prior).bit_count()
        for i, p in enumerate(control.q):
            r, j = divmod(i, e.spec.width)
            selected = we and rising and e.spec.write_codes[r] == wa
            require(
                (not seen[p] or selected)
                and seen[p] <= 1
                and live[p] == 15 * int(after[r] >> j & 1),
                "unselected or incorrect W3 stored state",
            )
        for j, p in enumerate(control.outputs):
            target = 15 * int(val >> j & 1)
            if live[p] != target:
                unsettled += 1
                failures.setdefault(
                    "settling", dict(phase=k, bit=j, desired=target, actual=live[p])
                )
            minimum = int(bool((prior ^ val) >> j & 1))
            if seen[p] > minimum:
                excess += seen[p] - minimum
                failures.setdefault("extra", dict(phase=k, bit=j, wanted=minimum, actual=seen[p]))
        prior = val
        seen.clear()

    class Watch:
        pulse_nodes = frozenset()

        def changed_at(self, net, p, value):
            nonlocal phase, high
            k, offset = divmod(net.now - 1, span)
            while phase < k:
                finish(phase)
                phase += 1
            monitor.changed_at(net, p, value)
            live[p] = value
            if p in terminals:
                seen[p] += 1
            high = max(high, offset)
            totals[devices[p].kind] += 1
            raw.extend(codec.pack(net.now, ids[p], value))
            if len(raw) >= 65536:
                record(raw)
                raw.clear()

    with wave._raw(path, replay) as record:
        net = ticks.Network(devices, event_limit=10_000_000, trace_limit=2, monitor=Watch())
        measured = net.run(drives, len(checks) * span)
        record(raw)
    while phase < len(checks):
        finish(phase)
        phase += 1
    count = sum(we and wa in e.spec.write_codes for _, wa, _, we in ops) * e.spec.width
    require(
        monitor.opened == monitor.closed == count
        and not monitor.active
        and not measured["pending"]
        and not measured["warning_counts"],
        "unclosed W3 control",
    )
    return dict(
        reverse=reverse,
        status="REJECT" if failures else "SCREENED",
        scored=False,
        operations=len(ops),
        controls_sha256=io.sha(ops),
        last_gt=high,
        windows=count,
        transitions=dict(totals),
        output_minimum=expected,
        extra_driver_edges=excess,
        unsettled=unsettled,
        first=failures,
        trace_sha256=digest(path),
        index_sha256=io.sha(sorted(devices)),
    )


def _active(row):
    return sum(n for k, n in row["transitions"].items() if k not in {"source", "wire", "lamp"})


def run(folder, candidate, *, replay=False, half_gt=None):
    folder, candidate = Path(folder), Path(candidate)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    try:
        record = io.read(candidate / "result.json")
        require(
            record["format"] == "minechip/rf-scan-1"
            and record["status"] == "SCREENED"
            and record["proof"]["status"] == "PROVED"
            and len(record["traces"]) == 2
            and record["scored"] is False,
            "an unqualified physical candidate is not a quote",
        )
        s = study.spec(record["specification"])
        require(
            all(digest(candidate / k) == h for k, h in record["hashes"].items()),
            "altered voltage source",
        )
        # Rebuild the same geometry and rerun the native array proof. Do not
        # select an easier physical trace just because a larger one failed.
        raw = tiles.build(s, pitch=6)
        e = byte_rf_lvs.Bank(raw)
        b = tiles.attach(raw)
        require(
            e.inventory() == record["electrical"]
            and io.sha(sorted(b.blocks.items()))
            == io.sha(io.read(candidate / "geometry.json")["blocks"]),
            "changed underlying voltage macro",
        )
        require(
            proof.certify(e, candidate / "proof", replay=True) == record["proof"],
            "failed voltage proof replay",
        )
        a = prepare_control(s)
        direction = (0, 0, 1)
        mater = {
            "A": material(a.e.b, list(a.master.outputs.values()), a.inputs, direction),
            "B": material(b.blocks, b.outputs, b.inputs, (-1, 0, 0)),
        }
        io.freeze(
            folder / "binary-geometry.json",
            dict(
                blocks=sorted(a.e.b.items()),
                inputs=a.inputs,
                outputs=a.outputs,
                terminals=list(a.master.outputs.values()),
                q=a.q,
            ),
            replay,
        )
        binary = proof._prove(folder / "binary-proof", _miter(a), replay)
        require(
            binary["free_state_bits"] == record["proof"]["state_bits"] == s.state_bits
            and binary["free_inputs"] == len(b.inputs) - 1
            and len(a.inputs) == len(b.inputs),
            "incompatible write, read, hold or state count",
        )
        strobe = launch_limits(e)
        original = bank_guard.metrics(a.master, (a.e, a.phy))
        iq = gt.operations(s)
        if replay:
            half_gt = io.read(folder / "result.json")["schedule_half_gt"]
        span = record["trace_half_gt"] if half_gt is None else half_gt
        require(
            type(span) is int and span >= record["trace_half_gt"],
            "a longer stress observation must not shorten the reference budget",
        )
        traces = []
        for i, proposal in enumerate(record["traces"]):
            extra = {}
            if span != record["trace_half_gt"]:
                proposal = gt.sweep(
                    e, b, folder / f"voltage-{i}.bin.gz", reverse=bool(i), replay=replay, span=span
                )
                extra["extended_voltage"] = proposal
            control = inspect_wave(a, e, iq, folder / f"control-{i}.bin.gz", bool(i), span, replay)
            require(
                control["reverse"] == proposal["reverse"]
                and control["controls_sha256"] == proposal["controls_sha256"]
                and control["windows"] == 4 * proposal["windows"],
                "unequal benchmark sequence",
            )
            traces.append(
                dict(
                    **extra,
                    binary=control,
                    voltage_trace_sha256=proposal["trace_sha256"],
                    binary_active_events=_active(control),
                    voltage_active_events=_active(proposal),
                    voltage_last_gt=proposal["last_event_gt"],
                )
            )
            print(
                i,
                control["status"],
                control["first"],
                _active(control),
                _active(proposal),
                flush=True,
            )
        status = (
            "REJECT"
            if any(
                r["binary"]["status"] == "REJECT"
                or r.get("extended_voltage", {}).get("status") == "REJECT"
                for r in traces
            )
            else "SCREENED"
        )
        result = dict(
            format="minechip/voltage-file-quote-1",
            status=status,
            admission="DEFER",
            java=False,
            scored=False,
            scope="independent matched macro, raw output drivers",
            original=digest(candidate / "result.json"),
            material=mater,
            binary_proof=binary,
            voltage_proof=record["proof"],
            binary_timing=original,
            voltage_timing=strobe,
            minimum_both_read_ports=1,
            physical_write_pulse_rt=4,
            initial_words="zero",
            hole_behavior="read zero, write no cell",
            profiles=traces,
            selected_operations=iq,
            schedule_half_gt=span,
            binary_geometry_sha256=digest(folder / "binary-geometry.json"),
        )
        return io.freeze(folder / "result.json", result, replay)
    except Exception as exc:
        if not replay:
            io.freeze(
                folder / "failure.json",
                dict(
                    reason=io.public(exc), kind=type(exc).__name__, files=study._inventory(folder)
                ),
                False,
            )
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["run", "replay"])
    parser.add_argument("folder", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--half-gt", type=int)
    args = parser.parse_args()
    print(
        run(args.folder, args.candidate, replay=args.action == "replay", half_gt=args.half_gt)[
            "status"
        ]
    )


if __name__ == "__main__":
    main()
