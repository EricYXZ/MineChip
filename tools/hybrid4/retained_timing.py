"""Setup and hold requirements for the isolated four-bit asynchronous macro.

A positive edge is measured at the actual CLK pin. The dispatch origin for
connecting to a larger tree is the first opening of the local write mask.
The phase before the old Q is lost is tested separately from the write
aperture. No output-settling estimate is used to shorten a storage hold.
"""

from __future__ import annotations

from pathlib import Path
import argparse

from tools.weave3_micro.meter import digest, require

from . import lab_io as io
from . import mem_extract, retained_lvs, retained_ring


def _control_meetings(e, root, qualifier, clk, other):
    """Find every location where the clock can physically mask this qualifier."""
    todo = [root]
    visited = set()
    meetings = set()
    while todo:
        p = todo.pop()
        if p in visited:
            continue
        visited.add(p)
        require(e.eq[p][0] in ("torch", "max", "repeater"), "non-unate word control path")
        for q in e.deps[p]:
            if q not in other:
                continue
            if q in clk:
                todo.append(q)
                continue
            require(
                e.eq[p][0] == "max" and e.eq[p][3] == 0 and p in clk,
                "qualifier bypasses a clock-dominated conductor",
            )
            meetings.add(p)
    require(meetings, f"unqualified address or enable contact {qualifier}")
    return meetings


def _precharge_samples(e):
    """Clock-low and all possible write qualifiers. Data cannot enter the mask."""
    cases = []
    for addr in range(8):
        for enabled in (0, 1):
            pins = [0] * 4 + [(addr >> i) & 1 for i in range(3)] + [0] * 3 + [enabled, 0]
            cases.append(e.levels(pins, [0] * 8))
    return cases


def bounds(e, *, width_rt=4, setup_rt=1, hold_rt=3):
    """Report the last safe pin setup and first safe change, in integer RT.

    The caller must deliver a settled input by latest_setup_rt and leave
    it unchanged through earliest_change_rt. For each logical input the
    limiting setup and hold rows may be different.
    """
    require(
        width_rt == 4
        and type(width_rt) is int
        and all(type(x) is int and x >= 1 for x in (setup_rt, hold_rt)),
        "expected a four-RT pulse and positive setup/hold budgets",
    )
    cut = {p: (op, e.deps[p], arg, d) for p, (op, _, arg, d) in e.eq.items()}
    paths = {p: mem_extract._phase_distance(cut, e.order, p) for p in e.inputs}
    cmin, cmax = paths[e.clock]
    idle = _precharge_samples(e)
    rows = []
    constrained = {}
    storage = []
    for index, cell in enumerate(e.cells):
        data, wgate = e.eq[cell.write][1]
        fgate = e.eq[cell.feedback][1][1]
        require(
            (cmin[wgate], cmin[fgate], cmax[fgate], cmax[wgate])
            == (e.open_rt, e.inhibit_rt, e.inhibit_rt, e.close_rt),
            "inconsistent nominal window",
        )
        (sample,) = e.eq[cell.retained][1]
        require(
            e.eq[sample][0] == "compare" and sample in cell.loop and sample not in storage,
            "no unique physical comparator to sample on the retained path",
        )
        storage.append(sample)
        launch, late = mem_extract._phase_distance(cut, e.order, cell.junction)
        require(all(p in launch for p in e.outputs), "dead storage bit in asynchronous output")
        row = dict(
            row=index,
            q=cell.junction,
            comparator=sample,
            q_to_output_rt=[[launch[p], late[p]] for p in e.outputs],
            requirements=[],
        )
        for pin in (*e.data, *e.wa, e.we):
            pmin, pmax = paths[pin]
            if pin in e.data:
                at = [(data, e.open_rt, e.close_rt)]
            else:
                first = _control_meetings(e, wgate, pin, cmin, pmin)
                second = _control_meetings(e, fgate, pin, cmin, pmin)
                require(first == second, "uncoordinated write and retention qualifications")
                at = []
                for node in sorted(first):
                    require(
                        cmin[node] == cmax[node] and all(v[node] == 15 for v in idle),
                        "clock-low phase does not quiesce the first contact",
                    )
                    at.append((node, cmin[node], cmax[node]))
            for point, begin, end in at:
                # Derive input constraints at the meeting of the two cones,
                # before they share the final local branch or pulse shaping.
                begin -= e.open_rt
                end += width_rt - e.open_rt
                setup = begin - setup_rt - pmax[point]
                hold = end + hold_rt - pmin[point]
                entry = dict(
                    pin=pin,
                    site=point,
                    opening_rt=begin,
                    closing_rt=end,
                    input_path_rt=[pmin[point], pmax[point]],
                    latest_setup_rt=setup,
                    earliest_change_rt=hold,
                )
                row["requirements"].append(entry)
                constrained.setdefault(pin, []).append((index, entry))
        rows.append(row)
    inputs = []
    for pin, checks in constrained.items():
        setup_row, latest = min(checks, key=lambda pair: pair[1]["latest_setup_rt"])
        hold_row, first = max(checks, key=lambda pair: pair[1]["earliest_change_rt"])
        inputs.append(
            dict(
                pin=pin,
                index=e.inputs.index(pin),
                role="data" if pin in e.data else "address" if pin in e.wa else "enable",
                latest_setup_rt=latest["latest_setup_rt"],
                setup_row=setup_row,
                earliest_change_rt=first["earliest_change_rt"],
                hold_row=hold_row,
            )
        )
    read_arrival = [[paths[q][1][p] for p in e.outputs] for q in e.ra]
    return dict(
        format="minechip/retained-timing-1",
        scope="necessary-static-interface-budgets",
        pulse_rt=width_rt,
        setup_guard_rt=setup_rt,
        hold_guard_rt=hold_rt,
        open_relative_to_clk_rt=e.open_rt,
        close_relative_to_open_rt=width_rt + e.close_rt - e.open_rt,
        latest_setup_relative_to_open_rt=min(x["latest_setup_rt"] for x in inputs),
        earliest_change_relative_to_open_rt=max(x["earliest_change_rt"] for x in inputs),
        inputs=inputs,
        rows=rows,
        address_to_outputs_rt=read_arrival,
    )


def run(folder, record, *, replay=False):
    folder, record = Path(folder), Path(record)
    summary = io.read(folder / "summary.json")
    require(
        summary["format"] == "minechip/retained-array-diagnostic-1"
        and summary["status"] == "MODEL_CANDIDATE"
        and digest(folder / "voxels.json") == summary["sha256"]["voxels.json"],
        "unqualified or changed array diagnostic",
    )
    e = retained_lvs.Array(retained_ring.restore(io.read(folder / "voxels.json")))
    io.freeze(folder / "extraction.json", e.describe(), True)
    receipt = dict(source_sha256=digest(folder / "summary.json"), **bounds(e))
    return io.freeze(record, receipt, replay)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("record", type=Path)
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    result = run(args.folder, args.record, replay=args.replay)
    print(result["inputs"])
