"""MineChip physical memory catalogue and stock hard-macro bindings.

The library is optional: design files may still declare generic macros, infer
memories, or point to their own library explicitly. Selecting a stock master
uses its regular module name. No paths or commands are parsed from RTL.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import struct
from pathlib import Path

from minechip.paths import ROOT, WEB

from .. import redproof

DEFAULT = ROOT / "build" / "memory-pdk"
KINDS = ("sram", "sram_1r1w", "sram_2r1w", "rom")
IDENT = re.compile(r"[A-Za-z_][A-Za-z_0-9]{0,54}")
PORTS = {
    "sram": ("clk", "we", "addr", "din", "dout"),
    "sram_1r1w": ("clk", "we", "waddr", "din", "raddr", "dout"),
    "sram_2r1w": ("clk", "we", "waddr", "din", "raddr0", "raddr1", "dout0", "dout1"),
    "rom": ("addr", "data"),
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def local(file, digest=None):
    file = Path(file).absolute()
    require(
        file.resolve(strict=True) == file and file.is_file() and not file.is_symlink(),
        "redirected library member",
    )
    data = file.read_bytes()
    if digest is not None:
        require(
            hashlib.sha256(data).hexdigest() == digest,
            "changed memory view: " + file.name,
        )
    return data


def records(folder):
    root = Path(folder).absolute()
    if not (root / "library.json").exists():
        return {}
    obj = redproof._read(local(root / "library.json"))
    require(obj.get("format") == "rededa/catalog-1", "unsupported library format")
    items = {}
    for m in obj["masters"]:
        name = m["module"]
        require(
            IDENT.fullmatch(name)
            and m["path"] == name
            and m["kind"] in KINDS
            and name.lower() not in items
            and type(m["depth"]) is int
            and 2 <= m["depth"] <= 4096
            and type(m["width"]) is int
            and 1 <= m["width"] <= 512
            and re.fullmatch("[0-9a-f]{64}", m["manifest_sha256"]),
            "invalid built-in memory entry",
        )
        items[name.lower()] = m
    return {m["module"]: m for m in items.values()}


def checked(folder, item):
    name = item["module"]
    root = Path(folder).absolute() / name
    m = redproof._read(local(root / "manifest.json", item["manifest_sha256"]))
    require(
        m["format"] == "rededa/library-1"
        and m["proof"] == "PROVED"
        and all(
            item[k] == m[k]
            for k in ("module", "kind", "depth", "width", "size", "blocks")
        ),
        "memory entry disagrees with its master",
    )
    return m


def _referenced_masters(clean):
    """Ordinary uses of undeclared modules, before resolving a library."""
    instances = set(re.findall(r"\b([a-zA-Z_]\w*)\s+[a-zA-Z_]\w*\s*\(", clean))
    declared = set(re.findall(r"\bmodule\s+(?:(?:automatic|static)\s+)?(\w+)", clean))
    names = instances - declared - {"module", "automatic", "static", "function", "task"}
    return names


def bundled_bindings(clean):
    """Select only the source recipe. Never import a pre-built proof or netlist."""
    names = _referenced_masters(clean)
    if not names:
        return ()
    from minechip.paths import PDK
    from ..pnr.macrogen import from_dict

    recipe = PDK / "library.json"
    wanted = {from_dict(item, PDK).name for item in json.loads(recipe.read_bytes())}
    return (recipe,) if names & wanted else ()


def bindings(clean, folder=DEFAULT):
    """Resolve only ordinary uses of undeclared fixed-size masters."""
    names = _referenced_masters(clean)
    if not names:
        return ()
    found = []
    for name, record in records(folder).items():
        if name not in names:
            continue
        master = checked(folder, record)
        base = Path(folder).absolute() / name
        for key, sha in master["files"].items():
            require(
                not Path(key).is_absolute()
                and ".." not in Path(key).parts
                and (base / key).resolve().is_relative_to(base),
                "invalid memory member",
            )
            local(base / key, sha)
        found.append(base)
    return tuple(found)


def template(record):
    name, kind = record["module"], record["kind"]
    aw, width = (record["depth"] - 1).bit_length(), record["width"]
    top = "chip_" + name
    ports = PORTS[kind]
    declarations, connections = [], []
    for pin in ports:
        n = 1 if pin in ("clk", "we") else aw if "addr" in pin else width
        bus = "" if n == 1 else f"[{n - 1}:0] "
        direction = "output" if pin.startswith("dout") or pin == "data" else "input"
        declarations.append(f"    {direction} wire {bus}{pin}")
        connections.append(f"        .{pin}({pin})")
    source = (
        "// MineChip hard macro. The named physical master comes from build/memory-pdk.\n"
        + f"module {top} (\n"
        + ",\n".join(declarations)
        + f"\n);\n    {name} bank (\n"
        + ",\n".join(connections)
        + "\n    );\nendmodule\n"
    )
    return dict(
        id=name,
        top=top,
        source=source,
        options=dict(
            macro="auto",
            clockSource="external" if kind != "rom" else "auto",
            objective="compact",
        ),
    )


def templates(folder=DEFAULT):
    return [template(checked(folder, m)) for m in records(folder).values()]


def _smt_query(get, name, p, graph, proof):
    import tempfile
    import z3
    from .. import formal, gold

    solver = z3.Solver()
    solver.set(timeout=60000)
    solver.from_string(get("formal/proof.smt2").decode())
    require(solver.check() == z3.unsat, "memory equivalence is not proven")

    # Tie a satisfiable/unsatisfiable result to the right endpoints.
    # Local let bindings in Z3's serializer need not have identical names.
    def check_query(path):
        rebuilt = z3.parse_smt2_string(path.read_text(encoding="utf8"))
        original = solver.assertions()
        require(
            len(rebuilt) == len(original)
            and all(z3.eq(a, b) for a, b in zip(rebuilt, original, strict=True)),
            "different memory miter",
        )

    with tempfile.TemporaryDirectory(prefix="minechip-gold-") as tmp:
        ref = gold.decode(
            redproof._read(get("formal/gold.json"))["modules"][name], p.state.keys()
        )
        formal._interfaces(ref, p)
        evidence = {}
        formal._miter(
            z3, ref, p, Path(tmp), evidence, 60000, 8, graph.get("positions", {})
        )
        require(
            evidence["status"] == "PROVED"
            and evidence["checked_bits"] == proof["checked_bits"],
            "incomplete memory miter",
        )
        check_query(Path(tmp) / "proof.smt2")
    return check_query


def _native_source(get, name, proof):
    """A hard master is a single generated unit with no external dependencies."""
    model = get(name + ".sv")
    digest = hashlib.sha256(len(model).to_bytes(8, "big") + model).hexdigest()
    expected = {
        "format": "rededa/rtl-1",
        "roots": ["gold.sv"],
        "units": [{
            "id": "gold.sv",
            "name": name + ".sv",
            "sha256": hashlib.sha256(model).hexdigest(),
            "bytes": len(model),
            "includes": [],
            "images": [],
        }],
        "images": [],
        "rtl_sha256": digest,
    }
    require(
        proof["rtl_sha256"] == digest
        and redproof._read(get("formal/rtl/manifest.json")) == expected
        and redproof._read(get("formal/gold.assets.json")) == []
        and get("formal/rtl/gold.sv") == get("formal/gold.sv") == model,
        f"{name}: native proof source differs from the generated master",
    )


def _payload(folder, item, *, verify=False, reprove=False, proof_engine=None):
    from .. import formal

    name = item["module"]
    base = Path(folder).absolute() / name
    manifest = checked(folder, item)

    def get(rel):
        return local(base / rel, manifest["files"][rel])

    abstract = redproof._read(get("abstract.json"))
    layout = redproof._read(get("layout.json"))
    proof = redproof._read(get("formal/equivalence.json"))
    art = layout["blocks"]
    d, w = item["depth"], item["width"]
    size = item["size"]
    states = 0 if item["kind"] == "rom" else d * w
    reads = 2 if item["kind"] == "sram_2r1w" else 1
    require(
        name == proof["top"] == abstract["name"] == layout["top"]
        and all(
            abstract[k] == item[k] for k in ("kind", "width", "depth", "size", "blocks")
        )
        and len(art) == item["blocks"]
        and len(abstract["pins"]) == manifest["pins"]
        and proof["status"] == "PROVED"
        and proof["checked_bits"] == states + w * reads,
        "inconsistent memory fixture",
    )
    engine = formal.engine_for(proof, proof_engine)
    native = engine != "yosys-z3"
    files = manifest["files"]
    require(
        files["formal/gold.json"] == proof["reference_json_sha256"]
        and (
            redproof.MASTER_VIEWS <= files.keys()
            and files["formal/redproof.trace"] == proof["evidence_sha256"]
            if native
            else files.get("formal/proof.smt2") == proof["miter_sha256"]
        ),
        "proof does not match catalogued files",
    )
    if verify or reprove:
        import tempfile
        from .. import macrogen, macro_export

        physical = macrogen.load(base)
        for key, sha in manifest["files"].items():
            target = (base / key).resolve()
            require(
                target.is_relative_to(base) and not Path(key).is_absolute(),
                "non-local view",
            )
            local(base / key, sha)
        graph = redproof._read(get("physical.json"))
        p = formal._read_graph(graph)
        logical = json.dumps(
            [p.inputs, p.outputs, p.state, p.next_state, p.clock, p.nodes],
            sort_keys=True,
            separators=(",", ":"),
        )
        require(
            hashlib.sha256(logical.encode()).hexdigest()
            == proof["physical_graph_sha256"],
            "incorrect physical graph",
        )
        require(physical.spec.name == name, "catalogue name mismatch")
        if native:
            _native_source(get, name, proof)
            formal.replay_redproof(base / "formal", graph, proof, [base / (name + ".sv")])
        else:
            check_query = _smt_query(get, name, p, graph, proof)
        spec, counts, blocks = macro_export._validated(base)
        for filename, text in (
            (name + ".lef", macro_export._lef(spec)),
            (name + ".lib", macro_export._liberty(spec)),
            (name + ".blackbox.v", macro_export._verilog(spec)),
            (name + ".svg", macro_export._svg(spec, counts, blocks)),
            ("bom.csv", macro_export._bom(counts)),
        ):
            require(
                get(filename) == text.encode(), "incorrect exchange view: " + filename
            )
        if reprove:
            with tempfile.TemporaryDirectory(prefix="minechip-master-") as tmp:
                rpt = formal.prove(
                    base / (name + ".sv"), name, graph, Path(tmp),
                    proof_engine=engine,
                )
                require(
                    all(
                        rpt.get(k) == proof[k]
                        for k in (
                            "checked_bits",
                            "rtl_sha256",
                            "status",
                            "physical_graph_sha256",
                        )
                    ),
                    "different independent memory proof",
                )
                if native:
                    require(rpt["miter_sha256"] == proof["miter_sha256"], "different memory miter")
                else:
                    check_query(Path(tmp) / "proof.smt2")
    table = {}
    raw = bytearray()
    for x, y, z, block, *_ in art:
        require(
            all(
                type(v) is int and 0 <= v < n
                for n, v in zip(size, (x, y, z), strict=True)
            ),
            "voxel outside physical abstract",
        )
        k = block.partition("[")[0]
        raw.extend(struct.pack("<HHHB", x, y, z, table.setdefault(k, len(table))))
    attached = template(item)
    links = {"use/" + attached["top"] + ".sv": attached["source"].encode()}
    for rel in (
        "abstract.json",
        "bom.csv",
        name + ".sv",
        name + ".lef",
        name + ".lib",
        name + ".svg",
        name + ".blackbox.v",
        *(["image.hex"] if item["kind"] == "rom" else []),
    ):
        links[name + "/" + rel] = get(rel)
    return dict(
        name=name,
        kind=item["kind"],
        width=w,
        depth=d,
        aw=abstract["address_bits"],
        files={key: base64.b64encode(blob).decode() for key, blob in links.items()},
        size=size,
        blocks=item["blocks"],
        pins=abstract["pins"],
        timing=abstract["timing"],
        proof=proof["checked_bits"],
        **({"proof_engine": engine} if native else {}),
        materials=list(table),
        counts=abstract["materials"],
        volume=abstract["volume"],
        area=abstract["area"],
        occupancy=len({(r[0], r[2]) for r in art}),
        data=base64.b64encode(raw).decode(),
        top=template(item)["top"],
        words=get("image.hex").decode().splitlines() if item["kind"] == "rom" else [],
        digest=item["manifest_sha256"],
    )


def artwork(folder=DEFAULT, *, verify=False, reprove=False, proof_engine=None):
    items = []
    for m in records(folder).values():
        items.append(_payload(folder, m, verify=verify, reprove=reprove, proof_engine=proof_engine))
        proof_engine = items[-1].get("proof_engine", "yosys-z3")
        if verify or reprove:
            print(f"{m['module']}  {items[-1]['proof']} bits  PROVED", flush=True)
    require(items, "no stock memory masters found")
    return items


def page(items):
    from .skin import inline

    html = inline((WEB / "masterbook.html").read_text(encoding="utf8"))
    data = json.dumps(items, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    escaped = (
        data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    )
    return html.replace("__MEMORY_DB__", escaped)


def render(folder=DEFAULT, *, check=False, reprove=False, proof_engine=None):
    folder = Path(folder).resolve()
    cards = artwork(folder, verify=True, reprove=reprove, proof_engine=proof_engine)
    files = {"index.html": page(cards)}
    for entry in templates(folder):
        files["use/" + entry["top"] + ".sv"] = entry["source"]
    for path, text in files.items():
        target = folder / path
        require(target.resolve() == target, "redirected catalogue output")
        if check:
            from .skin import matches_saved_view
            archived = local(target)
            require(matches_saved_view(archived, text.encode()) if path == "index.html"
                    else archived == text.encode(), "out-of-date memory view " + path)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode())
    if not check:
        from ..pnr.macrogen import bundle

        bundle(folder)
    bundle_digest(folder, records(folder))
    return cards


def bundle_digest(folder, catalog):
    """Verify the bytes of the downloadable set, including all paths and CRCs."""
    import io
    import zipfile

    raw = local(folder / "exports/macros.zip")
    expected = {
        "library.json": hashlib.sha256(local(folder / "library.json")).hexdigest()
    }
    for name, record in catalog.items():
        manifest = checked(folder, record)
        expected[name + "/manifest.json"] = record["manifest_sha256"]
        for rel, digest in manifest["files"].items():
            require(
                "\\" not in rel
                and ":" not in rel
                and not {"", "..", "."}.intersection(rel.split("/")),
                "invalid catalogue path",
            )
            expected[name + "/" + rel] = digest
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = archive.namelist()
            require(
                len(names) == len(expected) and set(names) == set(expected),
                "different archive members",
            )
            for filename, digest in expected.items():
                require(
                    archive.getinfo(filename).file_size <= 256 * 1024 * 1024
                    and hashlib.sha256(archive.read(filename)).hexdigest() == digest,
                    "changed download",
                )
    except zipfile.BadZipFile as e:
        raise ValueError("invalid memory archive") from e
    return hashlib.sha256(raw).hexdigest()


def main(argv=None):
    from ..verify.formal import PROOF_ENGINES

    p = argparse.ArgumentParser(prog="minechip masterbook", description=__doc__)
    p.add_argument(
        "--spec", type=Path, help="Generate a new master collection from a JSON list"
    )
    p.add_argument("--out", type=Path, default=DEFAULT)
    p.add_argument("--check", action="store_true")
    p.add_argument("--reprove", action="store_true")
    p.add_argument("--proof-engine", choices=PROOF_ENGINES)
    args = p.parse_args(argv)
    if args.spec:
        from .. import macrogen

        if args.check or (args.out / "library.json").exists():
            p.error(
                "--spec requires a fresh --out directory and cannot be used with --check"
            )
        data = redproof._read(args.spec)
        require(
            isinstance(data, list) and data,
            "expected a nonempty list of master specifications",
        )
        specs = [macrogen.from_dict(item, args.spec.parent) for item in data]
        require(
            all(IDENT.fullmatch(spec.name) for spec in specs)
            and len({s.name.lower() for s in specs}) == len(specs),
            "use distinct, portable module identifiers of at most 55 characters",
        )
        macrogen.library(specs, args.out, proof_engine=args.proof_engine or "redproof-native")
    cards = render(args.out, check=args.check, reprove=args.reprove, proof_engine=args.proof_engine)
    print(
        len(cards),
        "masters |",
        sum(m["proof"] for m in cards),
        "proof bits |",
        args.out / "index.html",
    )


if __name__ == "__main__":
    main()
