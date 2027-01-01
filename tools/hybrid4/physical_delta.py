"""Reconcile the three measured chips by material, wiring and electrical class.

The historical Boolean denominator is separate from the location census.
Emission roles describe where material was spent. They never classify
electrical operations, change an admission decision or select a layout.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path

from tools.weave3_micro.meter import digest, require
from . import chip_lab_board, joint_receipt, lab_io as io, mesh_rescue_budget


FORMAT = "minechip/hybrid-physical-delta-1"
COMPARISONS = ("reference", "packaging", "finished")


def _gap(physical, limit):
    """Minimum unary deletions with the rest of this exact census fixed."""
    total, relay = physical["nodes"], physical["forwarding"]
    require(type(total) is int and type(relay) is int and 0 <= relay < total
            and type(limit) is int and 0 < limit < 100, "bad forwarding count or threshold")
    kept = total - relay
    possible = kept * limit // (100 - limit)
    return dict(limit_percent=limit, fixed_nonforwarding=kept,
                max_forwarding=possible, remove_at_least=max(0, relay - possible))


def _census(observed):
    material = observed["census"]
    real = material["physical"]
    binary, strength = real["binary"], real["strength"]
    graph = material["expanded_graph"]
    require(material["format"] == "minechip/hybrid-census-1"
            and real["fraction"] == observed["forwarding_fraction"]
            and graph["fraction"] == observed["formal_fraction"]
            and graph["classes"] == observed["operations"]
            and real["nodes"] == binary["nodes"] + strength["nodes"]
            and real["forwarding"] == binary["forwarding"] + strength["forwarding"]
            and real["nodes"] + sum(material["outside_data_graph"].values()) == observed["blocks"]
            and Counter(real["materials"]) + Counter(material["outside_data_graph"])
            == Counter(material["materials"]), "mixed proof and physical denominators")
    for lane, keys in ((binary, ("BUF", "NOT")), (strength, ("BUF4",)),
                       (graph, ("BUF", "NOT")), (real, ("BUF", "NOT", "BUF4"))):
        groups = lane["classes"]
        require(all(type(v) is int and v > 0 for v in groups.values())
                and lane["nodes"] == sum(groups.values())
                and lane["forwarding"] == sum(groups.get(k, 0) for k in keys)
                and lane["fraction"] == (lane["forwarding"] / lane["nodes"] if lane["nodes"] else None),
                "electrical class count mismatch")
    require(Counter(binary["classes"]) + Counter(strength["classes"]) == Counter(real["classes"]),
            "overlapping or omitted voltage device")
    return dict(binary=binary, strength=strength, electrical=real, proof=graph,
                unary_only=[_gap(real, bound) for bound in (85, 80)])


def _classify(rows):
    """Totals over disjoint voxels. Labels below are fabrication annotations."""
    parts, used, chunks = defaultdict(Counter), set(), set()
    lo, hi = [None]*3, [None]*3
    for x, y, z, state, _, role in rows:
        where = x, y, z
        require(all(type(v) is int for v in where) and where not in used and
                isinstance(role, str) and role and isinstance(state, str) and state,
                "nonphysical coordinate, repeated voxel or missing role")
        used.add(where)
        for i, value in enumerate(where):
            if lo[i] is None or value < lo[i]:
                lo[i] = value
            if hi[i] is None or value > hi[i]:
                hi[i] = value
        kind = state.split("[", 1)[0].removeprefix("minecraft:")
        require(kind and kind != "air", "empty location counted as a device")
        parts[role][kind] += 1
        chunks.add((x // 16, z // 16))
    require(used, "empty chip")
    all_kinds = sum(parts.values(), Counter())
    return dict(blocks=len(used), occupied_chunks=len(chunks),
                size=[b-a+1 for a, b in zip(lo, hi, strict=True)],
                materials=dict(sorted(all_kinds.items())),
                roles={r: sum(p.values()) for r, p in sorted(parts.items())},
                allocation={r: dict(sorted(p.items())) for r, p in sorted(parts.items())})


def _chip(folder, board, label):
    files = {name: digest(folder / name) for name in
             ("signoff.json", "layout.json", "closure.json", "report.json")}
    seal = io.read(folder / "closure.json")
    sign = io.read(folder / "signoff.json")
    report = io.read(folder / "report.json")
    require(files["signoff.json"] == seal["signoff_sha256"] == board["signoff_sha256"]
            and files["layout.json"] == sign["bindings"]["layout.json"] == board["layout_sha256"]
            and board["closure_sha256"] == files["closure.json"]
            and board["archive_sha256"] == seal["archive_sha256"]
            and seal["loads"] == board["loads"] == 2 and seal["status"] == board["status"] == "CLOSED"
            and ("io_package" in sign) == (label == "package"), "unmatched physical input")
    if label == "base":
        chip_lab_board.verify_anchor(folder)
    census = _census(board)
    counts = _classify(mesh_rescue_budget.rows(folder / "layout.json"))
    require(counts["materials"] == board["census"]["materials"]
            and counts["blocks"] == board["blocks"] == report["blocks"]
            and counts["size"] == board["size"] == report["size"]
            and counts["occupied_chunks"] <= board["chunks"], "layout and measured census disagree")
    timing = report["cts"]
    guard = timing["guard_rt"]
    bounds = dict(feedback=timing["feedback_rt"] + guard, readout=timing["readout_rt"] + guard,
                  insertion=2 * (timing["insertion_rt"] + 6), minimum=36)
    constrained = max(bounds.values())
    require(4 * ((constrained + 1) // 2) == sign["timing"]["minimum_oscillator_gt"]
            == 4 * timing["min_half_rt"] <= board["period_gt"] == sign["timing"]["oscillator_gt"],
            "reconstructed guarded time does not match the measured chip")
    steps = {k: report["core"][k] for k in ("ingress_steps", "compute_steps", "gates")}
    caps = dict(feedback=350-guard, readout=350-guard, insertion=169)
    gap = {k: max(0, timing[k + "_rt"] - v) for k, v in caps.items()}
    return dict(**counts, **census, files=files, mesh=steps, period_gt=board["period_gt"],
                loaded_chunks=board["chunks"], timing={k: timing[k] for k in
                    ("feedback_rt", "readout_rt", "insertion_rt", "guard_rt", "min_half_rt")},
                required_reduction_rt=gap, limiting_paths=[k for k, v in bounds.items() if v == constrained],
                frame=sign.get("io_package", {}).get("frame_blocks", 0))


def _diff(old, new):
    """Keep negative counts. Counter subtraction would silently drop savings."""
    def change(a, b):
        return {k: b.get(k, 0) - a.get(k, 0) for k in sorted(set(a) | set(b))}

    total = new["blocks"] - old["blocks"]
    tables = {k: change(old[k], new[k]) for k in ("materials", "roles", "mesh", "timing")}
    require(sum(tables["materials"].values()) == total == sum(tables["roles"].values()),
            "material attribution lost a change")
    frame = new["frame"] - old["frame"]
    return dict(**tables, blocks=total, added_framework=frame, without_framework=total-frame,
                forwarders=new["electrical"]["forwarding"] - old["electrical"]["forwarding"],
                data_sites=new["electrical"]["nodes"] - old["electrical"]["nodes"])


def run(source, dest, *, replay=False):
    source, dest = Path(source), Path(dest)
    heads = {k: io.read(source / k / "header.json") for k in COMPARISONS}
    results = {k: io.read(source / k / "result.json") for k in COMPARISONS}
    for k in COMPARISONS:
        require(results[k]["header_sha256"] == digest(source / k / "header.json"),
                "meter and assembly header differ")
    joint_receipt._independent_runs(heads, results, full=True)
    roles = {"reference": ("base", "bare"), "packaging": ("bare", "package"),
             "finished": ("base", "package")}
    prepared, observed = {}, {}
    for tag, pair in roles.items():
        for side, name in zip("AB", pair, strict=True):
            board = heads[tag]["boards"][side]
            require(board == observed.setdefault(name, board), "inconsistent repeated assembly")
            if name not in prepared:
                prepared[name] = _chip(source / tag / side, board, name)
    require(len({x["rtl_sha256"] for x in observed.values()}) == 1 and
            len({x["image_sha256"] for x in observed.values()}) == 1,
            "physical delta needs one design and program")
    output = dict(format=FORMAT, status="SCREENED", base=io.BASE, scored=False,
                  input_sha256={k: digest(source / k / "result.json") for k in COMPARISONS},
                  chips=prepared, deltas={k: _diff(prepared[a], prepared[b])
                                          for k, (a, b) in roles.items()})
    if not replay:
        dest.mkdir(parents=True, exist_ok=False)
    return io.freeze(dest / "result.json", output, replay)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--replay", action="store_true")
    row = run(**vars(parser.parse_args(argv)))
    for label, item in row["chips"].items():
        print(label, item["blocks"], item["electrical"]["fraction"], item["unary_only"])
    for label, item in row["deltas"].items():
        print(label, item["blocks"], item["roles"])


if __name__ == "__main__":
    main()
