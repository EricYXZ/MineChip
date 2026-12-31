"""Cold metamorphic trials for the unchanged public compiler and physical package."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys

from minechip.paths import ROOT
from rededa.frontend import reference_rtl_parse as sv
from rededa.frontend.source_set import resolve
from tools.quiet_host import QuietHost, clean_record
from tools.weave3_identity import declared, permutation, rename
from tools.weave3_micro.meter import require
from . import lab_io as io


def _geometry(path):
    """Hash every XYZ, complete block state and the resulting interface planes."""
    layout = io.read(path / "layout.json")
    seal = io.read(path / "signoff.json")
    closure = io.read(path / "closure.json")
    report = io.read(path / "report.json")
    trial = io.read(path / "formal/equivalence.json")
    require(closure["status"] in ("LAYOUT_PROVED", "CLOSED") and
            closure["signoff_sha256"] == _digest(path / "signoff.json") and
            all(closure[k] == v for k, v in seal.items() if k != "bindings") and
            seal["lvs"] == seal["drc"] == seal["timing"]["status"] == "PASS" and
            seal["formal"]["status"] == trial["status"] == "PROVED" and
            trial["proof_engine"] == "redproof-native" and
            seal["physical_graph_sha256"] == trial["physical_graph_sha256"],
            "unsigned implementation")
    for key in ("layout.json", "formal/equivalence.json", "recipe.json", "place.mcfunction"):
        require(_digest(path / key) == seal["bindings"][key], f"changed cold input {key}")
    image = sorted(tuple(row[:4]) for row in layout["blocks"])
    require(len(image) == len({p[:3] for p in image}) == seal["blocks"], "aliased placement")
    geometry = hashlib.sha256()
    for row in image:
        geometry.update(json.dumps(row, separators=(",", ":")).encode() + b"\n")
    physical = dict(blocks=len(image), occupied=geometry.hexdigest(),
                    size=seal["size"], volume=seal["volume"], delay_rt=report["delay_rt"],
                    checked_bits=trial["checked_bits"], materials=report["materials"],
                    period_gt=seal["timing"].get("oscillator_gt"),
                    graph_ops=trial["physical_ops"], domains=report.get("domains"),
                    strength=report.get("strength"))
    port = seal.get("program_rom", {})
    if port.get("socket"):
        socket = port["socket"]
        require(socket["status"] == "PROVED" and socket["rtl_sha256"] == trial["rtl_sha256"]
                and socket["checked_bits"] == trial["checked_bits"] + port["address_pins"],
                "unbound open interface")
        physical.update(socket_bits=socket["checked_bits"], program=port["program_sha256"],
                        free_bits=socket["free_instruction_bits"])
    if "hex" in layout.get("program_rom", {}):
        strength = port["strength"]
        require(strength["status"] == "PROVED" and strength["masks"] > 0 and
                strength == io.read(path / "firmware/strength/summary.json"),
                "missing voltage endpoint proof")
        physical["strength_bits"] = strength["checked_bits"]
    return physical


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sources(path, expected):
    signed = io.read(path / "signoff.json")
    for i, data in enumerate(expected):
        name = f"formal/gold_{i}.sv" if i else "formal/gold.sv"
        require(hashlib.sha256(data).hexdigest() == signed["bindings"][name],
                "the proof used different RTL")


def compare_packages(before, after):
    """Compare signed package placements independently of both bare dies."""
    before, after = Path(before), Path(after)
    a, b = _geometry(before), _geometry(after)
    require(a == b, "renamed package changed its physical placement or timing")
    checks = []
    for path in (before, after):
        signed = io.read(path / "signoff.json")
        seal = signed["io_package"]
        require(seal["parent_layout_sha256"] == _digest(path / "bare/layout.json")
                and seal["parent_signoff_sha256"] == _digest(path / "bare/signoff.json"),
                "package snapshot is detached from its input")
        pads = io.read(path / "pin-map.json")["pins"]
        heights = {pad["contact"][1] for pad in pads}
        require(len(heights) == 1 and len(pads) == len({tuple(p["contact"]) for p in pads}),
                "mixed pad heights or aliased package contacts")
        checks.append(dict(pads=len(pads), y=next(iter(heights))))
    require(checks[0] == checks[1], "external contact count or pad plane changed")
    return dict(physical=a, **checks[0], original=_digest(before / "signoff.json"),
                candidate=_digest(after / "signoff.json"))


def _compile(entries, folder, seed):
    watch = QuietHost()
    command = [sys.executable, "-X", "utf8", "-u", "-m", "minechip", *map(str, entries),
               "--out", str(folder / "die")]
    env = dict(os.environ, PYTHONHASHSEED=str(seed), PYTHONUTF8="1")
    try:
        with watch:
            subprocess.run(command, check=True, cwd=ROOT, env=env)
    finally:
        io.freeze(folder / "host.json", watch.record, False)


def _permutation(entries, seed):
    """A closed list can span several input directories and several libraries."""
    if len(entries) == 1:
        return permutation(entries[0], seed)
    files, top = resolve(entries)
    identifiers = sorted(set(declared(tuple(sv.parse_modules(files).values()))))
    rng = random.Random(seed)
    mapping = {name: f"n{rng.getrandbits(64):016x}" for name in identifiers}
    inverse = {v: k for k, v in mapping.items()}
    require(len(inverse) == len(mapping) and set(mapping).isdisjoint(inverse), "identifier collision")
    renamed = {}
    for path in files:
        before = path.read_bytes()
        after = rename(before, mapping)
        require(rename(after, inverse) == before, "renaming is not reversible")
        renamed[f"f{rng.getrandbits(64):016x}{path.suffix}"] = after
    require(len(renamed) == len(files), "filename collision")
    return renamed, mapping, mapping[top]


def run(entry, original, folder, *, seed=9503, hash_seed=1729, replay=False):
    """Permute every declared identifier and every filename, or vary only the hash seed."""
    entries = (entry,) if isinstance(entry, (str, os.PathLike)) else tuple(entry)
    entries = [Path(p).resolve() for p in entries]
    original, folder = (Path(p).resolve() for p in (original, folder))
    files, top = resolve(entries)
    target = folder / "die"
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    if seed is not None:
        renamed, mapping, after = _permutation(entries, seed)
        rtl = folder / "rtl"
        if not replay:
            rtl.mkdir()
            for name, content in renamed.items():
                (rtl / name).write_bytes(content)
        source = [rtl / name for name in renamed][:len(entries)]
        paths, root = resolve(source)
        require(root == after and [p.name for p in paths] == list(renamed)
                and [p.read_bytes() for p in paths] == list(renamed.values())
                and set(declared(tuple(sv.parse_modules(paths).values()))) == set(mapping.values()),
                "renamed RTL or source closure changed")
    else:
        source, paths, mapping, after = entries, files, {}, top
    io.freeze(folder / "selection.json", dict(format="minechip/identity-input-1", seed=seed,
              hash_seed=hash_seed, identifiers=len(mapping), mapping_sha256=io.sha(mapping),
              files=[p.name for p in paths], source_sha256=[_digest(p) for p in paths]), replay)
    if not replay:
        _compile(source, folder, hash_seed)
    record = io.read(folder / "host.json")
    require(clean_record(record), "contaminated cold trial")
    require(io.read(target / "recipe.json")["top"] == after and
            io.read(original / "recipe.json")["top"] == top, "wrong roots")
    _sources(original, [p.read_bytes() for p in files])
    _sources(target, [p.read_bytes() for p in paths])
    a, b = _geometry(original), _geometry(target)
    differences = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
    result = dict(format="minechip/hybrid-identity-1", mapping_size=len(mapping),
                  hash_seed=hash_seed, seed=seed, geometric=a, candidate=b, differences=differences,
                  original_signoff=_digest(original / "signoff.json"),
                  candidate_signoff=_digest(target / "signoff.json"),
                  host_sha256=_digest(folder / "host.json"), status="FAIL" if differences else "PASS")
    if (original / "packaged").is_dir():
        _sources(original / "packaged", [p.read_bytes() for p in files])
        _sources(target / "packaged", [p.read_bytes() for p in paths])
        result["packaged"] = compare_packages(original / "packaged", target / "packaged")
    io.freeze(folder / "identity.json", result, replay)
    require(not differences, f"physical differences under relabeling: {differences}")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("entry", type=Path)
    parser.add_argument("original", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--seed", type=int, default=9503)
    parser.add_argument("--hash-seed", type=int, default=1729)
    parser.add_argument("--no-rename", action="store_true")
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args(argv)
    result = run(args.entry, args.original, args.out, seed=None if args.no_rename else args.seed,
                 hash_seed=args.hash_seed, replay=args.replay)
    print(result["status"], result["mapping_size"], "identifiers",
          result["geometric"]["blocks"], "physical blocks")


if __name__ == "__main__":
    main()
