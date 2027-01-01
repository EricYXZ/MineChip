"""Freeze isolated measured arrays and replay every internal electrical obligation.

The public result is an electrical proof only. A signed proof is not a
claim that arbitrary command timings are safe, or a Java timing admission.
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

from tools.weave3_micro.meter import digest, require
from tools.weave3_micro.model import Fixture

from . import array_obligations_binary as binary, array_obligations_voltage as voltage
from . import byte_lab_board, byte_rf_ports, lab_io as io
from .short_bank_replay import _inventory

FORMAT = "minechip/array-obligations-1"


def _items(d):
    return sorted(d.items(), key=lambda row: repr(row[0]))


def _geometry(board):
    f = board.fixture
    data = dict(
        format=FORMAT, side=board.side, width=board.width, depth=board.depth,
        inputs=board.inputs, outputs=board.outputs, sockets=board.sockets, drivers=board.drivers,
        material=sorted(board.blocks.items()), samples=_items(board.q),
        timed=board.probes, electrodes=_items(board.electrodes), late=f.late,
        period_gt=f.period_gt, group=f.group, details=f.details,
    )
    if board.side == "A":
        m = board.master
        data.update(
            ports=list(m.inputs.items()), terminals=list(m.outputs.items()), clock=m.clock,
            registers=list(m.registers.items()), codes=list(m.spec.rows),
            groups=m.spec.groups, address_bits=m.spec.addr_bits,
        )
    else:
        data["pulse"] = board.clocked.pulse
        data["apertures"] = [
            (e.open_rt, e.inhibit_rt, e.close_rt) for e in board.channels
        ]
        if hasattr(board, "bank"):
            data.update(spec=asdict(board.spec), bare=sorted(board.bank.b.items()),
                        taps=_items(board.bank.taps), raw_pins=board.bank.inputs)
        else:
            data.update(bare=sorted(board.raw.blocks.items()), taps=_items(board.raw.probes),
                        lane_taps=[_items(row) for row in board.raw.lane_probes],
                        raw_pins=board.raw.inputs)
    return data


def _tuple(item):
    if isinstance(item, list):
        return tuple(_tuple(v) for v in item)
    if isinstance(item, dict):
        return {name: _tuple(v) for name, v in item.items()}
    return item


def _table(items):
    values = {_tuple(k): _tuple(v) for k, v in items}
    require(len(values) == len(items), "duplicate physical contact or diagnostic label")
    return values


def load_board(folder):
    """Recreate only the declared ports, contacts and physical material. No generator runs."""
    data = io.read(Path(folder) / "geometry.json")
    require(data["format"] == FORMAT, "unknown physical array snapshot")
    b = SimpleNamespace(side=data["side"], width=data["width"], depth=data["depth"],
                        blocks=_table(data["material"]), q=_table(data["samples"]),
                        electrodes=_table(data["electrodes"]), probes=list(map(tuple, data["timed"])))
    for role in ("inputs", "outputs", "sockets", "drivers"):
        setattr(b, role, list(map(tuple, data[role])))
    b.fixture = Fixture(b.blocks, b.inputs, b.outputs, [], data["period_gt"], data["details"],
                        group=data["group"], late=list(map(tuple, data["late"])))
    loads, inlets = set(b.outputs), set(b.inputs)
    core = {p: raw for p, raw in b.blocks.items() if p not in loads}
    if b.side == "A":
        spec = SimpleNamespace(width=b.width, rows=tuple(data["codes"]),
                               addr_bits=data["address_bits"], groups=data["groups"])
        b.master = SimpleNamespace(
            spec=spec, clock=data["clock"], inputs=_table(data["ports"]),
            outputs=_table(data["terminals"]), registers=_table(data["registers"]),
            blocks={p: s for p, s in core.items() if p not in inlets},
        )
    else:
        b.clocked = SimpleNamespace(blocks=core, pulse=tuple(data["pulse"]),
                                    inputs=b.inputs, outputs=b.sockets)
        b.channels = [SimpleNamespace(open_rt=a, inhibit_rt=m, close_rt=c)
                      for a, m, c in data["apertures"]]
        if "spec" in data:
            b.spec = byte_rf_ports.Specification(**_tuple(data["spec"]))
            b.bank = SimpleNamespace(b=_table(data["bare"]), inputs=list(map(tuple, data["raw_pins"])),
                                     outputs=b.sockets, taps=_table(data["taps"]))
        else:
            b.raw = SimpleNamespace(width=b.width, depth=b.depth, reads=1, blocks=_table(data["bare"]),
                                    inputs=list(map(tuple, data["raw_pins"])), outputs=b.sockets,
                                    probes=_table(data["taps"]),
                                    lane_probes=[_table(row) for row in data["lane_taps"]])
    return b


def _terminals(board):
    f = board.fixture
    require(board.side in ("A", "B") and board.width == 32 and board.depth in (8, 31)
            and f.blocks == board.blocks and f.inputs == board.inputs and f.outputs == board.outputs
            and set(f.late) <= board.blocks.keys() and len(f.late) == len(set(f.late))
            and len(set(board.outputs)) == len(board.outputs) == board.width,
            "incorrect material, launch sequence or word interface")
    loads = set(board.outputs)
    require(all(board.blocks[p] == "redstone_lamp" for p in loads), "missing matching lamp load")
    core = {p: s for p, s in board.blocks.items() if p not in loads}
    step = (0, 0, 1) if board.side == "A" else (-1, 0, 0)
    require(byte_lab_board._lamps(core, board.sockets, step) == list(board.outputs)
            and [(x-step[0], y, z-step[2]) for x, y, z in board.sockets] == list(board.drivers),
            "asymmetric or substituted electrical output")
    return core


def _qualify(board, folder, replay, negative):
    core = _terminals(board)
    io.freeze(folder / "geometry.json", _geometry(board), replay)
    if board.side == "A":
        view, eq, raw, pulse, clock, timing = binary.extract(board, core)
        gates, windows = binary.windows(view, eq, pulse, timing["leading_rt"])
        codes, groups = tuple(view.master.spec.rows), view.master.spec.groups
        jobs = [(view, eq, raw, pulse)]
        build = binary.build
    else:
        lanes, clock, timing = voltage.extract(board, core)
        gates, windows = voltage.windows(board, lanes, timing["leading_rt"])
        codes = lanes[0].codes
        groups = len({s.pins[-2] for s in lanes})
        jobs = [(lane,) for lane in lanes]
        build = voltage.build
    n = len(codes)
    require(len(set(codes)) == n == board.depth and groups == (4 if n == 8 else 1)
            and set(codes) == (set(range(8)) if n == 8 else set(range(1, 32))),
            "wrong byte strobes or silently allocated absent word")
    contacts = dict(clock=timing, windows=windows, paths=[])
    proofs = dict(clock=clock.prove(folder / "clock", replay),
                  windows=gates.prove(folder / "windows", replay))
    observed = set()
    for i, args in enumerate(jobs):
        witness, paths = build(*args)
        label = f"slice-{i:02d}"
        proofs[label] = witness.prove(folder / label, replay)
        contacts["paths"].append(paths)
        observed.update(witness.sites)
    require(set(board.probes) <= observed and set(board.electrodes.values()) <= observed
            and set(board.drivers) <= observed, "a measured probe is missing from the miter")
    io.freeze(folder / "bindings.json", contacts, replay)
    free = sum(p["free_state_bits"] for p in proofs.values())
    require(free == board.depth * board.width, "incomplete arbitrary Q coverage")
    failure = None
    if negative:
        failed, _ = build(*jobs[0], fault=True)
        failure = failed.counterexample(folder / "masked-fault", replay)
    files = _inventory(folder)
    files.pop("summary.json", None)
    return io.freeze(folder / "summary.json", dict(
        format=FORMAT, status="PROVED", lvs="PASS", side=board.side, depth=board.depth,
        width=board.width, groups=groups, codes=codes, free_state_bits=free,
        checked_bits=sum(p["checked_bits"] for p in proofs.values()), proofs=proofs,
        layout_sha256=io.sha(sorted(board.blocks.items())), fixture_sha256=io.sha(io.identity(board.fixture)),
        geometry_sha256=digest(folder / "geometry.json"), contact_sha256=digest(folder / "bindings.json"),
        files_sha256=io.sha(files), negative=failure,
        scope="arbitrary prior state, settled data and control, delayed command transport",
        physical_sites=len(observed | clock.sites), scored=False,
    ), replay)


def certify(board, folder, *, replay=False, negative=True):
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    try:
        return _qualify(board, folder, replay, negative)
    except Exception as exc:
        if not replay:
            io.freeze(folder / "failed.json", dict(
                status="FAILED", error=type(exc).__name__, reason=io.public(exc),
                files=_inventory(folder),
            ), False)
        raise


def verify_pair(a, b, folder, *, replay=False, negative=True):
    """Require two independently proved technologies with the same physical pin contract."""
    folder = Path(folder)
    require(a.side == "A" and b.side == "B" and a.width == b.width and a.depth == b.depth
            and len(a.inputs) == len(b.inputs) and a.fixture.period_gt == b.fixture.period_gt,
            "incompatible or reversed comparison boards")
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    sides = {s.side: certify(s, folder / s.side, replay=replay, negative=negative) for s in (a, b)}
    require(all(sides["A"][k] == sides["B"][k] for k in
                ("groups", "codes", "free_state_bits", "width", "depth")),
            "physical technologies implement different code or storage contracts")
    info = _inventory(folder)
    info.pop("result.json", None)
    return io.freeze(folder / "result.json", dict(
        format=FORMAT, status="PROVED", lvs="PASS", sides=sides, depth=a.depth, width=a.width,
        checked_bits=sum(row["checked_bits"] for row in sides.values()),
        free_state_bits=a.width*a.depth,
        contact_sha256=io.sha([row["contact_sha256"] for row in sides.values()]),
        files_sha256=io.sha(info), scored=False,
    ), replay)


def replay(folder, *, expected_sha256=None):
    """Regenerate both formal graphs from the archived voxels and verify every native trace."""
    folder = Path(folder)
    result = io.read(folder / "result.json")
    require(expected_sha256 is None or expected_sha256 == result["files_sha256"],
            "a different physical pair was selected")
    a, b = (load_board(folder / label) for label in "AB")
    return verify_pair(a, b, folder, replay=True, negative=result["sides"]["A"]["negative"] is not None)


def main(argv=None):
    """Replay an immutable pair without running a placer or game."""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--expected-sha256", required=True)
    args = parser.parse_args(argv)
    result = replay(args.folder, expected_sha256=args.expected_sha256)
    print(result["status"], result["files_sha256"])
    for side, data in result["sides"].items():
        negative = data["negative"]
        print(side, data["free_state_bits"], "free Q bits,", data["checked_bits"],
              "checked bit obligations,", "masked control",
              negative["status"] if negative else "not requested")


if __name__ == "__main__":
    main()
