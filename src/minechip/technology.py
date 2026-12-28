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


def _generate_cells(path: Path, *, proof_engine=None, process=None, cells=None):
    from rededa import cellbook, weave

    config = dict(proof_engine=proof_engine, process=process or weave.PDK, cells=cells)
    if proof_engine == "redproof-native" or os.name != "nt" or str(path).isascii():
        return cellbook.build(path, **config)
    # pyslang 12 on Windows can reject non-ASCII absolute file names. Only
    # the temporary fixture sources are passed to its native filesystem API.
    with TemporaryDirectory(prefix="minechip-cells-") as tmp:
        local = Path(tmp) / "cells"
        if not str(local).isascii():
            raise ValueError(
                "pyslang requires an ASCII path on Windows. Set TEMP to an ASCII directory."
            )
        cellbook.build(local, **config)
        shutil.copytree(local, path)


def _verify_cells(path: Path, *, proof_engine=None, process=None, cells=None):
    """Check the selected process and the complete requested set of fixtures."""
    from rededa import cellbook, weave

    book = (
        cellbook.verify(path)
        if proof_engine is None
        else cellbook.verify(path, proof_engine=proof_engine)
    )
    process = weave.load_process(process or weave.PDK)
    names = [spec.name for spec in cellbook._selection(process, cells)]
    if book["process"] != process or [cell["name"] for cell in book["cells"]] != names:
        raise ValueError(f"Cell selection or process differs from the selected PDK: {path}")
    return book


def _verify_memory(path: Path, *, reprove=False, proof_engine=None, library=None):
    """Match catalogue identities, dimensions and ROM contents against the stock recipe."""
    from rededa import macrogen, masterbook, rom

    library = library or PDK / "library.json"
    specs = json.loads(library.read_text(encoding="utf-8-sig"))
    expected = [macrogen.from_dict(item, library.parent) for item in specs]
    records = masterbook.records(path)
    if list(records) != [spec.name for spec in expected]:
        raise ValueError(f"Memory selection differs from the selected PDK: {path}")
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


def _cell_command(action, argv):
    from rededa import closure, redproof, weave
    from rededa.verify import community

    parser = argparse.ArgumentParser(prog="minechip pdk " + action)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    if action != "pack":
        parser.add_argument("--pdk", type=Path, default=weave.PDK)
    if action == "accept":
        parser.add_argument(
            "--lab", action="store_true", help="qualify a fresh Java save without installation"
        )
        parser.add_argument("--runs", type=int, choices=range(1, 21), default=2)
    args = parser.parse_args(argv)
    src = args.source.resolve(strict=True)
    out = args.out.absolute()
    if out.exists() or out.is_symlink():
        raise ValueError("choose a fresh --out to protect earlier cell evidence")
    if action == "pack":
        if closure.preflight(src) != redproof._read(src / "signoff.json"):
            raise ValueError("source cell no longer matches its signoff")
        doc = community.describe(
            redproof._read(src / "layout.json"),
            redproof._read(src / "netlist.json"),
            redproof._read(src / "process.json"),
        )
    else:
        doc = community.read(src)
        spec, _, timing = community.characterize(
            doc, weave.load_process(args.pdk), check_timing=action != "characterize"
        )
        if action == "accept":
            with TemporaryDirectory(prefix="minechip-cell-") as scratch:
                rtl = Path(scratch) / (spec.top + ".sv")
                rtl.write_text(spec.rtl, encoding="utf-8", newline="\n")
                result = weave.build(
                    rtl,
                    out=out,
                    process=args.pdk,
                    cell=src,
                    macro="logic",
                    physical=dict(effort="fast", objective="compact"),
                    offline=not args.lab,
                    install=False,
                    runs=args.runs,
                )
            print(result["closure"]["status"], "|", spec.name, "|", out)
            return 0
        doc["timing"] = timing
    payload = json.dumps(doc, ensure_ascii=False, indent=2).encode("utf8") + b"\n"
    community.read_bytes(payload)
    out.parent.mkdir(exist_ok=True, parents=True)
    with out.open("xb") as stream:
        stream.write(payload)
    print("PASS |", doc["function"], "|", len(doc["blocks"]), "blocks |", out)
    return 0


def _accept_macro(argv):
    """Mount a reusable memory master in a separate, connectable package."""
    from rededa import macrogen, masterbook, weave

    parser = argparse.ArgumentParser(prog="minechip pdk accept-macro")
    parser.add_argument("master", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--lab", action="store_true", help="run Java and independent reloads without installing"
    )
    parser.add_argument("--runs", type=int, choices=range(1, 21), default=2)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        raise ValueError("choose a fresh --out for the macro test")
    master = args.master.resolve(strict=True)
    spec = macrogen.load(master).spec
    if not masterbook.IDENT.fullmatch(spec.name):
        raise ValueError("expected a portable memory name")
    fixture = masterbook.template(spec.descriptor)
    with TemporaryDirectory(prefix="minechip-memory-") as scratch:
        path = Path(scratch) / (fixture["top"] + ".sv")
        path.write_text(fixture["source"], encoding="utf8", newline="\n")
        result = weave.build(
            path,
            out=args.out,
            macro="chip",
            libraries=[master],
            physical=dict(effort="fast", objective="compact", clock_source="external"),
            offline=not args.lab,
            install=False,
            runs=args.runs,
        )
    print(result["closure"]["status"], "|", spec.name, "|", args.out)
    return 0


def main(argv=None):
    import sys

    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "accept-macro":
        return _accept_macro(argv[1:])
    if argv and argv[0] in {"pack", "characterize", "accept"}:
        return _cell_command(argv[0], argv[1:])
    from rededa.formal import PROOF_ENGINES

    parser = argparse.ArgumentParser(
        prog="minechip pdk",
        description=__doc__,
        epilog="Physical commands: pack, characterize, accept and accept-macro. Use minechip pdk accept --help.",
    )
    parser.add_argument("--pdk", type=Path, help="Weave process for standard cells")
    parser.add_argument("--cell", action="append", help="select a cell name, repeat for a subset")
    parser.add_argument("--library-spec", type=Path, help="custom ROM / SRAM specification list")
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
    if not args.only:
        if (args.pdk or args.cell) and not args.library_spec:
            args.only = "cells"
        elif args.library_spec and not (args.pdk or args.cell):
            args.only = "memory"
    if args.only == "memory" and (args.pdk or args.cell):
        parser.error("--cell and --pdk apply only to the cell catalogue")
    if args.only == "cells" and args.library_spec:
        parser.error("--library-spec applies only to the memory catalogue")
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
                    str(args.library_spec or PDK / "library.json"),
                    "--proof-engine",
                    args.proof_engine or "redproof-native",
                ]
            )

        def verify(path):
            return _verify_memory(
                path,
                reprove=args.reprove,
                proof_engine=args.proof_engine,
                library=args.library_spec,
            )

        target = args.out / "memory-pdk"
        cards = _ensure(target, generate, verify, check=args.check)
        print(f"PASS | {len(cards)} memory masters | {target / 'index.html'}", flush=True)
    if args.only != "memory":
        target = args.out / "pdk/cells"
        book = _ensure(
            target,
            lambda path: _generate_cells(
                path,
                proof_engine=args.proof_engine or "redproof-native",
                process=args.pdk,
                cells=args.cell,
            ),
            lambda path: _verify_cells(
                path, proof_engine=args.proof_engine, process=args.pdk, cells=args.cell
            ),
            check=args.check,
        )
        print(f"PASS | {len(book['cells'])} standard cells | {target / 'index.html'}", flush=True)
    return 0
