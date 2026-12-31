"""Generate or replay the isolated physical address-capture screen."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from random import Random

from rededa.pnr import near_bank, near_bank_lvs

from . import address_capture as topology
from . import address_capture_events as events
from . import address_capture_inspect as physical
from . import address_capture_proof as proof
from . import short_bank, short_bank_proof, short_bank_study, short_bank_wave
from .bank_guard_study import _file, _json
from .short_bank_proof import check
from .short_bank_replay import _inventory, _read


def _faults(folder, master, trial, pair, contract, limits, report, replay):
    """Remove one true lock, skew a sink, and release every bit too soon."""
    attacks = {}
    _, side = report["address_locks"][0]

    def try_inspect(label, body, q, required):
        try:
            physical.inspect(master, body, pair, contract, limits)
        except ValueError as err:
            check(required in str(err), "mutation was rejected for an unrelated reason")
            attacks[label] = dict(
                position=q, old=trial.blocks[q], replacement=body.blocks.get(q), reason=str(err),
            )
        else:
            raise ValueError("physical mutation was accepted: " + label)

    deleted = deepcopy(trial)
    del deleted.blocks[side]
    try_inspect("missing_lock", deleted, side, "unlocked or displaced address bit")
    negative = proof.prove(folder / "missing", physical._raw(deleted), pair, contract, report,
                           replay=replay, expected="COUNTEREXAMPLE")
    displaced = deepcopy(trial)
    displaced.blocks[side] = trial.blocks[side].replace("delay=1", "delay=2")
    try_inspect("one_late_sink", displaced, side, "skew")
    # Select a real four-RT repeater private to the longer branch.
    e = physical._raw(trial)
    join = tuple(report["join"])
    root, = (p for p, key in e.inputs.items() if key == e.clock)
    arms = []
    for q in e.pin(join):
        path = []
        while q != root:
            path.append(q)
            q, = e.pin(q)
        arms.append(path)
    small, large = sorted(arms, key=lambda nodes: sum(e.delay[q] for q in nodes))
    location = next(q for q in large if q not in small and e.delay[q] == 4)
    early = deepcopy(trial)
    early.blocks[location] = trial.blocks[location].replace("delay=4", "delay=1")
    try_inspect("one_early_arm", early, location, "while transparent")
    return dict(mutations=attacks, negative=negative)


def run(projection, folder, *, samples=64, seed=0x53424B, test_half_rt=None, replay=False):
    """Regenerate all gate-level captures including adverse and reverse-order cases."""
    folder = Path(folder)
    check(1 <= samples <= 256, "invalid challenge count")
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    binding = _file(folder / "projection.json", projection, replay)
    limits = topology.bounds(projection)
    half = limits["half_rt"]
    if test_half_rt is not None:
        check(type(test_half_rt) is int and 0 < test_half_rt <= half,
              "the additional clock test must not be slower than the original")
    rows, width = tuple(projection["rows"]), projection["width"]
    check(projection["groups"] == 1 and 8 <= len(rows) <= 32 and 8 <= width <= 64,
          "unexpected memory address geometry")
    baseline = near_bank.make(rows, width, south_read=True)
    source = near_bank_lvs._probe(baseline)
    contract = short_bank_proof.boundary(baseline, source)
    master = short_bank.make(rows, width, shared=True, share_data=True)
    pair = near_bank_lvs._probe(master)
    trial = topology.build(master, limits)
    e, details = physical.inspect(master, trial, pair, contract, limits)
    raw = dict(blocks=[[*q, v] for q, v in sorted(trial.blocks.items())],
               inputs=trial.inputs, outputs=trial.outputs, registers=trial.registers, clock=trial.clock)
    result = dict(
        format="minechip/address-hold-screen-1", status="SCREENED", verdict="DEFER",
        scope="Standalone read entrance. Installed feedback, service timing and Java remain untested.",
        samples=samples, seed=seed, test_half_rt=test_half_rt,
        projection_sha256=binding, electrodes_sha256=_file(folder / "electrodes.json", raw, replay),
        source_bounds=limits, baseline=short_bank_proof.metrics(baseline, source),
        unguarded=short_bank_proof.metrics(master, pair), blocks=len(trial.blocks),
        size=trial.size, timing=details, trials={},
    )
    result["proof"] = proof.prove(folder / "valid", e, pair, contract, details, replay=replay)
    result["faults"] = _faults(folder, master, trial, pair, contract, limits, details, replay)
    rng = Random(seed)
    tests = {
        "archived": projection["observations"],
        "independent": ["".join(str(rng.getrandbits(1)) for _ in projection["sources"])
                        for _ in range(samples)],
    }
    reduced = None
    if test_half_rt is not None:
        narrowed = dict(limits, half_rt=test_half_rt)
        reduced = physical.inspect(master, trial, pair, contract, narrowed)
        result["shorter_timing"] = reduced[1]
    for family, states in tests.items():
        writes = list(short_bank_study._stimuli(contract, len(states), seed))
        for release in ("first", "last"):
            for reverse in (False, True):
                wave = short_bank_wave.wave(projection, states, release=release, reverse=reverse)
                tag = family + "-" + release + ("-reverse" if reverse else "-forward")
                item = dict(
                    address_sha256=_file(folder / f"{tag}.json", wave, replay),
                    writes_sha256=sha256(_json(writes)).hexdigest(),
                    source_extra=wave["extra"], source_edges=wave["transitions"],
                )
                item["native"] = events.run(
                    baseline, source, contract, wave, writes, limits, reverse=reverse,
                )
                item["unlocked"] = events.run(
                    master, pair, contract, wave, writes, limits, reverse=reverse,
                )
                item["captured"] = events.run(
                    master, pair, contract, wave, writes, limits, guarded=(e, details), reverse=reverse,
                )
                kinds = ["native", "unlocked", "captured"]
                if reduced:
                    item["shorter"] = events.run(
                        master, pair, contract, wave, writes, narrowed, guarded=reduced, reverse=reverse,
                    )
                    kinds.append("shorter")
                if family == "archived" and release == "first":
                    item["long_step"] = events.run(
                        master, pair, contract, wave, writes, limits, guarded=(e, details),
                        reverse=reverse, high_rt=half*2,
                    )
                    kinds.append("long_step")
                check(len({(item[k]["write_opens"], item[k]["final_memory_sha256"])
                           for k in kinds}) == 1, "capture disturbed a physical write")
                check(not any(sum(item[k]["extra_edges"].values()) for k in kinds[2:]),
                      "capture allowed an excess transition at an internal or public endpoint")
                result["trials"][tag] = item
                if not replay:
                    print("checked", tag, item["captured"]["modeled_calls_per_edge"], flush=True)
    check(any(t["source_extra"] for t in result["trials"].values())
          and any(t["unlocked"]["extra_edges"]["output"] for t in result["trials"].values()),
          "the chosen projection never exercised a known read failure")
    _file(folder / "summary.json", result, replay)
    return result


def replay(path, *, expected_sha256=None):
    """Resolve the archived projection and check all signed evidence without a CPU build."""
    path = Path(path)
    root = path if path.is_dir() else path.parent
    check(path == root or path.name == "summary.json", "not an address hold archive")
    files = _inventory(root)
    digest = sha256(_json(files)).hexdigest()
    check(expected_sha256 is None or expected_sha256 == digest, "changed hold evidence")
    manifest = _read(root / "summary.json")
    projection = _read(root / "projection.json")
    check(manifest["format"] == "minechip/address-hold-screen-1"
          and manifest["projection_sha256"] == files["projection.json"],
          "contract does not match physical source data")
    result = run(projection, root, samples=manifest["samples"], seed=manifest["seed"],
                 test_half_rt=manifest["test_half_rt"], replay=True)
    check(files == _inventory(root), "capture replay changed evidence")
    return dict(
        status="REPLAYED", verdict=result["verdict"], evidence_sha256=digest,
        report_sha256=files["summary.json"], files=len(files), trial_count=len(result["trials"]),
        checked_bits=result["proof"]["checked_bits"], state_bits=result["proof"]["state_bits"],
        negative=result["faults"]["negative"]["status"], output_rt=max(result["timing"]["output_rt"]),
        extra_edges=sum(sum(t["captured"]["extra_edges"].values()) for t in result["trials"].values()),
    )


def main(argv=None):
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--projection", type=Path)
    p.add_argument("--test-half-rt", type=int)
    args = p.parse_args(argv)
    if args.projection is None:
        print(json.dumps(replay(args.folder), indent=2))
    else:
        r = run(_read(args.projection), args.folder, test_half_rt=args.test_half_rt)
        print(json.dumps({k: r[k] for k in ("status", "verdict", "proof", "timing")}, indent=2))


if __name__ == "__main__":
    main()
