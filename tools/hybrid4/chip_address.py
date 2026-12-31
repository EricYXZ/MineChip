"""Exercise all directed ROM address changes on isolated physical arrays.

Each immutable image uses the signed socket's exact address and data pitch.
The local origin is translated, the CPU is not present, and no Java claim is
made. The GT model sees only actual devices between physical address and
recovered data contacts. Every trace can be replayed without the master ZIP.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path
from random import Random

from minechip import flash
from rededa.pnr import hex_program, program_rom
from tools.weave3_micro.meter import digest, require

from . import chip_lab_board as boards, chip_transitions as wave, lab_io as io

FORMAT = "minechip/address-transition-suite-1"
PROFILE_FORMAT = "minechip/address-transition-suite-2"
IMAGES = ("boot", "random", "replacement")
ORDERS = ("forward", "reverse")
SEED = 42130503
BATCH = 128


def _closed_image(path):
    """A separate diagnostic input for designs whose historical die had no socket."""
    seal = io.read(path / "closure.json")
    sign = io.read(path / "signoff.json")
    proof = sign["program_rom"]
    socket = proof["socket"]
    shape = program_rom.Shape.pins(io.read(path / "program-rom.json"))
    require(
        seal["status"] == "CLOSED"
        and seal["signoff_sha256"] == digest(path / "signoff.json")
        and seal["top"] == sign["top"] == socket["top"]
        and proof["status"] == "PASS"
        and socket["status"] == "PROVED"
        and socket["address_bits"] == shape.address_bits
        and socket["free_instruction_bits"] == proof["width"] == shape.width
        and proof["depth"] == shape.depth
        and proof["all_masks_timing"]["contacts"] == shape.contacts
        and proof["program_sha256"]
        == socket["program_sha256"]
        == digest(path / "firmware/program.hex"),
        "not a CLOSED, fully quantified source socket",
    )


def _images(path, project, source, seed, replay, *, closed=False):
    verify = _closed_image if closed else boards.verify_anchor
    if not replay:
        verify(project)
        require(
            source.suffix.lower() in (".s", ".hex") and not source.is_symlink(),
            "expected assembly or a complete word image",
        )
        for key in ("closure.json", "signoff.json", "program-rom.json", "firmware/program.hex"):
            boards.copy(project, path, key)
        boards.copy(source.parent, path / "replacement", source.name)
    verify(path)
    sign = io.read(path / "signoff.json")
    for key in ("program-rom.json", "firmware/program.hex"):
        require(digest(path / key) == sign["bindings"][key], "changed signed array material")
    inputs = list((path / "replacement").iterdir())
    require(
        len(inputs) == 1 and inputs[0].is_file() and not inputs[0].is_symlink(),
        "ambiguous replacement programme",
    )
    pins = io.read(path / "program-rom.json")
    shape = program_rom.Shape.pins(pins)
    require(
        shape.width >= 4 and shape.depth >= 2 and pins.get("direct") and pins.get("socket"),
        "need a resolved physical instruction array",
    )
    random = Random(seed)
    programs = dict(
        boot=shape.validate(
            [
                int(v, 16)
                for v in (path / "firmware/program.hex").read_text(encoding="ascii").splitlines()
            ]
        ),
        random=tuple(random.getrandbits(shape.width) for _ in range(shape.depth)),
        replacement=shape.validate(flash.socket_image(path, inputs[0])[0].words),
    )
    require(len(set(programs.values())) == len(IMAGES), "reused image")
    return pins, shape, programs


def _batch(section, walk, words, delay, start, end, reverse):
    # A batch beginning away from zero starts with a separate, unscored
    # transition to its required precondition. No model state is fabricated.
    path = walk[start : end + 1]
    warm = int(path[0] != 0)
    applied = ([0] + path) if warm else path
    traces, excess, status = wave._steps(
        section, applied, words, delay, reverse=reverse, reverse_fanout=reverse
    )
    main = traces[warm:]
    delta = excess[warm:]
    target = sum((words[a] ^ words[b]).bit_count() for a, b in zip(path, path[1:]))
    durations = [one[-1][0] if one else 0 for one in main]
    return dict(
        first=start,
        end=end,
        edges=end - start,
        source_address=path[0],
        final_address=path[-1],
        setup_transition=traces[0] if warm else [],
        observed=main,
        clean_output_edges=target,
        extra_edges=int(delta.sum()),
        extra_by_bit=delta.sum(axis=0).tolist(),
        bad_pairs=int((delta.sum(axis=1) != 0).sum()),
        latest_gt=max(durations),
        latest_sum_gt=sum(durations),
        physical_counts_including_setup=dict(sorted(status["counts"].items())),
        full_trace_sha256=status["trajectory_sha256"],
    )


def _array(folder, pins, shape, words, walk, reverse, replay, resume, profile=None):
    if not replay:
        folder.mkdir(parents=True, exist_ok=resume)
    tile = wave._tile(pins, words, balanced=True, profile=profile)
    info = tile["program_rom"]
    devices = {tuple(r[:3]): r[3] for r in tile["blocks"]}
    require(
        len(devices) == len(tile["blocks"]) and hex_program.decode(devices, info) == words,
        "received array failed physical readback",
    )
    section = wave._extract(tile)
    delays = wave._phases(info, section[3])
    chunks = {}
    total = bad = clean = extra = max_gt = gt_sum = 0
    by_bit = [0] * shape.width

    def pause():
        return folder.parents[2] / (folder.parents[1].name + ".pause")

    for start in range(0, len(walk) - 1, BATCH):
        end = min(start + BATCH, len(walk) - 1)
        f = folder / f"vectors-{start:05d}.json"
        if not replay and pause().exists():
            raise InterruptedError("paused before a fresh address batch")
        if resume and f.exists():
            part = io.read(f)
        else:
            part = io.freeze(f, _batch(section, walk, words, delays, start, end, reverse), replay)
        require(
            part["first"] == start
            and part["end"] == end
            and len(part["observed"]) == part["edges"] == end - start
            and part["source_address"] == walk[start]
            and part["final_address"] == walk[end],
            "missing or spliced directed transition",
        )
        chunks[f.name] = digest(f)
        total += part["edges"]
        clean += part["clean_output_edges"]
        bad += part["bad_pairs"]
        extra += part["extra_edges"]
        by_bit = [a + b for a, b in zip(by_bit, part["extra_by_bit"], strict=True)]
        max_gt = max(max_gt, part["latest_gt"])
        gt_sum += part["latest_sum_gt"]
        if end % (BATCH * 8) == 0 or end == len(walk) - 1:
            print(
                folder.parent.name,
                folder.name,
                end,
                "of",
                len(walk) - 1,
                "extra",
                extra,
                flush=True,
            )
    require(
        total == shape.depth**2
        and sum(by_bit) == extra
        and {f.name for f in folder.glob("vectors-*.json")} == chunks.keys(),
        "incomplete physical audit",
    )
    result = dict(
        pairs=total,
        clean_output_edges=clean,
        output_edges=clean + extra,
        extra_edges=extra,
        extra_by_bit=by_bit,
        bad_pairs=bad,
        latest_gt=max_gt,
        mean_latest_gt=gt_sum / total,
        array_sha256=io.sha(tile),
        array_blocks=len(devices) - len(info["inputs"]) - len(info["outputs"]),
        extracted_devices=len(section[2]),
        arrival_rt=list(delays),
        batches=chunks,
        status="PASS" if not extra else "REDESIGN",
    )
    path = folder / "result.json"
    return io.freeze(path, result, replay or (resume and path.exists()))


def _profile(header, requested):
    require(requested in (None, "balanced22"), "unknown requested ADC profile")
    if header is None:
        return requested
    if header.get("format") == FORMAT:
        require("profile" not in header and requested is None, "changed historical ADC profile")
        return None
    require(
        header.get("format") == PROFILE_FORMAT and header.get("profile") == "balanced22",
        "unbound ADC profile",
    )
    return header["profile"]


def run(
    folder,
    *,
    project=None,
    source=None,
    seed=SEED,
    replay=False,
    resume=False,
    profile=None,
    closed=False,
):
    folder = Path(folder)
    require(not (resume and replay), "choose one replay mode")
    saved = resume or replay
    original = io.read(folder / "header.json") if saved else None
    profile = _profile(original, profile)
    identity = (
        {"format": FORMAT} if profile is None else {"format": PROFILE_FORMAT, "profile": profile}
    )
    if saved:
        seed = original["seed"]
        archived = original.get("source_kind")
        require(
            archived in (None, "closed-candidate") and (not closed or archived),
            "different address input class",
        )
        closed = archived is not None
    else:
        project, source = Path(project), Path(source)
        folder.mkdir(parents=True, exist_ok=False)
    if closed:
        require(profile == "balanced22", "candidate input requires the explicit isolated profile")
        identity["source_kind"] = "closed-candidate"
    pins, shape, programs = _images(folder / "inputs", project, source, seed, saved, closed=closed)
    walk = wave._walk(shape.depth)
    header = dict(
        **identity,
        seed=seed,
        depth=shape.depth,
        width=shape.width,
        orders=list(ORDERS),
        batch_size=BATCH,
        inputs=boards.inventory(folder / "inputs"),
        walk=walk,
        hashes={k: sha256(shape.hex(v)).hexdigest() for k, v in programs.items()},
        mode="isolated-physical-ROM-GT",
        scored=False,
    )
    io.freeze(folder / "header.json", header, saved)
    results = {}
    for kind, words in programs.items():
        expected = sum((a ^ b).bit_count() for a in words for b in words)
        output = []
        for name in ORDERS:
            row = _array(
                folder / kind / name,
                pins,
                shape,
                words,
                walk,
                name == "reverse",
                replay,
                resume,
                profile=profile,
            )
            require(
                expected == row["clean_output_edges"], "incomplete address or expected-bit census"
            )
            output.append(row)
        for x in output:
            require(
                x["pairs"] == shape.depth**2 and x["output_edges"] == expected + x["extra_edges"],
                "dropped required edge",
            )
        results[kind] = dict(
            forward=output[0],
            reverse=output[1],
            same_trajectories=output[0] == output[1],
            full_transition_coverage=shape.depth**2,
            status="PASS"
            if output[0] == output[1] and output[0]["status"] == "PASS"
            else "REDESIGN",
        )
    require(
        {p.name for p in folder.iterdir() if p.is_dir()} == {"inputs", *IMAGES}
        and all({p.name for p in (folder / k).iterdir()} == set(ORDERS) for k in IMAGES),
        "unregistered image or order",
    )
    path = folder / "result.json"
    return io.freeze(
        path,
        dict(
            **identity,
            status="PASS" if all(x["status"] == "PASS" for x in results.values()) else "REDESIGN",
            header_sha256=digest(folder / "header.json"),
            images=results,
            ordered_transfers=shape.depth**2 * len(IMAGES) * len(ORDERS),
            scored=False,
        ),
        replay or (resume and path.exists()),
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "resume", "replay"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--project", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--profile", choices=("balanced22",))
    parser.add_argument(
        "--closed-input",
        action="store_true",
        help="use a separate CLOSED source socket for the isolated profile",
    )
    args = parser.parse_args(argv)
    if args.action == "run" and (not args.project or not args.source):
        parser.error("supply a historically signed --project and --source")
    result = run(
        args.folder,
        project=args.project,
        source=args.source,
        seed=args.seed,
        profile=args.profile,
        closed=args.closed_input,
        replay=args.action == "replay",
        resume=args.action == "resume",
    )
    print(result["status"], result["ordered_transfers"], "local transfers", flush=True)
    if result["status"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
