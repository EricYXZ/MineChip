"""Metamorphic cold compile of the complete CPU, including its RAM and boot ROM.

Only test inputs are transformed. Both compiles use the public default CLI.
A separate replay can compare the resulting signed projects without routing.
"""

from __future__ import annotations

import argparse
from dataclasses import fields, is_dataclass
import hashlib
import json
from pathlib import Path
import random
import re
import subprocess
import sys

from examples.picorv32.compare_compact import digest, read, require, sha
from minechip.paths import ROOT
from rededa.frontend import reference_rtl_parse as sv
from rededa.frontend.source_set import resolve
from .quiet_host import QuietHost, clean_record
from .weave3_cold import receipt

ENTRY = ROOT / "examples/picorv32/pico_board.sv"
# Preserve comments, quoted text, system tasks and the bases of numeric literals.
TOKEN = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|(?<![\w$\x27])[A-Za-z_][\w$]*', re.S)


def declared(tree):
    """Collect declared names in the parsed source, never keywords or literals."""
    if isinstance(tree, (sv.Decl, sv.Module, sv.Instance, sv.Block)) and tree.name:
        yield tree.name
    if is_dataclass(tree):
        for field in fields(tree):
            yield from declared(getattr(tree, field.name))
    elif isinstance(tree, (tuple, list)):
        for child in tree:
            yield from declared(child)


def rename(data, mapping):
    return TOKEN.sub(lambda m: mapping.get(m[0], m[0]), data.decode("utf8")).encode("utf8")


def permutation(entry, seed):
    files, top = resolve([entry])
    identifiers = sorted(set(declared(tuple(sv.parse_modules(files).values()))))
    rng = random.Random(seed)
    mapping = {name: f"n{rng.getrandbits(64):016x}" for name in identifiers}
    inverse = {v: k for k, v in mapping.items()}
    require(len(inverse) == len(mapping) and set(mapping).isdisjoint(inverse), "identifier collision")
    sources = {}
    for file in files:
        before = file.read_bytes()
        after = rename(before, mapping)
        require(rename(after, inverse) == before, "a change was not reversible")
        sources[f"f{rng.getrandbits(64):016x}{file.suffix}"] = after
    require(len(sources) == len(files), "filename collision")
    return sources, mapping, mapping[top]


def _measure(folder, top, sources):
    row = receipt(folder, top, released=True)
    signed = read(folder / "signoff.json")
    for i, data in enumerate(sources):
        gold = f"formal/gold_{i}.sv" if i else "formal/gold.sv"
        require(hashlib.sha256(data).hexdigest() == signed["bindings"][gold],
                "mismatched source in the physical proof")
    proof = read(folder / "formal/equivalence.json")
    socket = read(folder / "firmware/socket/binding.json")
    report = read(folder / "report.json")
    require(socket["status"] == "PROVED" and socket["free_instruction_bits"] == 32
            and socket["rtl_sha256"] == proof["rtl_sha256"]
            and sha(folder / "firmware/socket/binding.json")
            == signed["bindings"]["firmware/socket/binding.json"], "unverified open ROM")
    # First four columns are absolute XYZ and the complete state string.
    # Owner and net labels necessarily change when identifiers change.
    layout = read(folder / "layout.json")
    blocks = sorted(tuple(block[:4]) for block in layout["blocks"])
    require(len(blocks) == row["blocks"], "missing signed blocks")
    geometry = hashlib.sha256()
    for block in blocks:
        geometry.update(json.dumps(block, separators=(",", ":")).encode() + b"\n")
    timing = signed["timing"]
    require(report["cts"]["source"]["period_gt"] == timing["oscillator_gt"]
            and report["period_gt"] == timing["sample_gt"], "inconsistent clock observations")
    properties = dict(size=row["size"], volume=row["volume"], blocks=row["blocks"],
                      occupied=geometry.hexdigest(), period_gt=timing["oscillator_gt"],
                      delay_rt=report["delay_rt"], timing=timing,
                      interconnect=report["interconnect"], ops=proof["physical_ops"],
                      balance=signed["die_shape"]["section_balance"],
                      protrusion=signed["die_shape"]["protrusion_ratio"],
                      materials=report["materials"], program=socket["program_sha256"],
                      checked_bits=row["checked_bits"], socket_bits=socket["checked_bits"])
    return dict(top=top, signoff_sha256=sha(folder / "signoff.json"), **row), properties


def run(original, out, *, seed=9503, replay=False):
    files, mapping, top = permutation(ENTRY, seed)
    rtl, die = out / "rtl", out / "die"
    if not replay:
        out.mkdir(parents=True, exist_ok=False)
        rtl.mkdir()
        for name, data in files.items():
            (rtl / name).write_bytes(data)
    paths, root = resolve([rtl / next(iter(files))])
    require(root == top and [p.name for p in paths] == list(files)
            and [p.read_bytes() for p in paths] == list(files.values())
            and set(declared(tuple(sv.parse_modules(paths).values()))) == set(mapping.values()),
            "renamed source closure changed")
    if not replay:
        watch = QuietHost()
        try:
            with watch:
                subprocess.run([sys.executable, "-X", "utf8", "-u", "-m", "minechip",
                                str(paths[0]), "--out", str(die)], check=True, cwd=ROOT)
        finally:
            (out / "host.json").write_text(json.dumps(watch.record, indent=2) + "\n", encoding="utf8")
    host = read(out / "host.json")
    require(clean_record(host), "competing work during identifier trial")
    inputs, name = resolve([ENTRY])
    before, a = _measure(original, name, [p.read_bytes() for p in inputs])
    after, b = _measure(die, top, list(files.values()))
    changed = [k for k in a if a[k] != b[k]]
    require(not changed, "renaming changed " + ", ".join(changed))
    return dict(format="minechip/identifier-trial-1", seed=seed, identifiers=len(mapping),
                files=list(files), mapping_sha256=digest(mapping), original=before,
                renamed=after, physical=a, host=host)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", default=9503, type=int)
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args(argv)
    result = run(args.original, args.out.resolve(), seed=args.seed, replay=args.replay)
    path = args.out / "identity.json"
    if path.exists():
        require(result == read(path), "identifier trial receipt changed")
    else:
        path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    print(f"PASS | {result['identifiers']} identifiers | {result['physical']['blocks']} identical blocks")


if __name__ == "__main__":
    main()
