"""End-to-end qualification of a bidirectional, two-aperture strength bridge.

Every timing comparison follows a physical, blind, post-GT sweep of both
bridges. The timed JVMs omit the high-bandwidth diagnostic recorder.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
import shutil

from tools.weave3_micro.model import Fixture, check_pair
from tools.weave3_micro.meter import digest, require
from . import binary_bridge as binary, bridge, bridge_extract, bridge_proof, bridge_ticks
from . import bridge_trace as bt, bridge_verify_faults as faults, bridge_workload as wl
from . import lab, lab_io as io, m1, proof_strobe

RETRIES = 12
FORMAT = "minechip/m3-qualification-1"


@dataclass
class Candidate:
    fixture: Fixture
    source: object
    module: object
    pins: list
    samples: list
    trace: bt.Spec


def _cost_sections(src, cert, is_hex):
    """Use the recovered cut planes to separate route and end equipment."""
    if is_hex:
        parts = {k: list(v) for k, v in src.sections.items()}
    else:
        parts = {"binary_endpoints": sorted(src.blocks)}
    if cert["span"]:
        region = set()
        for start, end in cert["corridor_endpoints"]:
            d = tuple((v - u) // cert["span"] for u, v in zip(start, end, strict=True))
            require(sum(map(abs, d)) == 1, "diagonal data channel")
            for k in range(1, cert["span"] + 1):
                q = tuple(x + k * delta for x, delta in zip(start, d, strict=True))
                require(q not in region and q in src.blocks, "broken measurement region")
                region.add(q)
                if k % 2:
                    u = (q[0], q[1] - 1, q[2])
                    require(src.blocks[u] == "glass", "corrupt channel substrate")
                    region.add(u)
        require(len(region) == cert["corridor_blocks"], "incomplete route accounting")
        parts = {k: [q for q in v if q not in region] for k, v in parts.items()}
        parts["corridor"] = sorted(region)
    require(
        set(src.blocks) == {q for section in parts.values() for q in section},
        "unassigned functional region",
    )
    return {k: tuple(sorted(v)) for k, v in parts.items() if v}


def _read(folder, key, rows, verify):
    path = folder / "proofs" / key
    mod = binary if key == "A" else bridge_proof
    src = mod.load(path)
    meta = io.read(path / "summary.json")
    width = src.width
    require(
        meta["width"] == width == 32
        and meta["blocks"] == len(src.blocks)
        and meta["span"] == src.span
        and meta["lvs"] == "PASS"
        and meta["status"] == "PROVED"
        and meta["commit_locks"] == width * 2 + 1
        and meta["sample_locks"] == width * 2
        and meta["sample_skew_rt"] == meta["capture_skew_rt"] == 0,
        "unverified register bank",
    )
    for name, value in meta["hashes"].items():
        require(digest(path / name) == value, "changed bridge certificate")
    if verify:
        require(mod.certify(src, path, replay=True) == meta, "bridge proof drift")
    sections = _cost_sections(src, meta, key == "B")
    if key == "A":
        require(
            meta.get("mux") == "receiver"
            and meta["data_tracks"] == 2 * width
            and meta["control_tracks"] == 1,
            "unregistered sender or unused selector line",
        )
        fresh = binary.build(width, src.span, mux="receiver")
        front, back = binary.sample_locks(src), binary.commit_locks(src)
        buses = {}
    else:
        fresh = bridge.build(width, variant=src.variant, span=src.span)
        e = bridge_extract.Extracted(src)
        front, back = e.front, e.back
        buses = bridge_ticks.buses(e)
        require(
            meta["data_tracks"] == width // 2
            and _cost_sections(fresh, meta, True) == sections
            and e.digest == meta["contacts_sha256"],
            "changed physical transfer boundaries",
        )
    require(
        all(
            getattr(src, x) == getattr(fresh, x)
            for x in ("blocks", "inputs", "outputs", "probes", "late")
        ),
        "placement did not regenerate",
    )
    spec = bt.Spec(front, back, sections, buses)
    details = {
        k: meta[k]
        for k in (
            "width",
            "span",
            "status",
            "lvs",
            "physical_graph_sha256",
            "tracks",
            "data_tracks",
            "delay_rt",
            "setup_rt",
            "sample_rt",
            "capture_rt",
            "checked_bits",
            "corridor_rt",
            "corridor_blocks",
        )
    }
    details["certificate_sha256"] = digest(path / "summary.json")
    fixture = Fixture(
        src.blocks,
        src.inputs,
        src.outputs,
        [x.pins for x in rows],
        2 * meta["delay_rt"] + 128,
        details,
        group=wl.GROUP,
        late=src.late,
    )
    fixture.check(wl.WARMUP + wl.SCORED + 1)
    nodes, expect = mod.probes(src)
    require(list(nodes) == [*front, *back], "probe inventory must match all registered terminals")
    return Candidate(
        fixture, src, mod, list(nodes), [expect(f.drive, f.held, f.front) for f in rows], spec
    )


def _plan(folder, replay=False, verify=False):
    root = folder / "proofs"
    rows = wl.timed(32)
    pair = {key: _read(folder, key, rows, verify) for key in "AB"}
    a, b = check_pair(tuple(c.fixture for c in pair.values()), wl.WARMUP + wl.SCORED + 1)
    body = pair["B"].source
    require(
        a.details["span"] == b.details["span"] > 0
        and len(b.blocks) < len(a.blocks)
        and a.details["corridor_rt"] == b.details["corridor_rt"]
        and b.details["capture_rt"] <= a.details["capture_rt"]
        and b.details["sample_rt"] <= a.details["sample_rt"],
        "failed fixed-span screen",
    )
    if verify:
        proof_strobe.certify(body, root / "strobe", replay=True)
        faults.study(body, root / "faults", replay=True)
        for key, c in pair.items():
            model = (binary.estimate if key == "A" else bridge_ticks.estimate)(c.source, rows)
            io.freeze(root / (key + "-preview.json"), model, replay)
    times = [io.read(root / (k + "-preview.json")) for k in "AB"]
    require(
        all(m["cycles"] == wl.SCORED and m["status"] == "PASS" for m in times)
        and all(times[1][k] < times[0][k] for k in ("mean_ticks", "max_from_setup_rt")),
        "failed end-to-end screen",
    )
    negative = io.read(root / "faults" / "summary.json")
    require(
        negative["status"] == "PASS"
        and len(negative["cases"]) == 6
        and negative["original_sha256"] == times[1]["contacts_sha256"],
        "unrelated masked-cone trial",
    )
    observed = wl.observed(body.width)
    cold = wl.cold(body.width)
    path = folder / "selection.json"
    frozen = io.read(path)["selected_utc"] if replay else datetime.now(timezone.utc).isoformat()
    hdr = dict(
        format=FORMAT,
        base=io.BASE,
        selected_utc=frozen,
        width=body.width,
        span=body.span,
        variant=body.variant,
        boards={k: io.identity(c.fixture) for k, c in pair.items()},
        trace_sha256={k: io.sha(c.trace.identity()) for k, c in pair.items()},
        proofs={p: digest(root / p / "summary.json") for p in ("strobe", "faults", "A", "B")},
        models={k: digest(root / (k + "-preview.json")) for k in "AB"},
        vectors_sha256=io.sha(a.vectors),
        held_sha256=io.sha([s.front for s in rows]),
        cold_sha256=io.sha([[f.pins for f in stage] for stage in cold]),
        cold_registers_sha256=io.sha([[f.front for f in stage] for stage in cold]),
        observation_sha256=io.sha([(p.drive, p.held, p.front) for p in observed]),
        observations=len(observed) // wl.GROUP,
        transitions=wl.observed_coverage(body.width, observed),
        patterns=wl.coverage(body.width, wl.combinations(body.width)),
        equal_probes=len(pair["A"].pins),
        probes_sha256={k: io.sha([c.pins, c.samples]) for k, c in pair.items()},
        sample=wl.SAMPLE,
        commit=wl.CAPTURE,
        phases=wl.GROUP,
        warmup=wl.WARMUP,
        scored=wl.SCORED,
        initial_plus_cold=4,
        orders=list(lab.ORDERS),
        max_jitter="1/10",
        attempts=RETRIES,
        criteria=[
            "all_pairs_faster",
            "fewer_calls",
            "fewer_blocks",
            "faster_end_to_end",
            "both_apertures_no_slower",
            "zero_analog_register_and_lamp_glitches",
            "all_lane_combinations",
            "all_directed_level_transitions",
            "gain_above_observed_jitter",
        ],
    )
    io.freeze(path, hdr, replay)
    return pair


def seal(folder, a, b, strobe, negative=None):
    folder.mkdir(parents=True, exist_ok=False)
    for key, source in (("A", a), ("B", b), ("strobe", strobe)):
        shutil.copytree(source, folder / "proofs" / key)
    if negative:
        shutil.copytree(negative, folder / "proofs" / "faults")
    else:
        faults.study(bridge_proof.load(b), folder / "proofs" / "faults")
    pair = _plan(folder, verify=True)
    for key, c in pair.items():
        print(key, c.fixture.geometry, c.fixture.details, len(c.pins), "probes", flush=True)


def _cold(folder, c, replay=False):
    stages = wl.cold(c.source.width)
    image = c.module.imager(c.source)
    return lab.cold(
        folder,
        c.fixture,
        None,
        [[f.pins for f in stage] for stage in stages],
        capture=wl.CAPTURE,
        trace=c.trace,
        replay=replay,
        image_at=lambda s, i, _, d, h: image(d, h, stages[s][i].front),
    )


def _observe(path, c, replay=False):
    rows = wl.observed(c.source.width)
    fixture = replace(c.fixture, vectors=[f.pins for f in rows])
    image = c.module.imager(c.source)
    row = bt.observe(
        path, fixture, lambda _, i, b, d, h: image(d, h, rows[i].front), c.trace, replay=replay
    )
    r = row["bridge"]
    require(
        r["transfers"] == len(rows) // wl.GROUP
        and r["all_combinations"]
        and r["pair_selector_coverage"] == [512] * (c.source.width // 4)
        and set(r["boundary_levels"]) == set(c.trace.buses)
        and all(x == list(range(16)) for bus in r["boundary_levels"].values() for x in bus)
        and not r["extra_analog_edges"]
        and not r["extra_register_edges"]
        and not row["all_outside_capture_edges"]
        and not row["all_extra_edge_pairs"],
        "uncovered amplitude, spurious transition or wrong observation exposure",
    )
    require(
        r["delay"]["sample_data"]["max_rt"] == c.fixture.details["sample_rt"]
        and r["delay"]["commit_data"]["max_rt"] == c.fixture.details["capture_rt"],
        "modelled and observed physical apertures disagree",
    )
    print(
        path.name,
        row["status"],
        r["transfers"],
        "transfers",
        r["traced_gt"],
        "observed GT",
        r["register_edges"],
        "register edges",
        flush=True,
    )
    return row


def _attempts(folder, prefix, success, perform):
    done = sorted(folder.glob(prefix + "-*"))
    for i, path in enumerate(done, 1):
        require(
            path.name == f"{prefix}-{i:03d}" and (path / "result.json").is_file(),
            "stopped, missing or failed attempt",
        )
        if io.read(path / "result.json")["status"] == success:
            require(i == len(done), "reselection of a valid result")
            return
    for i in range(len(done) + 1, RETRIES + 1):
        if perform(folder / f"{prefix}-{i:03d}")["status"] == success:
            return
    raise ValueError("no clean observation within declared budget")


def _observations(folder, pair, after, replay):
    attempts = {}
    certified = {}
    ranges = []
    for k, c in pair.items():
        attempts[k] = []
        for i, dest in enumerate(sorted(folder.glob("observe-" + k + "-*")), 1):
            require(
                dest.name == f"observe-{k}-{i:03d}" and k not in certified and i <= RETRIES,
                "dropped or repeated observation",
            )
            report = _observe(dest, c, True) if replay else io.read(dest / "result.json")
            header = io.read(dest / "header.json")
            require(
                header["trace_sha256"] == io.sha(c.trace.identity())
                and report["header_sha256"] == digest(dest / "header.json")
                and report["scored"] is False,
                "unbound high-impact observation",
            )
            attempts[k].append(
                dict(name=dest.name, status=report["status"], sha256=digest(dest / "result.json"))
            )
            ranges.append((report["start_utc"], report["end_utc"]))
            if report["status"] == "PASS":
                require(
                    report["clean"] and report["bridge"]["all_combinations"],
                    "missing coverage or impure host",
                )
                certified[k] = report
            else:
                require(
                    report["status"] == "INVALID" and not report["clean"], "failed electrical trial"
                )
        require(k in certified, "missing observation")
    for start, stop in sorted(ranges):
        require(
            after < datetime.fromisoformat(start) < datetime.fromisoformat(stop),
            "unregistered, overlapping or premature observation",
        )
        after = datetime.fromisoformat(stop)
    return certified, attempts, after


def _cost(pair, observed, trial):
    sides = {}
    for k, c in pair.items():
        data = observed[k]["bridge"]
        sections = data["sections"]
        require(
            sum(sum(v["calls"]) for v in sections.values())
            == data["active_neighbor_calls"]
            == data["measured_neighbor_calls"],
            "cost regions lost calls",
        )
        sides[k] = dict(
            physical=c.fixture.details,
            blocks=len(c.fixture.blocks),
            observed=data,
            measured=trial["metrics"][k],
            scope="Region counts are receiving sites. Air and unmapped sites are unassigned.",
        )
    return dict(
        format="minechip/bridge-costs-1",
        base=io.BASE,
        observations_are_scored=False,
        comparison="receiver-mux vs packed dual corridor",
        span=pair["B"].source.span,
        width=pair["B"].source.width,
        sides=sides,
    )


def _measure(folder, pair, replay):
    releases, after = m1.verify_cold(folder, pair, replay, cold_runner=_cold)
    source = pair["B"].source
    wall = proof_strobe.audit_cold(source, folder / releases["B"]["name"])
    require(
        wall["graph_sha256"]
        == io.read(folder / "proofs" / "strobe" / "summary.json")["graph_sha256"]
        and len(wall["columns"]) == 3
        and wall["taps"] == source.width // 4 * 3,
        "mismatched control walls",
    )
    observed, attempts, after = _observations(folder, pair, after, replay)
    a, b = pair.values()
    trial = lab.run(
        folder / "timing",
        (a.fixture, b.fixture),
        wl.WARMUP,
        capture=wl.CAPTURE,
        probes=(a.pins, b.pins),
        expected=(a.samples, b.samples),
        replay=replay,
        attempts=RETRIES,
    )
    require(after < datetime.fromisoformat(trial["first_utc"]), "timing before qualification")
    model = _cost(pair, observed, trial)
    worst = max(r["worst_jitter"] for r in trial["metrics"].values())
    gates = dict(
        **trial["gates"],
        gain_above_observed_jitter=trial["hz_gain"] > worst,
        sample_no_slower=observed["B"]["bridge"]["delay"]["sample_data"]["max_rt"]
        <= observed["A"]["bridge"]["delay"]["sample_data"]["max_rt"],
        all_combinations=all(r["bridge"]["all_combinations"] for r in observed.values()),
        no_boundary_glitches=all(
            not r["bridge"][label]
            for r in observed.values()
            for label in ("extra_analog_edges", "extra_register_edges")
        ),
    )
    grade = "PASS" if all(gates.values()) else "REDESIGN"
    model.update(
        classification=grade,
        selection_sha256=digest(folder / "selection.json"),
        timing_sha256=digest(folder / "timing" / "result.json"),
    )
    io.freeze(folder / "costs.json", model, replay)
    result = dict(
        base=io.BASE,
        selection=model["selection_sha256"],
        timing=model["timing_sha256"],
        width=source.width,
        span=source.span,
        classification=grade,
        strobe=wall,
        releases=releases,
        observations=attempts,
        costs=digest(folder / "costs.json"),
        hz_gain=trial["hz_gain"],
        calls_gain=trial["calls_gain"],
        gates=gates,
        metrics=trial["metrics"],
        pairs=trial["adjacent_hz_gains"],
    )
    io.freeze(folder / "result.json", result, replay)
    print("M3", source.width, source.span, grade, gates, flush=True)
    return result


def execute(folder, action, key=None):
    replay = action == "replay"
    pair = _plan(folder, replay=replay or action != "seal", verify=replay)
    if action in ("cold", "qualify"):
        for label in [key] if key else ["B", "A"]:
            _attempts(folder, "cold-" + label, "CLOSED", lambda p: _cold(p, pair[label]))
        if action == "cold":
            return
    if action in ("observe", "qualify"):
        m1.verify_cold(folder, pair, cold_runner=_cold)
        for label in [key] if key else ["B", "A"]:
            _attempts(folder, "observe-" + label, "PASS", lambda p: _observe(p, pair[label]))
        if action == "observe":
            return
    return _measure(folder, pair, replay)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("seal", "cold", "observe", "time", "qualify", "replay"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--board", choices=("A", "B"))
    for key in ("a", "b", "strobe", "faults"):
        parser.add_argument("--" + key, type=Path)
    args = parser.parse_args()
    if args.action == "seal":
        if not all((args.a, args.b, args.strobe)):
            parser.error("two physical certificates and a strobe certificate required")
        return seal(args.folder, args.a, args.b, args.strobe, args.faults)
    if args.board and args.action not in ("cold", "observe"):
        parser.error("select an individual board only for cold or observe")
    result = execute(args.folder, args.action, args.board)
    if result is not None and result["classification"] != "PASS":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
