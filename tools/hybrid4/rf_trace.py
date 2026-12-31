"""Count actual per-row sense permissions, independently of the sampled output lamps."""

from __future__ import annotations
from hashlib import sha256
from pathlib import Path

from rededa.export import anvil
from tools.weave3_micro.meter import _csv, digest, require

from . import lab_io as io, mem_workload as wl, meter
from .mem_extract import Extracted


def _inhibited(e, port, row, drive):
    if hasattr(e, "barrels"):
        return int(drive[: e.aw][::-1], 2) != row
    a = e.width + (port + 1) * e.aw
    return (drive[-3] == "1" and port in e.read_inhibited) or int(
        drive[a : a + e.aw][::-1], 2
    ) != row


def check(board, folder):
    """Rebuild transitions for each mask repeater from the signed full-device watches."""
    folder = Path(folder)
    spec = io.read(folder / "header.json")
    if any(raw.partition("[")[0] == "barrel" for raw in board.blocks.values()):
        from . import flash_protocol as flash
        from .rom_extract import Extracted as Socket

        e = Socket(board)
        monitors = {e.eq[e.probes["read", r, j]][1][1]: (0, r, j) for r, j in e.barrels.values()}
        stages = [
            [v[0] for v in plan.vectors] for plan in flash.chains(e.width, *flash.programs(e.width))
        ]
    else:
        e = Extracted(board)
        monitors = {
            e.eq[e.probes["read", p, r, j]][1][1]: (p, r, j)
            for p in range(e.reads)
            for r, j in e.cells
        }
        phases = wl.cold(e.width, e.reads, joint=spec["board"]["group"] == wl.JOINT_GROUP)
        stages = [[f.drive for f in stage] for stage in phases]
    require(len(monitors) == e.depth * e.reads * e.lanes, "shared sense contacts")
    watches = list(dict.fromkeys([*board.outputs, *sorted(board.blocks)]))
    targets = {"W" + str(i): q for i, q in enumerate(watches) if q in monitors}
    row = io.read(folder / "result.json")
    require(row["status"] == "CLOSED" and row["loads"] == 3, "missing closed RF evidence")
    reports = []
    for s, (frames, record) in enumerate(zip(stages, row["rounds"], strict=True)):
        path = folder / f"stage{s}" / "events.csv"
        require(
            digest(path) == record["hashes"]["events.csv"] and record["stage"] == s,
            "read gate watch stream altered",
        )
        required = set()
        drives = set()
        for i, (prev, f) in enumerate(zip(frames, frames[1:]), 1):
            for q, (p, r, _) in monitors.items():
                if _inhibited(e, p, r, prev) != _inhibited(e, p, r, f):
                    required.add((i, q))
        expected = len(required)
        count = wrong = 0
        first = None
        proof = sha256()
        for ev in _csv(path):
            i = int(ev["vector"])
            if i < 0:
                continue
            require(i < len(frames), "watch outside registered stimulus")
            if ev["kind"] == "DRIVE":
                require(i not in drives and ev["detail"] == frames[i], "changed RF controls")
                drives.add(i)
            if ev["kind"] not in targets:
                continue
            q, state = meter.parse(ev["detail"])
            kind, values = anvil._parse(state)
            require(
                q == targets[ev["kind"]] and kind == "repeater" and values["locked"] == "false",
                "foreign or spuriously locked read control",
            )
            p, r, j = monitors[q]
            powered = values["powered"] == "true"
            proof.update(f"{i},{ev['tick']},{p},{r},{j},{int(powered)}\n".encode("ascii"))
            count += 1
            if (i, q) not in required or powered != _inhibited(e, p, r, frames[i]):
                wrong += 1
                if first is None:
                    first = dict(phase=i, port=p, row=r, lane=j, observed=powered, coordinate=q)
            else:
                required.remove((i, q))
        require(len(drives) == len(frames), "missing drive in sense trace")
        reports.append(
            dict(
                stage=s,
                expected=expected,
                observed=count,
                unexpected=wrong,
                missing=len(required),
                first_unexpected=first,
                sha256=proof.hexdigest(),
            )
        )
    clean = all(not r["unexpected"] and not r["missing"] for r in reports)
    return dict(
        status="PASS" if clean else "FAIL",
        contacts_sha256=e.digest,
        terminals=len(monitors),
        stages=reports,
    )
