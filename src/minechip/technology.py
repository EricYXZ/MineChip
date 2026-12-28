"""Generate local standard cell and memory views from the bundled process specifications."""

from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from .paths import PDK, ROOT


def _ensure(target: Path, generate, verify, *, check: bool):
    """Never overwrite a user's catalogue. A failed build leaves no partial installation."""
    if target.resolve() != target.absolute():
        raise ValueError(f"Refusing a redirected library path: {target}")
    if target.exists() or check:
        if not target.is_dir():
            raise ValueError(f"Missing library {target}. Run minechip pdk to generate it.")
        return verify(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".minechip-", dir=target.parent) as staging:
        library = Path(staging) / target.name
        generate(library)
        result = verify(library)
        library.rename(target)
        return result


def _generate_cells(path: Path, *, proof_engine=None):
    from rededa import cellbook

    if proof_engine == "redproof-native" or os.name != "nt" or str(path).isascii():
        return cellbook.build(path, proof_engine=proof_engine)
    # pyslang 12 on Windows can reject non-ASCII absolute file names. Only
    # the temporary fixture sources are passed to its native filesystem API.
    with TemporaryDirectory(prefix="minechip-cells-") as tmp:
        local = Path(tmp) / "cells"
        if not str(local).isascii():
            raise ValueError(
                "pyslang requires an ASCII path on Windows. Set TEMP to an ASCII directory."
            )
        cellbook.build(local, proof_engine=proof_engine)
        shutil.copytree(local, path)


def _verify_cells(path: Path, *, proof_engine=None):
    """Require the bundled process and complete set, even for a valid partial book."""
    from rededa import cellbook, weave

    book = (
        cellbook.verify(path)
        if proof_engine is None
        else cellbook.verify(path, proof_engine=proof_engine)
    )
    process = weave.load_process(weave.PDK)
    names = [spec.name for spec in cellbook.specifications(process["fanin"])]
    if book["process"] != process or [cell["name"] for cell in book["cells"]] != names:
        raise ValueError(f"Cell selection or process differs from the bundled PDK: {path}")
    return book


def _verify_memory(path: Path, *, reprove=False, proof_engine=None):
    """Match catalogue identities, dimensions and ROM contents against the stock recipe."""
    from rededa import macrogen, masterbook, rom

    specs = json.loads((PDK / "library.json").read_text(encoding="utf8"))
    expected = [macrogen.from_dict(item, PDK) for item in specs]
    records = masterbook.records(path)
    if list(records) != [spec.name for spec in expected]:
        raise ValueError(f"Memory selection differs from the bundled PDK: {path}")
    for spec in expected:
        record = records[spec.name]
        if any(record[k] != v for k, v in spec.descriptor.items()):
            raise ValueError(f"Wrong memory specification: {spec.name}")
    cards = masterbook.render(path, check=True, reprove=reprove, proof_engine=proof_engine)
    for spec in expected:
        if spec.kind == "rom":
            words = rom.read_mem(path / spec.name / "image.hex", spec.width, depth=spec.depth)
            if tuple(words) != spec.words:
                raise ValueError(f"Wrong ROM image: {spec.name}")
    return cards


def main(argv=None):
    from rededa.formal import PROOF_ENGINES

    parser = argparse.ArgumentParser(prog="minechip pdk", description=__doc__)
    parser.add_argument("--only", choices=["memory", "cells"], help="select one catalogue")
    parser.add_argument(
        "--check", action="store_true", help="verify existing views without writing"
    )
    parser.add_argument("--reprove", action="store_true", help="reprove memory master contracts")
    parser.add_argument(
        "--proof-engine",
        choices=PROOF_ENGINES,
        help="generate using this engine, or require it when checking an existing library",
    )
    parser.add_argument("--out", type=Path, default=ROOT / "build", help="build tree")
    args = parser.parse_args(argv)
    if args.reprove and args.only == "cells":
        parser.error("--reprove is for memory macros. Cell proofs are always replayed.")
    if args.only != "cells":
        from rededa import masterbook

        def generate(path):
            masterbook.main(
                [
                    "--out",
                    str(path),
                    "--spec",
                    str(PDK / "library.json"),
                    "--proof-engine",
                    args.proof_engine or "redproof-native",
                ]
            )

        def verify(path):
            return _verify_memory(path, reprove=args.reprove, proof_engine=args.proof_engine)

        target = args.out / "memory-pdk"
        cards = _ensure(target, generate, verify, check=args.check)
        print(f"PASS | {len(cards)} memory masters | {target / 'index.html'}", flush=True)
    if args.only != "memory":
        target = args.out / "pdk/cells"
        book = _ensure(
            target,
            lambda path: _generate_cells(path, proof_engine=args.proof_engine or "redproof-native"),
            lambda path: _verify_cells(path, proof_engine=args.proof_engine),
            check=args.check,
        )
        print(f"PASS | {len(book['cells'])} standard cells | {target / 'index.html'}", flush=True)
    return 0
