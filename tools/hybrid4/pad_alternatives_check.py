"""Static package comparison and optional independently signed reproduction.

Every trial retains its offers and original material, including rejected
layouts. A lower static cost does not establish an in-game performance win.
Only an explicitly requested project build creates a new signed archive.
"""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import nullcontext
import gzip
from hashlib import sha256
import json
from pathlib import Path

from rededa.pnr import io_package
from rededa.pnr.io_package_route import _material, chunk
from rededa.synth import package_flow
from rededa.verify import closure, hybrid_package
from tools.weave3_micro.meter import require

from . import lab_io as io, pad_alternatives as alt

PROFILES = {
    "short": dict(exits=True, controls=False, sparse=False),
    "lever": dict(exits=False, controls=True, sparse=False),
    "joint": dict(exits=True, controls=True, sparse=False),
    "open": dict(exits=True, controls=True, sparse=True),
    "lever-open": dict(exits=False, controls=True, sparse=True, display_safe=True),
    "guarded": dict(exits=True, controls=False, sparse=False, guard=True, display_safe=True),
    "guarded-open": dict(exits=True, controls=True, sparse=True, guard=True, display_safe=True),
}


def _archive(path, material, replay):
    data = json.dumps(material, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()
    if replay:
        require(gzip.decompress(path.read_bytes()) == data, "different archived placement")
    else:
        with path.open("xb") as stream, gzip.GzipFile(
            fileobj=stream, mode="wb", filename="", mtime=0
        ) as handle:
            handle.write(data)
    return sha256(data).hexdigest()


def _terminals(layout, cells, dx=0, dz=0):
    pins = {}
    for item in layout["pads"]:
        p = tuple(item["contact"])
        key = item["kind"], item["name"]
        require(key not in pins and p in cells, "missing or aliased terminal")
        pins[key] = (_material(cells[p]), (p[0] - dx, p[1], p[2] - dz))
    return pins


def _materials(layout):
    cells = {tuple(row[:3]): row[3] for row in layout["blocks"]}
    require(len(cells) == len(layout["blocks"]), "duplicate physical coordinate")
    return cells


def _active(raw):
    return sum(alt._active(v) for v in raw)


def inspect(bare, board):
    """Screen both physical graphs, every terminal load, frame and signed ROM aperture."""
    require(io_package.restore(board) == bare, "non-reversible assembly")
    proof = hybrid_package.audit(bare, board)
    require(proof["status"] == "PASS", "failed physical package audit")
    original, cells = _materials(bare), _materials(board)
    info = board["io_package"]
    dx, _, dz = info.get("phase", {}).get("offset", [0, 0, 0])
    before = _terminals(bare, original)
    after = _terminals(board, cells, dx, dz)
    require(before.keys() == after.keys(), "interface set changed")
    require(all(before[k][0] == after[k][0] for k in before), "output or switch material changed")
    require(len({p[1] for _, p in after.values()}) == 1, "non-coplanar package")
    earlier = {chunk(p) for p in original}
    current = {chunk(p) for p in cells}
    frame = set(map(tuple, info["frame"]))
    require(current <= earlier, "additional loaded chunk")
    require({chunk(p) for p in cells.keys() - frame} == current, "passive frame needs a chunk")
    require(len(frame) == info["frame_blocks"] and len(cells) - len(frame) == info["functional_blocks"],
            "incorrect actual frame or device count")
    tallies = Counter(_material(v) for v in cells.values())
    paths = proof["paths"]
    outputs = [p for p in paths if p["kind"] == "output"]
    devices = sum(alt._crossing(p, raw) for p, raw in cells.items())
    return dict(
        status="PHYSICAL_PASS", audit=proof, blocks=len(cells), frame=len(frame),
        actual_chunks=len(current), volume=info["finished"]["volume"],
        active=_active(cells.values()), crossings=devices,
        extra_active=_active(cells.values()) - _active(original.values()),
        output_delta_rt=sum(p["delta_rt"] for p in outputs),
        control_delta_rt=sum(p["delta_rt"] for p in paths if p["kind"] != "output"),
        max_output_delta_rt=max((p["delta_rt"] for p in outputs), default=0),
        output_faces=dict(sorted(Counter(
            p["facing"] for p in board["pads"] if p["kind"] == "output"
        ).items())),
        kept=sum(p["mode"] == "keep" for p in info["routes"] if p["kind"] == "output"),
        delay_rt=proof["packaged_delay_rt"], comparators=tallies["comparator"],
        material=dict(sorted(tallies.items())), geometry=io_package._hash(
            sorted([x, y, z, raw] for (x, y, z), raw in cells.items())
        ),
    )


def compare(base, candidate):
    """Report static changes only. A positive delta means more physical cost."""
    fields = (
        "actual_chunks", "active", "output_delta_rt", "control_delta_rt", "delay_rt",
        "max_output_delta_rt", "crossings", "comparators", "blocks", "frame", "volume",
    )
    diff = {key: candidate[key] - base[key] for key in fields}
    limits = ("actual_chunks", "active", "delay_rt", "max_output_delta_rt", "comparators", "volume")
    if candidate["geometry"] == base["geometry"]:
        result = "IDENTICAL"
    elif any(diff[k] > 0 for k in limits):
        result = "TRADEOFF"
    elif any(diff[k] < 0 for k in fields if k != "frame"):
        result = "STATIC_REDUCTION"
    else:
        result = "NO_REDUCTION"
    return dict(status=result, delta=diff)


def _installation(layout):
    from rededa.export import showcase
    from rededa.verify.evidence_audit import required_chunks

    tickets = {chunk(row) for row in layout["blocks"]}
    if "display" in layout:
        design = showcase.design(layout)
        require(design["stats"] == layout["display"], "display geometry differs from declaration")
        tickets.update(required_chunks(design["commands"]))
    return tickets


def _run_one(bare, path, name, replay, budget):
    if not replay:
        path.mkdir()
    params = None if name == "reference" else dict(PROFILES[name], budget=budget)
    log = []
    result = dict(profile=name, settings=params)
    try:
        with (nullcontext(log) if params is None else alt.policy(**params)) as log:
            board = io_package.package(bare)
        result["artifact"] = _archive(path / "layout.json.gz", board, replay)
        result.update(inspect(bare, board))
        if params and params.get("display_safe"):
            before, after = _installation(bare), _installation(board)
            require(after <= before, "complete placement would add a forced chunk")
            result["installation"] = dict(before=len(before), after=len(after))
    except (ValueError, AssertionError, KeyError, RuntimeError) as error:
        if replay and not (path / "audit.json").exists():
            raise
        result.update(status="REJECT", kind=type(error).__name__, reason=str(error))
    finally:
        io.freeze(path / "offers.json", log, replay)
    io.freeze(path / "audit.json", result, replay)
    return result


def run(source, dest, *, profiles=("short", "joint", "open"), replay=False,
        project=False, budget=4096):
    """Never edit the bare project. Freeze each failure even if no package survives."""
    source, dest = Path(source).resolve(), Path(dest).resolve()
    require(not source.is_relative_to(dest) and not dest.is_relative_to(source),
            "overlapping experiment and signed project")
    require(profiles and len(set(profiles)) == len(profiles) and set(profiles) <= PROFILES.keys(),
            "ambiguous package trial list")
    if not replay:
        dest.mkdir(parents=True, exist_ok=False)
    signed = package_flow._parent(source)
    bare = io.read(source / "layout.json")
    version = io.read(dest / "settings.json")["format"] if replay else "minechip/pad-alternatives-2"
    require(version in ("minechip/pad-alternatives-1", "minechip/pad-alternatives-2"),
            "unknown comparison archive")
    recipe = dict(
        format=version, profiles=profiles, budget=budget, project=project,
        layout=signed["bindings"]["layout.json"], original=closure.digest(source / "signoff.json"),
        bare_sha256=io_package._hash(bare),
    )
    io.freeze(dest / "settings.json", recipe, replay)
    ref = _run_one(bare, dest / "reference", "reference", replay, budget)
    report = dict(status="SCREEN", java="NOT_RUN", reference=ref["status"], choices={})
    scores = []
    for name in profiles:
        candidate = _run_one(bare, dest / name, name, replay, budget)
        entry = dict(status=candidate["status"])
        if "REJECT" not in (candidate["status"], ref["status"]):
            entry = compare(ref, candidate)
            if version == "minechip/pad-alternatives-2" or PROFILES[name].get("guard"):
                limit = {(p["kind"], p["name"]): p["delta_rt"] for p in ref["audit"]["paths"]}
                changes = [p["delta_rt"] - limit[p["kind"], p["name"]]
                           for p in candidate["audit"]["paths"]]
                entry["later_terminals"] = sum(v > 0 for v in changes)
                entry["earlier_terminals"] = sum(v < 0 for v in changes)
                if entry["later_terminals"]:
                    entry["status"] = "TRADEOFF"
            if version == "minechip/pad-alternatives-2" and entry["status"] == "STATIC_REDUCTION":
                delta = entry["delta"]
                if delta["blocks"] == delta["frame"] and not any(
                    value for key, value in delta.items() if key not in ("blocks", "frame")
                ):
                    entry["status"] = "FRAME_ONLY"
            if entry["status"] == "STATIC_REDUCTION":
                score = tuple(candidate[k] for k in (
                    "actual_chunks", "active", "output_delta_rt", "delay_rt", "control_delta_rt",
                    "crossings", "blocks",
                ))
                scores.append((score, name))
        report["choices"][name] = entry
    require(io_package._hash(bare) == recipe["bare_sha256"], "trial mutated the original")
    if scores:
        _, name = min(scores)
        report["selected"] = name
        if project:
            output = dest / "project"
            if replay:
                contract = package_flow.verify(output)
            else:
                with alt.policy(**dict(PROFILES[name], budget=budget)):
                    package_flow.build(source, output)
                contract = io.read(output / "signoff.json")
            archived = json.loads(gzip.decompress((dest / name / "layout.json.gz").read_bytes()))
            require(archived == io.read(output / "layout.json"), "different signed geometry")
            report["signed"] = dict(
                graph=contract["physical_graph_sha256"],
                evidence=closure.digest(output / "signoff.json"),
                formal=contract["formal"]["status"],
            )
    require(package_flow._parent(source) == signed, "source changed during package screen")
    io.freeze(dest / "result.json", report, replay)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--profiles", nargs="+", choices=tuple(PROFILES),
                        default=["short", "joint", "open"])
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--project", action="store_true")
    parser.add_argument("--budget", type=int, default=4096)
    print(json.dumps(run(**vars(parser.parse_args(argv))), sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
