"""Reconstruct an unsigned board's native proofs and the rejected clock crossing.

The reference, Boolean and voltage proofs can all hold while an independent
image reader rejects a side input. Reproducing that counterexample never
issues a signoff, publishes a world, or treats a prior checkpoint as cold.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from minechip import verify
from rededa.pnr import hex_program, near_rom
from rededa.verify import formal, hybrid_rom, lvs
from tools.weave3_micro.meter import digest, require

from . import lab_io as io


def fault(blocks, info):
    try:
        hex_program.decode(blocks, info)
    except ValueError as exc:
        match = re.fullmatch(
            r"side input on ROM clock feedthrough at \((-?\d+), (-?\d+), (-?\d+)\)", str(exc)
        )
        if not match:
            raise
        p = tuple(map(int, match.groups()))
        require(p in blocks, "clock diagnostic is not bound to an emitted block")
        x, y, z = p
        adjacent = []
        for dx, dz in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            q = x + dx, y, z + dz
            window = [(q[0], info["y"] + index, q[2]) for index in range(7)]
            kinds = [blocks.get(r, "").split("[")[0] for r in window]
            if set(kinds) == {"redstone_torch", "red_concrete"} and all(
                i != j for i, j in zip(kinds, kinds[1:])
            ):
                adjacent.append(dict(site=q, state=blocks.get(q), sequence=kinds))
        require(adjacent, "the offending side has no clock column")
        return dict(message=str(exc), point=p, state=blocks[p], adjacent=adjacent)
    raise ValueError("formerly rejected board no longer shows the clock failure")


def run(folder, source, *, replay=False):
    folder, source = Path(folder), Path(source)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    require(not (source / "signoff.json").exists() and not (source / "closure.json").exists(),
            "failure witness already has a signoff")
    layout = io.read(source / "layout.json")
    image = layout["program_rom"]
    require(io.read(source / "program-rom.json") == image and image["direct"] and image["hex"],
            "unexpected socket geometry")
    blocks = lvs.layout_blocks(layout)
    rejected = fault(blocks, image)
    print("REJECT", rejected["message"], flush=True)
    proof = io.read(source / "formal/equivalence.json")
    recipe = io.read(source / "recipe.json")
    require(recipe["top"] == proof["top"] == layout["top"] and proof["status"] == "PROVED"
            and proof["proof_engine"] == "redproof-native", "not an independently proved input")
    strength = hybrid_rom.certify(layout, source / "firmware/strength", blocks=blocks, replay=True)
    print("STRENGTH", strength["checked_bits"], "masks", strength["masks"], flush=True)
    actual = lvs.extract(layout, blocks)
    require(json.loads(json.dumps(actual.graph)) == io.read(source / "physical.json"),
            "physical graph was replaced")
    print("EXTRACTED", len(blocks), "blocks", flush=True)
    with TemporaryDirectory(prefix="w4-ref-") as temp:
        staged = verify._sources(source, recipe, proof, Path(temp))
        closed = formal.replay_redproof(
            source / "formal", actual.graph, proof, staged, parameters=recipe["parameters"],
            defines=recipe["defines"], timeout_ms=600000,
        )
    print("CLOSED PROOF", closed["checked_bits"], flush=True)
    _, socket = near_rom.verify(source, layout["top"], actual, image)
    print("OPEN PROOF", socket["checked_bits"], flush=True)
    require(closed["checked_bits"] == proof["state_bits"] + proof["output_bits"]
            and socket["checked_bits"] == closed["checked_bits"] + socket["address_bits"]
            and strength["masks"] == strength["selectors"] == strength["free_digits"]
            and strength["free_content_bits"] == 4 * strength["masks"],
            "incomplete rejected board coverage")
    result = dict(format="minechip/rejected-clock-1", status="REJECT", signed=False,
                  physical=digest(source / "layout.json"), board=proof["physical_graph_sha256"],
                  rtl=proof["rtl_sha256"], blocks=len(blocks), error=rejected,
                  proofs={"closed": closed["checked_bits"], "socket": socket["checked_bits"],
                          "strength": strength["checked_bits"]},
                  traces={key: digest(source / key / "redproof.trace")
                          for key in ("formal", "firmware/strength", "firmware/socket")})
    return io.freeze(folder / "result.json", result, replay)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("folder", type=Path)
    p.add_argument("--replay", action="store_true")
    options = p.parse_args(argv)
    print(run(options.folder, options.source, replay=options.replay))


if __name__ == "__main__":
    main()
