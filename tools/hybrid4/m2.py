"""M2 RAM and RF admission. Proofs and exact stimuli are sealed before a live trial."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import shutil

from tools.weave3_micro.meter import digest, require, _csv
from tools.weave3_micro.model import Fixture, check_pair

from . import binary_mem, lab, lab_io as io, m1, memory, mem_proof, mem_verify_faults
from . import mem_workload as wl, proof_strobe, cold as snapshots

RETRIES = 12
PROTOCOL = "minechip/m2-memory-1"


def _load(folder, key, dim, vectors, reprove):
    path = folder / "proofs" / key
    module = binary_mem if key == "A" else mem_proof
    src = binary_mem.load(path) if key == "A" else mem_proof.load_board(path)
    proof = io.read(path / "summary.json")
    require(
        proof["status"] == "PROVED"
        and proof["lvs"] == "PASS"
        and len(src.blocks) == proof["blocks"]
        and all(getattr(src, k) == proof[k] == dim[k] for k in ("depth", "width", "reads")),
        "wrong array or incomplete M2 certificate",
    )
    for name, value in proof["hashes"].items():
        require(digest(path / name) == value, f"altered {key} memory proof")
    if reprove:
        require(module.certify(src, path, replay=True) == proof, "M2 certificate drift")
    details = {
        k: proof[k]
        for k in (
            "depth",
            "width",
            "reads",
            "lvs",
            "status",
            "checked_bits",
            "delay_rt",
            "capture_rt",
            "physical_graph_sha256",
            "data_tracks",
        )
    }
    details["certificate_sha256"] = digest(path / "summary.json")
    fixture = Fixture(
        src.blocks,
        src.inputs,
        src.outputs,
        [p.pins for p in vectors],
        2 * max(proof["delay_rt"], proof["capture_rt"]) + 96,
        details,
        group=wl.JOINT_GROUP if dim.get("joint") else wl.GROUP,
        late=src.late,
    )
    taps, expect = module.probes(src)
    sampled = [expect(x.drive, x.held, x.words) for x in vectors]
    require(
        len(taps) == len(set(taps)) == 2 * len(src.outputs)
        and all(len(readout) == len(taps) for readout in sampled),
        "unequal memory probe coverage",
    )
    return fixture, src, module, taps, sampled


def _geometry(pair, dim):
    width, reads = dim["width"], dim["reads"]
    require(dim["depth"] == wl.DEPTH and reads in (1, 2) and width % 4 == 0, "unsupported frame")
    for k in "AB":
        raw = pair[k][1]
        fresh = (
            binary_mem.build(wl.DEPTH, width, reads)
            if k == "A"
            else memory.build(wl.DEPTH, width, reads, variant=dim["variant"])
        )
        require(
            all(
                getattr(raw, name) == getattr(fresh, name)
                for name in ("blocks", "inputs", "outputs", "late", "probes")
            ),
            "selected array did not regenerate",
        )
    a, b = check_pair(tuple(pair[k][0] for k in "AB"), wl.WARMUP + wl.SCORED + 1)
    require(
        a.details["data_tracks"] == width * (1 + reads)
        and b.details["data_tracks"] == width // 2
        and len(b.blocks) < len(a.blocks)
        and b.details["capture_rt"] <= a.details["capture_rt"],
        "failed M2 geometry screen",
    )
    return a, b


def _plan(folder, dim, *, replay=False, reprove=False):
    path = folder / "selection.json"
    width, reads = dim["width"], dim["reads"]
    joint = dim.get("joint", False)
    vectors = wl.timed(width, reads, joint=joint)
    stages = wl.cold(width, reads, joint=joint)
    pair = {k: _load(folder, k, dim, vectors, reprove) for k in "AB"}
    a, b = _geometry(pair, dim)
    spine = folder / "proofs" / "strobe"
    adc = folder / "proofs" / "adc"
    for p in (spine, adc):
        require((p / "summary.json").is_file(), "missing augmented endpoint certificate")
    if reprove:
        proof_strobe.certify(pair["B"][1], spine, replay=True)
        mem_verify_faults.adc_study(pair["B"][1], adc, replay=True, inject=False)
    main = io.read(folder / "proofs" / "B" / "summary.json")
    amp = io.read(adc / "summary.json")
    require(
        amp["original_sha256"] == main["contacts_sha256"]
        and amp["status"] == "PASS"
        and amp["proofs"][0]["result"] == "PROVED"
        and amp["proofs"][0]["checked_bits"] > main["checked_bits"]
        and main["storage_loops"] == wl.DEPTH * width // 4
        and main["min_handoff_rt"] > 0,
        "unbound or partial ADC/feedback proof",
    )
    when = io.read(path)["selected_utc"] if replay else datetime.now(timezone.utc).isoformat()
    spec = dict(
        format=PROTOCOL,
        base=io.BASE,
        dimensions=dim,
        selected_utc=when,
        boards={"A": io.identity(a), "B": io.identity(b)},
        spine_proof=digest(spine / "summary.json"),
        adc_proof=digest(adc / "summary.json"),
        vectors_sha256=io.sha(a.vectors),
        memory_sha256=io.sha([f.words for f in vectors]),
        cold_sha256=io.sha([[f.pins for f in v] for v in stages]),
        retention_sha256=io.sha([[f.words for f in v] for v in stages]),
        probe_sha256={k: io.sha(pair[k][3:]) for k in "AB"},
        coverage=wl.coverage(width, reads),
        warmup=wl.WARMUP,
        scored=wl.SCORED,
        phases=a.group,
        capture=a.group - 2,
        initial_plus_cold=4,
        loads=3,
        orders=list(lab.ORDERS),
        max_jitter="1/10",
        max_attempts=RETRIES,
        criteria=[
            "all_pairs_faster",
            "gain_above_observed_jitter",
            "fewer_blocks",
            "fewer_data_tracks",
            "fewer_calls",
            "faster_end_to_end",
            "capture_no_slower",
            "zero_glitches",
            "all_sixteen_levels_in_each_lane_each_save",
        ],
    )
    if joint:
        from . import binary_mem_joint, mem_ticks

        require(reads == 2, "joint deassertion requires RF")
        audit = folder / "proofs" / "release.json"
        if reprove:
            bounds = mem_ticks.joint_clearance(pair["B"][1])
            physical = mem_ticks.estimate(
                pair["B"][1], vectors, warmup=wl.WARMUP, sentinel=1, joint=True
            )
            control = binary_mem_joint.verify(pair["A"][1], vectors, warmup=wl.WARMUP, sentinel=1)
            require(
                bounds["contacts_sha256"] == main["contacts_sha256"]
                and physical["max_from_setup_rt"] < control["max_from_setup_rt"]
                and physical["mean_ticks"] < control["mean_ticks"],
                "failed release timing screen",
            )
            io.freeze(audit, dict(A=control, B=physical, margins=bounds), replay)
        spec["release_sha256"] = digest(audit)
    if dim["variant"] >= 8:
        from . import rf_balance

        route = folder / "proofs" / "read-controls.json"
        if reprove:
            check = rf_balance.audit(pair["B"][1])
            require(
                check["contacts_sha256"] == main["contacts_sha256"]
                and not check["integer"]["spurious_edges"]
                and not check["integer"]["missing_edges"]
                and all(p["max_adc_skew_rt"] == 0 for p in check["ports"]),
                "unbalanced read path or selection hazard",
            )
            io.freeze(route, check, replay)
        spec["read_control_proof"] = digest(route)
        spec["criteria"].append("exact_read_select_edges")
    io.freeze(path, spec, replay)
    return pair


def seal(folder, a, b, adc, strobe, variant, *, joint=False):
    folder.mkdir(parents=True, exist_ok=False)
    for k, p in (("A", a), ("B", b), ("adc", adc), ("strobe", strobe)):
        shutil.copytree(p, folder / "proofs" / k)
    cert = io.read(b / "summary.json")
    dim = {k: cert[k] for k in ("depth", "width", "reads")}
    if joint:
        dim["joint"] = True
    pair = _plan(folder, dict(**dim, variant=variant), reprove=True)
    for k, (fixture, _, _, pins, _) in pair.items():
        print(k, fixture.geometry, fixture.details, len(pins), "probes", flush=True)


def _cold(dest, row, replay=False):
    fixture, src, mod, _, _ = row
    stages = wl.cold(src.width, src.reads, joint=fixture.group == wl.JOINT_GROUP)
    image = mod.imager(src)
    return lab.cold(
        dest,
        fixture,
        None,
        [[f.pins for f in stage] for stage in stages],
        replay=replay,
        capture=fixture.group - 2,
        image_at=lambda s, i, _, d, h: image(d, h, stages[s][i].words),
    )


def retention(folder, src):
    """Read all Q return comparators from the save and the next process's first vector."""
    joint = io.read(folder / "header.json")["board"]["group"] == wl.JOINT_GROUP
    stages = wl.cold(src.width, src.reads, joint=joint)
    extract = mem_proof.Extracted(src)
    points = {k: v.feedback for k, v in extract.cells.items()}
    indices = {p: i for i, p in enumerate(extract.comparators)}
    require(len(set(points.values())) == src.depth * src.width // 4, "missing retained tap")
    records = []
    for s, stage in enumerate(stages):
        root = folder / f"stage{s}"
        _, levels = snapshots._decode(io.read(root / "anvil.json"), snapshots.extent(src.blocks))
        first = next(_csv(root / "samples.csv"))
        prior = stage[0].words
        final = stage[-1].words
        opening = first["cell_power_hex"]
        samples = []
        for j in range(extract.lanes):
            saved = [levels[points[r, j]] for r in range(src.depth)]
            loaded = [int(opening[indices[points[r, j]]], 16) for r in range(src.depth)]
            require(
                loaded == [v >> (4 * j) & 15 for v in prior]
                and saved == [v >> (4 * j) & 15 for v in final]
                and sorted(saved) == list(range(16)),
                "lost or substituted nibble on disk",
            )
            samples.append(dict(opening=loaded, saved=saved))
        records.append(dict(stage=s, lanes=samples))
    return records


def _select_edges(folder, src, path, *, replay):
    from . import rf_trace

    check = rf_trace.check(src, path)
    io.freeze(folder / "sense.json", check, replay)
    print(
        "read controls",
        check["terminals"],
        "terminals",
        [(r["observed"], r["unexpected"], r["missing"]) for r in check["stages"]],
        flush=True,
    )
    require(check["status"] == "PASS", "unexpected physical read-select edges")
    return digest(folder / "sense.json")


def _measure(folder, pair, replay):
    releases, after = m1.verify_cold(folder, pair, replay, cold_runner=_cold)
    src = pair["B"][1]
    path = folder / releases["B"]["name"]
    strobe = proof_strobe.audit_cold(src, path)
    levels = retention(path, src)
    selection = io.read(folder / "selection.json")
    sense = (
        _select_edges(folder, src, path, replay=True) if "read_control_proof" in selection else None
    )
    require(
        strobe["graph_sha256"]
        == io.read(folder / "proofs" / "strobe" / "summary.json")["graph_sha256"],
        "wrong strobe assembly",
    )
    a, b = pair.values()
    trial = lab.run(
        folder / "timing",
        (a[0], b[0]),
        wl.WARMUP,
        capture=a[0].group - 2,
        probes=(a[3], b[3]),
        expected=(a[4], b[4]),
        replay=replay,
        attempts=RETRIES,
    )
    require(after < datetime.fromisoformat(trial["first_utc"]), "timing before closure")
    worst = max(v["worst_jitter"] for v in trial["metrics"].values())
    tracks = {k: v[0].details["data_tracks"] for k, v in pair.items()}
    gates = dict(
        **trial["gates"],
        fewer_data_tracks=tracks["B"] < tracks["A"],
        gain_above_observed_jitter=trial["hz_gain"] > worst,
    )
    result = dict(
        base=io.BASE,
        selection=digest(folder / "selection.json"),
        tracks=tracks,
        strobe=strobe,
        retention=levels,
        releases=releases,
        gates=gates,
        timing=digest(folder / "timing" / "result.json"),
        metrics=trial["metrics"],
        hz_gain=trial["hz_gain"],
        calls_gain=trial["calls_gain"],
        pairs=trial["adjacent_hz_gains"],
        classification="PASS" if all(gates.values()) else "REDESIGN",
    )
    if sense is not None:
        result["read_controls_sha256"] = sense
        gates["exact_read_select_edges"] = True
    io.freeze(folder / "result.json", result, replay)
    print("M2", src.depth, src.width, src.reads, result["classification"], gates, flush=True)
    return result


def execute(folder, action, *, key=None):
    replay = action == "replay"
    spec = io.read(folder / "selection.json")
    require(spec["format"] == PROTOCOL, "wrong admission protocol")
    pair = _plan(folder, spec["dimensions"], replay=True, reprove=replay)
    if action in ("cold", "qualify"):
        for label in [key] if key else ["B", "A"]:
            done = sorted(folder.glob(f"cold-{label}-*"))
            for i, p in enumerate(done, 1):
                require(
                    p.name == f"cold-{label}-{i:03d}"
                    and (p / "result.json").is_file()
                    and (i == len(done) or io.read(p / "result.json")["status"] == "INVALID"),
                    "unexpected cold attempt or failed electrical test",
                )
            if done and io.read(done[-1] / "result.json")["status"] == "CLOSED":
                if label == "B" and "read_control_proof" in spec:
                    _select_edges(
                        folder, pair[label][1], done[-1], replay=(folder / "sense.json").exists()
                    )
                continue
            for i in range(len(done) + 1, RETRIES + 1):
                dest = folder / f"cold-{label}-{i:03d}"
                if _cold(dest, pair[label])["status"] == "CLOSED":
                    if label == "B" and "read_control_proof" in spec:
                        _select_edges(folder, pair[label][1], dest, replay=False)
                    break
            else:
                raise ValueError("no complete uncontaminated cold sequence")
        if action == "cold":
            return
    return _measure(folder, pair, replay)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("seal", "cold", "time", "qualify", "replay"))
    p.add_argument("folder", type=Path)
    p.add_argument("--board", choices=("A", "B"))
    p.add_argument("--variant", type=int, default=4)
    p.add_argument("--joint", action="store_true", help="use simultaneous WE and CLK release")
    for k in ("a", "b", "adc", "strobe"):
        p.add_argument("--" + k, type=Path)
    args = p.parse_args()
    if args.action == "seal":
        if not all((args.a, args.b, args.adc, args.strobe)):
            p.error("two independent proof trees, ADC and strobe required")
        return seal(
            args.folder, args.a, args.b, args.adc, args.strobe, args.variant, joint=args.joint
        )
    if args.board and args.action != "cold":
        p.error("select an individual board only for cold")
    result = execute(args.folder, args.action, key=args.board)
    if result is not None and result["classification"] != "PASS":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
