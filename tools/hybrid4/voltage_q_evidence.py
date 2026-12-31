"""Freeze and replay typed-Q proofs with the measured M2 save projections.

This checks the earlier CLOSED receipt and actual parked OutputSignals. It
does not claim to run a fresh game, measure throughput or certify a CPU.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
from pathlib import Path
import shutil

from rededa import redproof
from tools.weave3_micro.meter import digest, require

from . import cold, lab_io as io, mem_extract, mem_proof, mem_workload, meter
from . import voltage_q as vq


SEED = 1313
_FORMAT = "minechip/voltage-q-proof-1"
_PROOF_FILES = ("geometry.json", "pins.json", "summary.json", "redproof.json", "redproof.trace")


def _copy(source, target):
    require(
        source.is_file() and not source.is_symlink() and not target.exists(),
        "missing or redirected evidence",
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    require(digest(source) == digest(target), "incomplete evidence copy")


def _snapshot(source, save, dest):
    _copy(source / "selection.json", dest / "selection.json")
    for k in _PROOF_FILES:
        _copy(source / "proofs" / "B" / k, dest / "board" / k)
    for k in ("header.json", "result.json"):
        _copy(save / k, dest / "cold" / k)
    for i in range(4):
        for k in ("launch.json", "anvil.json"):
            _copy(save / f"stage{i}" / k, dest / "cold" / f"stage{i}" / k)


def _inventory(root):
    files = sorted(root.rglob("*"))
    require(not any(p.is_symlink() for p in files), "redirected study evidence")
    return {p.relative_to(root).as_posix(): digest(p) for p in files if p.is_file()}


def _recover(root):
    """Reject substitutions before examining state annotations or solver output."""
    folder = root / "board"
    selection = io.read(root / "selection.json")
    prior = io.read(folder / "summary.json")
    selected = selection["boards"]["B"]
    header = io.read(root / "cold/header.json")
    require(
        selected == header["board"]
        and selection["base"] == header["base"] == io.BASE
        and header["game"] == "Java 26.4"
        and selected["details"]["certificate_sha256"] == digest(folder / "summary.json")
        and prior["status"] == "PROVED"
        and prior["lvs"] == "PASS",
        "board does not match the selected cold geometry and certificate",
    )
    for k in _PROOF_FILES:
        if k != "summary.json":
            require(prior["hashes"][k] == digest(folder / k), "changed signed memory proof")
    board = mem_proof.load_board(folder)
    e = mem_extract.Extracted(board)
    require(
        prior["contacts_sha256"] == e.digest
        and selected["voxels_sha256"] == io.sha([[*p, s] for p, s in sorted(board.blocks.items())])
        and selected["pins_sha256"] == io.sha([board.inputs, board.outputs])
        and selected["blocks"] == len(board.blocks) == prior["blocks"],
        "unbound comparator or pin geometry",
    )
    gold, physical, bits = mem_proof.miter(e)
    original = redproof.replay(gold, physical, folder, timeout_ms=180_000)
    require(
        original["status"] == "PROVED"
        and original["checked_bits"] == bits == prior["checked_bits"]
        and original["physical_graph_sha256"] == prior["physical_graph_sha256"]
        and original["evidence_sha256"] == prior["evidence_sha256"],
        "stale M2 proof",
    )
    return board, e


def _cold(folder, board, e, sites):
    header = io.read(folder / "header.json")
    result = io.read(folder / "result.json")
    require(
        result["status"] == "CLOSED"
        and result["base"] == io.BASE
        and result["loads"] == 3
        and result["game"] == "Java 26.4"
        and result["header_sha256"] == digest(folder / "header.json"),
        "absent or altered cold evidence",
    )
    group = header["board"]["group"]
    require(group in {mem_workload.GROUP, mem_workload.JOINT_GROUP}, "unknown write aperture")
    stages = mem_workload.cold(e.width, e.reads, joint=group == mem_workload.JOINT_GROUP)
    rows = []
    previous = None
    for n, (expected, take) in enumerate(zip(stages, result["rounds"], strict=True)):
        stage = folder / f"stage{n}"
        launch = io.read(stage / "launch.json")
        require(
            take["stage"] == n
            and take["status"] == "PASS"
            and take["clean"]
            and take["reload"] == bool(n)
            and take["commands_placed"] == (0 if n else len(board.blocks))
            and take["hashes"]["anvil.json"] == digest(stage / "anvil.json")
            and take["hashes"]["launch.json"] == digest(stage / "launch.json")
            and take["take"] == launch["take"]
            and take["saved"] == launch["saved"]
            and launch["source"] == (previous["saved"] if previous else None)
            and not take["pending_block_or_fluid_ticks"],
            "unmatched save or repeated installation",
        )
        initial = expected[0]
        before, prior = e.image(initial.drive, initial.held, initial.words)
        require(
            cold.state_hash(before, prior) == take["initial_image_sha256"]
            and (not previous or previous["final_image_sha256"] == take["initial_image_sha256"]),
            "changed comparator or lock across restart",
        )
        observed, levels = cold._decode(io.read(stage / "anvil.json"), cold.extent(board.blocks))
        require(
            cold.state_hash(observed, levels)
            == launch["anvil_crosscheck"]
            == take["final_image_sha256"],
            "unbound comparator projection",
        )
        final = expected[-1]
        states, expected_levels = e.image(final.drive, final.held, final.words)
        meter.check_image(observed, states, "saved material")
        meter.check_image(levels, expected_levels, "saved comparator")
        raw = [levels[s.comparator] for s in sites]
        bits = vq.decode(sites, levels)
        require(
            bits == vq.raw_bits(e, final.words)
            and all(set(raw[j :: e.lanes]) == set(range(16)) for j in range(e.lanes)),
            "parked physical Q has wrong value or incomplete nibble coverage",
        )
        rows.append(
            dict(
                stage=n,
                anvil_sha256=digest(stage / "anvil.json"),
                image_sha256=take["final_image_sha256"],
                comparators=len(levels),
                samples=raw,
                bits="".join(map(str, bits)),
                words=final.words,
            )
        )
        previous = take
    require(
        len(rows) == len({r["image_sha256"] for r in rows}) == 4,
        "incomplete or identical save snapshots",
    )
    require(
        all(len({r["samples"][i] for r in rows}) == len(rows) for i in range(len(sites))),
        "one or more Q sites did not retain four distinct physical levels",
    )
    return rows


def _proof(base, name, bundle, *, cache, replay, negative=False):
    gold, physical, bits = bundle
    d = base / name
    if not replay:
        d.mkdir()
    for filename, payload in (("reference.json", asdict(gold)), ("physical.json", physical)):
        io.freeze(d / filename, payload, replay)
    if not replay:
        if cache is not None:
            for k in ("reference.json", "physical.json"):
                require(io.read(cache / name / k) == io.read(d / k), "foreign candidate proof")
            for k in ("redproof.json", "redproof.trace"):
                _copy(cache / name / k, d / k)
        else:
            redproof.prove(gold, physical, d, timeout_ms=360_000, lemmas=True)
    result = redproof.replay(gold, physical, d, timeout_ms=180_000)
    require(
        result["status"] == ("COUNTEREXAMPLE" if negative else "PROVED")
        and result["checked_bits"] == bits
        and result["state_bits"] == len(gold.state)
        and result["scope"] == ("single_clock_induction" if gold.state else "combinational")
        and result["symbolic_variables"] == len(gold.state) + len(gold.inputs)
        and result["undef_sources"] == 0,
        "wrong proof outcome, open bit or missing state",
    )
    audit = {
        k: result[k]
        for k in (
            "status",
            "checked_bits",
            "state_bits",
            "output_bits",
            "distinct_goals",
            "symbolic_variables",
            "resolution_steps",
            "physical_graph_sha256",
            "reference_sha256",
            "miter_sha256",
            "evidence_sha256",
        )
    }
    if negative:
        witness = result["counterexample"]
        vector = [witness["state"][k] for k in gold.state]
        levels = [
            sum(v << i for i, v in enumerate(vector[j : j + 4])) for j in range(0, len(vector), 4)
        ]
        require(
            any(0 < x < 15 for x in levels) and witness["mismatches"],
            "powered projection did not fail on an intermediate amplitude",
        )
        audit.update(counterexample=levels)
    return dict(**audit, hashes=io.hashes(d))


def _controls(e, sites):
    from dataclasses import replace

    first = sites[0]
    rejected = []
    for name, mutated in (
        ("repeat", (*sites[:-1], sites[0])),
        ("missing", sites[:-1]),
        ("other_ring", (replace(first, comparator=sites[1].comparator), *sites[1:])),
        ("endian", (replace(first, bit_slots=first.bit_slots[::-1]), *sites[1:])),
        ("feedback", (replace(first, feedback=e.cells[0, 0].write), *sites[1:])),
        ("solid", (replace(first, comparator=e.cells[0, 0].junction), *sites[1:])),
    ):
        try:
            vq.manifest(e, mutated)
        except ValueError as exc:
            rejected.append(dict(case=name, reason=io.public(exc)))
        else:
            raise ValueError("accepted altered voltage binding")
    return rejected


def run(folder, *, source=None, save=None, cache=None, replay=False, split_adc=True):
    """No external sources on replay. Cache imports only rechecked native proofs."""
    folder = Path(folder)
    root = folder / "inputs"
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    try:
        if not replay:
            _snapshot(Path(source), Path(save), root)
        else:
            split_adc = io.read(folder / "header.json")["split_adc"]
        require(type(split_adc) is bool, "invalid ADC partition")
        io.freeze(
            folder / "header.json",
            dict(format=_FORMAT, seed=SEED, files=_inventory(root), split_adc=split_adc),
            replay,
        )
        board, e = _recover(root)
        sites = vq.extract(e)
        io.freeze(folder / "sites.json", vq.manifest(e, sites), replay)
        io.freeze(folder / "levels.json", vq.exercise(e, sites), replay)
        io.freeze(folder / "anvil.json", _cold(root / "cold", board, e, sites), replay)
        io.freeze(folder / "tamper.json", _controls(e, sites), replay)
        proofs = {}
        for name, seed in (("natural", None), ("renamed", SEED)):
            proofs[name] = _proof(
                folder,
                name,
                vq.miter(e, sites, seed=seed, split_adc=split_adc),
                replay=replay,
                cache=Path(cache) if cache is not None else None,
            )
            if split_adc:
                proofs[name + "_adc"] = _proof(
                    folder, name + "_adc", vq.converter(e, seed=seed), replay=replay, cache=None
                )
        for name, bad in (("encoding", False), ("powered", True)):
            proofs[name] = _proof(
                folder,
                name,
                vq.encoding_miter(e, sites, powered=bad),
                replay=replay,
                cache=None,
                negative=bad,
            )
        n, r = proofs["natural"], proofs["renamed"]
        total = n["checked_bits"] + proofs.get("natural_adc", {}).get("checked_bits", 0)
        require(
            total
            == r["checked_bits"] + proofs.get("renamed_adc", {}).get("checked_bits", 0)
            == 2 * e.depth * e.width + 4 * len(e.outputs) + 4 * len(mem_proof._points(e, adc=True)),
            "missing physical array or converter goals",
        )
        require(
            n["state_bits"] == r["state_bits"] == 4 * len(sites) + len(e.locks)
            and n["checked_bits"] == r["checked_bits"]
            and n["physical_graph_sha256"] != r["physical_graph_sha256"]
            and n["reference_sha256"] != r["reference_sha256"],
            "renamed proof missing or no longer equivalent",
        )
        result = dict(
            format=_FORMAT,
            status="PROVED",
            scored=False,
            admission="DEFER",
            scope="settled M2 register transition and passive encoding",
            source_contacts_sha256=e.digest,
            sites=len(sites),
            q_bits=4 * len(sites),
            receiver_bits=len(e.locks),
            added_blocks=0,
            checked_bits=total,
            split_adc=split_adc,
            model_levels_per_site=16,
            saved_samples_per_site=4,
            saved_distinct_levels_per_site=4,
            saved_levels_per_lane_each_round=16,
            prior_saves=4,
            prior_reloads=3,
            passive_q_output_bits=4 * len(sites),
            additional_physical_adc=0,
            existing_read_adc=e.reads * e.lanes,
            proofs=proofs,
            hashes={
                k: digest(folder / k)
                for k in ("header.json", "levels.json", "sites.json", "anvil.json", "tamper.json")
            },
        )
        return io.freeze(folder / "result.json", result, replay)
    except Exception as exc:
        if not replay:
            io.freeze(
                folder / "failure.json",
                dict(error=type(exc).__name__, message=io.public(exc), hashes=_inventory(folder)),
                False,
            )
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "replay"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--source", type=Path, help="selected M2 memory experiment folder")
    parser.add_argument("--save", type=Path, help="earlier CLOSED B cold-chain evidence")
    parser.add_argument("--cache", type=Path, help="prior native natural and renamed proofs")
    parser.add_argument(
        "--whole", action="store_true", help="solve coupled ADC goals in one query set"
    )
    args = parser.parse_args()
    if args.action == "run" and not (args.source and args.save):
        parser.error("run requires --source and --save")
    if args.action == "replay" and any((args.source, args.save, args.cache, args.whole)):
        parser.error("replay takes only a self-contained study folder")
    result = run(
        args.folder,
        source=args.source,
        save=args.save,
        cache=args.cache,
        replay=args.action == "replay",
        split_adc=not args.whole,
    )
    print(result["status"], result["sites"], result["checked_bits"])


if __name__ == "__main__":
    main()
