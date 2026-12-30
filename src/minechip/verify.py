"""Read-only verification of a published MineChip or RedstoneEDA II collection.

Run from the repository with minechip verify [directories or top names].
All recomputed evidence goes to a private temporary directory.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import io
import json
import re
import stat
import sys
import tempfile
import zipfile
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import nbtlib

from rededa import (
    anvil,
    bankaudit,
    clockaudit,
    emission,
    evidence_audit,
    formal,
    gold,
    macrocheck,
    memrtl,
    patterns,
    qualify,
    redproof,
    retention,
    showcase,
)

from .paths import ROOT

BUILDS = ROOT / "build" / "v2"
SAVES = None


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _match(row, where, **expected):
    for k, want in expected.items():
        got = row.get(k)
        _check(type(got) is type(want) and got == want, f"{where}: wrong {k}")


def _unique(items):
    obj = dict(items)
    _check(len(obj) == len(items), "duplicate JSON keys")
    return obj


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)


def _rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        cols = next(reader, [])
        _check(cols and len(set(cols)) == len(cols), f"{path.name}: invalid CSV header")
        for i, values in enumerate(reader):
            _check(len(values) == len(cols), f"{path.name}: malformed row {i}")
            yield dict(zip(cols, values, strict=True))


def _hash(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _nbt(z, path):
    with z.open(path) as stream, gzip.GzipFile(fileobj=stream) as content:
        raw = content.read((16 << 20) + 1)
    _check(len(raw) <= 16 << 20, f"{path}: excessive metadata size")
    return nbtlib.File.parse(io.BytesIO(raw))


def _archive(out, top, game, layout, installed):
    path = out / (top + ".zip")
    with zipfile.ZipFile(path) as z:
        items = {}
        names = set()
        roots = set()
        for item in z.infolist():
            name = item.filename.rstrip("/")
            parts = name.split("/")
            _check(
                "\\" not in name
                and ":" not in name
                and all(
                    p and p not in {".", ".."} and p == p.rstrip(" .") for p in parts
                ),
                f"unsafe archive path {name!r}",
            )
            _check(
                name.casefold() not in names
                and not stat.S_ISLNK(item.external_attr >> 16),
                f"duplicate or linked archive member {name!r}",
            )
            names.add(name.casefold())
            roots.add(parts[0])
            if item.is_dir():
                continue
            _check(len(parts) > 1, "world files must share a single root folder")
            rel = "/".join(parts[1:])
            _check(
                rel in {"level.dat", "icon.png"}
                or re.fullmatch(
                    r"(?:dimensions/minecraft/(?:overworld|the_end|the_nether)/)?"
                    r"(?:data/minecraft/[a-z0-9_]+\.dat|(?:region|entities|poi)/"
                    r"(?:r\.-?[0-9]+\.-?[0-9]+\.mca|c\.-?[0-9]+\.-?[0-9]+\.mcc))",
                    rel,
                ),
                f"unexpected runtime, player or temporary file in archive: {rel}",
            )
            items[rel] = item
        _check(len(roots) == 1, "expected one world per archive")
        folder = roots.pop()
        base = (
            "MineChip-" if layout.get("brand") == "MineChip" else "RedstoneEDA-II-"
        ) + top
        _check(
            folder == base or folder == base + "-" + game["lab"],
            "incorrect world folder name",
        )
        _check(z.testzip() is None, "world ZIP CRC failure")
        data = _nbt(z, folder + "/level.dat")["Data"]
        rules = _nbt(z, folder + "/data/minecraft/game_rules.dat")["data"]
        _check(
            str(data["Version"]["Name"]) == "26.4"
            and str(data["LevelName"]) == layout["world_name"],
            "wrong world identity",
        )
        _check(
            list(data["DataPacks"]["Enabled"]) == ["vanilla"],
            "non-vanilla data pack enabled",
        )
        _check(
            int(rules["minecraft:command_blocks_work"]) == 0, "command blocks enabled"
        )
        _check(
            "singleplayer_uuid" not in data and "Player" not in data,
            "personal player data in level.dat",
        )
        if installed:
            from rededa import runtime

            saves = SAVES or runtime.saves()
            _check(
                game.get("save")
                and game["save"].replace("\\", "/").split("/")[-1] == folder,
                "report has no matching installed world",
            )
            save = saves / folder
            _check(
                save.is_dir() and save.resolve().parent == saves.resolve(),
                f"installed save not found at {save}",
            )
            on_disk = {}
            for file in save.rglob("*"):
                _check(
                    not file.is_symlink()
                    and file.resolve().is_relative_to(save.resolve()),
                    f"unexpected link in installed save: {file}",
                )
                if file.is_file():
                    on_disk[file.relative_to(save).as_posix()] = file
            _check(
                items.keys() == on_disk.keys(),
                "installed save has missing or extra files",
            )
            for rel, item in items.items():
                with z.open(item) as raw:
                    _check(
                        hashlib.file_digest(raw, "sha256").hexdigest()
                        == _hash(on_disk[rel]),
                        f"installed file differs: {rel}",
                    )
        return {
            "files": len(items),
            "sha256": _hash(path),
            "installed": installed,
            "enabled_packs": ["vanilla"],
            "command_blocks": False,
            "server_brands": list(map(str, data.get("ServerBrands", []))),
        }


def _archived_sources(folder, recipe, proof, names, packed, temp):
    """Rebuild the original include traversal, without using any host include path."""
    archive = folder / "rtl"
    manifest = archive / "manifest.json"
    _check(
        archive.resolve().parent == folder.resolve()
        and manifest.resolve().parent == archive.resolve()
        and _hash(manifest) == proof.get("source_manifest_sha256"),
        "RTL archive manifest mismatch",
    )
    bundle = _read(manifest)
    _match(
        bundle,
        "source manifest",
        format="rededa/rtl-1",
        roots=names,
        images=_read(folder / "gold.assets.json"),
        rtl_sha256=proof["rtl_sha256"],
    )
    units = bundle["units"]
    by_name = {u["id"]: u for u in units}
    _check(
        len(by_name) == len(units)
        and all(re.fullmatch(r"(?:ref_)?gold(?:_[0-9]+)?\.svh?", k) for k in by_name),
        "duplicate or unsafe archived source identifier",
    )
    _check(
        [by_name[n]["name"] for n in names] == recipe["files"],
        "original compilation unit order or names differ",
    )
    digest = hashlib.sha256()
    stage = temp / "sources"
    stage.mkdir()
    original = {}
    assets = {}

    def feed(blob):
        digest.update(len(blob).to_bytes(8, "big"))
        digest.update(blob)

    def read_local(base, name):
        p = base / name
        _check(
            p.is_file() and not p.is_symlink() and p.resolve().parent == base.resolve(),
            f"missing or nonlocal archived source {name}",
        )
        return p.read_bytes()

    def image(index, literal):
        _check(
            type(index) is int and 0 <= index < len(bundle["images"]),
            "unbound archived memory reference",
        )
        if index in assets:
            return assets[index]
        _check(index == len(assets), "memory reference order differs")
        info = bundle["images"][index]
        _match(info, "memory dependency", literal=literal)
        name = info["file"]
        _check(
            re.fullmatch(r"gold_mem_[0-9a-f]{64}\.(hex|mem|memh|memb)", name),
            "unsafe archived image",
        )
        blob = read_local(folder, name)
        sha = hashlib.sha256(blob).hexdigest()
        _match(info, name, bytes=len(blob), sha256=sha)
        _check(
            name == "gold_mem_" + sha + Path(name).suffix,
            "wrong content-addressed image name",
        )
        feed(blob)
        (stage / name).write_bytes(blob)
        assets[index] = name
        return name

    def visit(key):
        if key in original:
            return key
        _check(
            key in by_name and units[len(original)]["id"] == key,
            "header traversal differs from archived compiler inputs",
        )
        unit = by_name[key]
        raw = read_local(archive, key)
        _match(unit, key, bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        original[key] = raw
        feed(raw)
        text = raw.decode("utf-8-sig")
        edits = []
        for atom in gold._MEM_ATOM.finditer(text):
            if atom[0].startswith("$readmem"):
                ref = gold._MEM_FILE.match(text, atom.end())
                _check(
                    ref
                    and gold._MEM_NAME.fullmatch(ref[1])
                    and ".." not in ref[1].split("/"),
                    "unsafe or dynamic memory reference",
                )
                _check(len(edits) < len(unit["images"]), "missing memory image link")
                index = unit["images"][len(edits)]
                name = image(index, ref[1])
                _check(
                    Path(ref[1]).suffix.lower() == Path(name).suffix,
                    "memory file format differs",
                )
                edits.append((ref.start(1), ref.end(1), name))
        _check(len(edits) == len(unit["images"]), "unused archived image link")
        for a, b, name in reversed(edits):
            text = text[:a] + name + text[b:]
        links = iter(unit["includes"])
        absent = object()

        def include(m):
            child = next(links, absent)
            _check(child is not absent, "missing archived include link")
            label = (
                visit(child)
                if child is not None
                else "gold_missing_"
                + hashlib.sha256(m[2].encode()).hexdigest()
                + ".svh"
            )
            return m[1] + '"' + label + '"'

        body = gold._INCLUDE.sub(include, text)
        _check(next(links, absent) is absent, "unused archived include link")
        # Refuse an indirect preprocessor include instead of resolving a path
        # from a package against the verifier's machine.
        _check(
            not re.search(
                r"\x60include\b", gold._MEM_ATOM.sub("", gold._INCLUDE.sub("", body))
            ),
            "nonliteral or unrecorded include in archived source",
        )
        normalized = body.encode("utf8")
        _check(read_local(folder, key) == normalized, f"staged RTL differs at {key}")
        (stage / key).write_bytes(normalized)
        return key

    for n in names:
        visit(n)
    _check(
        len(original) == len(units) and len(assets) == len(bundle["images"]),
        "unreferenced RTL or memory dependency",
    )
    _check(
        b"\n".join(original[n] for n in names) == packed,
        "input.sv differs from ordered original RTL compilation units",
    )
    _check(
        digest.hexdigest() == proof["rtl_sha256"], "raw RTL and image digest mismatch"
    )
    return [stage / n for n in names]


def _sources(out, recipe, proof, temp, *, split=False):
    """Validate the staged file boundaries independently of concatenated input.sv."""
    folder = out / "formal"
    if proof.get("method") == redproof.METHOD:
        config = _read(folder / "gold.recipe.json")
        names = config["roots"]
        _check(
            isinstance(names, list)
            and len(names) == len(recipe["files"])
            and len(set(names)) == len(names) > 0
            and all(re.fullmatch(r"(?:ref_)?gold(?:_[0-9]+)?\.svh?", n) for n in names)
            and config == gold.native_recipe(
                recipe["top"], recipe["parameters"], recipe["defines"], names,
                proof_engine=formal.engine_for(proof),
            ),
            "wrong native reference roots, parameters or defines",
        )
        return _archived_sources(folder, recipe, proof, names, (out / "input.sv").read_bytes(), temp)
    script = (folder / "gold.ys").read_text(encoding="utf8").splitlines()
    # Prior hashes are reproducible without the optional, X-preserving fix
    # for synthesized empty leaves of non-power-of-two address decoders.
    fix = ["setundef -undriven -undef w:*rdmux*"]
    if script[6:7] == fix:
        script = script[:6] + script[7:]
    _check(
        script[2:]
        == [
            "proc",
            "flatten",
            "check -assert",
            "memory_map",
            "opt_clean",
            "opt_expr -keepdc",
            "techmap",
            "dffunmap",
            "simplemap",
            "opt_clean",
            "opt_expr -keepdc",
            "opt_clean",
            "check -assert",
            "write_json gold.json",
        ],
        "reference elaboration commands differ",
    )
    cmd = script[0].split()
    defines = recipe["defines"]
    if isinstance(defines, str):
        defines = [defines]
    if isinstance(defines, dict):
        defines = [k if v is None else f"{k}={v}" for k, v in defines.items()]
    flags = ["-D" + v for v in defines]
    _check(
        cmd[: 2 + len(flags)] == ["read_verilog", "-sv", *flags],
        "wrong proof preprocessor flags",
    )
    names = cmd[2 + len(flags) :]
    _check(
        len(names) == len(recipe["files"])
        and len(set(names)) == len(names) > 0
        and all(re.fullmatch(r"(?:ref_)?gold(?:_[0-9]+)?\.svh?", n) for n in names),
        "wrong number or names of reference RTL files",
    )
    args = script[1].split()
    _check(
        args[:4] == ["hierarchy", "-check", "-top", recipe["top"]]
        and len(args) == 4 + 3 * len(recipe["parameters"])
        and all(k == "-chparam" for k in args[4::3])
        and dict(zip(args[5::3], args[6::3], strict=True))
        == {k: str(v) for k, v in recipe["parameters"].items()},
        "reference top or parameters differ from recipe",
    )
    packed = (out / "input.sv").read_bytes()
    if "source_manifest_sha256" in proof or (folder / "rtl" / "manifest.json").exists():
        return _archived_sources(folder, recipe, proof, names, packed, temp)
    # A user-supplied include may require the original directory hierarchy.
    # Never resolve paths found inside an untrusted package against the host.
    if re.search(rb"(?m)^[ \t]*\x60include\b", packed):
        raise ValueError(
            "input.sv includes headers whose source hierarchy is not bundled"
        )
    stage = temp / "sources"
    stage.mkdir()
    (stage / "input.sv").write_bytes(packed)
    asset_file = folder / "gold.assets.json"
    images = {}
    for info in _read(asset_file) if asset_file.is_file() else []:
        name, rel = info["file"], info["literal"]
        _check(
            re.fullmatch(r"gold_mem_[0-9a-f]{64}\.(hex|mem|memh|memb)", name)
            and re.fullmatch(
                r"(?:[\w .-]+/)*[\w .-]+\.(hex|mem|memh|memb)", rel, re.IGNORECASE
            )
            and ".." not in rel.split("/"),
            "invalid packaged image filename",
        )
        blob = (folder / name).read_bytes()
        _match(info, name, bytes=len(blob), sha256=hashlib.sha256(blob).hexdigest())
        dest = stage / rel
        _check(
            dest.resolve().is_relative_to(stage.resolve())
            and not dest.exists()
            and name not in images,
            "ambiguous packaged image filename",
        )
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blob)
        images[name] = (rel, blob)
    digest = hashlib.sha256()

    def feed(data):
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)

    roots = []
    used = set()
    for name in names:
        original = (folder / name).read_bytes()
        hits = []
        for key, (rel, blob) in images.items():
            quoted = b'"' + key.encode() + b'"'
            if quoted in original:
                hits.append((original.index(quoted), key))
                original = original.replace(quoted, b'"' + rel.encode() + b'"')
        roots.append(original)
        feed(original)
        for _, key in sorted(hits):
            if key not in used:
                feed(images[key][1])
                used.add(key)
    _check(used == images.keys(), "unreferenced packaged memory asset")
    _check(
        b"\n".join(roots) == packed, "input.sv does not match the ordered proof sources"
    )
    _check(digest.hexdigest() == proof["rtl_sha256"], "reference RTL digest mismatch")
    if split:
        for i, original in enumerate(roots):
            (stage / f"source_{i}.sv").write_bytes(original)
        return [stage / f"source_{i}.sv" for i in range(len(roots))]
    return stage / "input.sv"


def _smt_replay(folder, p, graph, temp, offset):
    """Only legacy Yosys/Z3 artifacts require the optional SMT runtime."""
    import z3

    physical = formal._read_graph(graph)
    reference = gold.decode(
        _read(folder / "gold.json")["modules"][p["top"]], physical.state.keys()
    )
    formal._interfaces(reference, physical)
    # Recreate the full query from the saved gold and physical DAG. A stale
    # but satisfiability-equivalent SMT file (even a constant false query)
    # does not establish that the intended endpoints were actually proved.
    rebuilt_dir = temp / "archived-reference"
    rebuilt_dir.mkdir()
    evidence = {}
    formal._miter(
        z3,
        reference,
        physical,
        rebuilt_dir,
        evidence,
        60_000,
        8,
        graph.get("positions", {}),
    )
    _match(evidence, "archived gold equivalence", status="PROVED", checked_bits=offset)
    for name in ("equations", "symbolic_variables", "undef_sources"):
        _match(p, "formal query", **{name: evidence[name]})
    solver = z3.Solver()
    solver.set(timeout=60_000)
    solver.from_string((folder / "proof.smt2").read_text(encoding="utf8"))
    # SMT pretty-printing can change local let identifiers between processes.
    # Compare parsed Boolean syntax, not source-byte identity of those names.
    expected = z3.parse_smt2_string(
        (rebuilt_dir / "proof.smt2").read_text(encoding="utf8")
    )
    assertions = solver.assertions()
    _check(
        len(assertions) == len(expected)
        and all(z3.eq(a, b) for a, b in zip(assertions, expected, strict=True)),
        "saved SMT miter differs from the reconstructed RTL and physical graph",
    )
    _check(solver.check() == z3.unsat, "saved SMT miter did not replay UNSAT")


def _proof(out, r, layout, recipe, temp, reprove=False, *, rtl=False, replay=None):
    folder = out / "formal"
    p = _read(folder / "equivalence.json")
    _check(r["formal"] == p, "report and formal/equivalence.json disagree")
    engine = formal.engine_for(p, recipe.get("proof_engine"))
    native = engine != "yosys-z3"
    if engine == "redproof-native":
        _check(
            recipe.get("proof_engine") == engine
            and recipe.get("reference_engine", gold.SELF_ENGINE) == gold.SELF_ENGINE,
            "native RTL proof is not bound to the requested parser",
        )
    elif "reference_engine" in recipe:
        _check(recipe["reference_engine"] == p.get("reference_engine"), "reference parser differs")
    if not native:
        _match(p, "SMT proof", miter_sha256=_hash(folder / "proof.smt2"))
    n = len(layout["registers"])
    width = len(layout["outputs"])
    _match(
        p,
        "formal",
        status="PROVED",
        top=r["top"],
        clock=layout["clock"],
        scope="single_clock_induction" if n else "combinational",
        state_bits=n,
        data_bits=len(layout["inputs"]) - int(bool(layout["clock"])),
        output_bits=width,
        checked_bits=width + n,
        reference_json_sha256=_hash(folder / "gold.json"),
    )
    offset = 0
    for part in p["partitions"]:
        _match(part, "formal partition", first=offset, result="unsat")
        _check(
            type(part["count"]) is int and part["count"] > 0, "empty formal partition"
        )
        offset += part["count"]
    _check(offset == p["checked_bits"], "incomplete formal endpoint coverage")
    src = _sources(out, recipe, p, temp, split=rtl)
    graph = _read(out / "physical.json")
    # Carry the large array / ROM cone strategy into the temporary
    # directory. Keep the time limit local to this verifier. Every
    # resolution step and every endpoint must still be checked.
    use_cuts = native and (
        bool(layout.get("program_rom")) or formal.compact_cuts(r.get("core") or {}, n)
    )
    budget = 600_000 if use_cuts else 60_000
    if native:
        formal.replay_redproof(
            folder,
            graph,
            p,
            src,
            parameters=recipe["parameters"],
            defines=recipe["defines"],
            timeout_ms=budget,
        )
    else:
        _smt_replay(folder, p, graph, temp, offset)
    if reprove or rtl:
        fresh = formal.prove(
            src,
            r["top"],
            graph,
            temp / "reproof",
            parameters=recipe["parameters"],
            defines=recipe["defines"],
            timeout_ms=budget,
            proof_engine=engine,
            cut_lemmas=use_cuts,
        )
        if fresh["status"] != "PROVED":
            note = (
                " The bundled input.sv concatenates multiple compilation units. Check "
                "macros, names and include scopes against the original file list."
                if len(recipe["files"]) > 1
                else ""
            )
            raise ValueError(
                f"fresh proof {fresh['status']}: {fresh.get('reason', 'mismatch against original RTL')}.{note}"
            )
        _match(
            fresh,
            "fresh miter",
            physical_graph_sha256=p["physical_graph_sha256"],
            checked_bits=offset,
        )
        if native:
            _match(
                fresh,
                "fresh RedProof target",
                method=redproof.METHOD,
                proof_engine=engine,
                reference_json_sha256=p["reference_json_sha256"],
                miter_sha256=p["miter_sha256"],
            )
        if rtl:
            # Both the original and fresh reference have now been proved
            # against the same physical target, even across Yosys versions.
            rebuilt = fresh["reference_json_sha256"]
            identical = rebuilt == p["reference_json_sha256"]
            if replay is not None:
                replay.update(
                    status="PROVED",
                    roots=len(src),
                    source="rededa/rtl-1"
                    if "source_manifest_sha256" in p
                    else "legacy-ordered-files",
                    rtl_sha256=p["rtl_sha256"],
                    rebuilt_reference_sha256=rebuilt,
                    reference_match="byte-identical" if identical else "equivalent",
                    checked_bits=offset,
                    reference=fresh["reference"],
                    solver=fresh["solver"],
                    miter_sha256=fresh["miter_sha256"],
                )
    return p["physical_graph_sha256"]


def _program(out, r, layout):
    clock = layout["clock"]
    inputs = layout["inputs"]
    regs = layout["registers"]
    _check(
        bool(regs) == bool(clock) and (not clock or list(inputs)[-1] == clock),
        "clock must be the last switch on a sequential design",
    )

    def pos(p):
        return " ".join(map(str, p))

    expected = [f"wait {r['period_gt']}"]
    for role, pins in (("in", inputs), ("out", layout["outputs"])):
        expected.extend(role + " " + pos(p) for p in pins.values())
    expected.extend("probe " + pos(c["pos"]) for c in layout["cells"])
    if clock:
        expected.append("clock " + pos(inputs[clock]))
        if layout.get("clock_link"):
            from rededa.verify.clockline import watches
            expected.extend("watch " + pos(p) for p in watches(layout))
        receivers = {
            tuple(e["destination"]): e["receiver"]
            for e in layout["events"]
            if e["kind"] in ("column", "wall")
        }
        for register in regs.values():
            q = register["q"]
            expected.append(
                "state "
                + pos(
                    q
                    if "sram" in layout or "memories" in layout
                    or register.get("storage") in ("locked_repeater", "copper_bulb")
                    else receivers[tuple(q)]
                )
            )
    if "initial_state" in layout:
        expected.append("init " + "".join(str(layout["idle_state"][k]) for k in regs))
    v = _read(out / "vectors.json")
    q = _read(out / "states.json")
    _check(len(q) == len(v) == r["vectors"] > 0, "wrong vector count")
    if r.get("return_to_initial", r["return_to_zero"]):
        v.append(v[0])
        q.append(q[0])
    _check(len(v) == r["game"]["vectors_per_run"], "inconsistent sample count")
    cases = []
    for (a, b), state in zip(v, q, strict=True):
        expected.append(f"test {a or '-'} {b}" + (" " + state if clock else ""))
        cases.append((a, b, state))
    _check(
        expected == (out / "test.txt").read_text(encoding="utf-8-sig").splitlines(),
        "test.txt differs from the physical probe map or expected vectors",
    )
    # Independently execute the reference saved in gold.json. This also
    # checks that a positive edge had its own input setup sample.
    interface = SimpleNamespace(
        clock=clock,
        inputs=[k for k in inputs if k != clock],
        outputs=layout["outputs"],
        state=regs,
    )
    oracle = patterns.Oracle(out, r["top"], interface)
    idle = layout.get("idle_state", {})
    _check(
        idle.keys() <= regs.keys()
        and all(type(value) is int and value in (0, 1) for value in idle.values())
        and "".join(str(idle.get(k, 0)) for k in regs) == oracle.initial,
        "unexpected power-on state for the hardware program",
    )
    idle_y = oracle.step("0" * oracle.n, oracle.initial)[0]
    _match(
        layout,
        "power-on contract",
        idle_outputs=dict(zip(layout["outputs"], map(int, idle_y), strict=True)),
    )
    prog = oracle.drive([a for a, _, _ in cases])
    _check(
        all(
            (a, b, s) == (drive, response, qs)
            for (a, b, s), (drive, response), qs in zip(
                cases, prog.vectors, prog.states, strict=True
            )
        ),
        "test vectors disagree with the independent RTL oracle",
    )
    _check(prog.edges == r["clock_edges"], "clock edge count mismatch")
    if r["coverage"] == "exhaustive":
        _check(
            not clock and len({a for a, b in v}) == r["vectors"] == 1 << len(inputs),
            "non-exhaustive input sequence marked exhaustive",
        )
    return cases


def _readback(path, coords, expected_digest):
    """Reconstruct the snapshot from Java's block-state strings independently."""
    states = {}
    count = 0
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            pos, raw = line.strip().split(" Block{minecraft:")
            point = tuple(map(int, pos.split(", ")))
            count += 1
            if point in coords:
                _check(point not in states, f"{path.name}: duplicate block at {point}")
                states[point] = anvil._state(*anvil._parse(raw.replace("}", "")))
    _check(states.keys() == coords, f"{path.name}: incomplete core readback")
    digest = hashlib.sha256()
    for (x, y, z), state in sorted(states.items()):
        digest.update(f"{x},{y},{z} {state}\n".encode())
    _check(
        digest.hexdigest() == expected_digest,
        f"{path.name}: Java and Anvil states differ",
    )
    return count


def _construction(out, r, layout, temp, proof_hash):
    top = r["top"]
    coords = {tuple(row[:3]) for row in layout["blocks"]}
    blocks = len(coords)
    low = [min(p[k] for p in coords) for k in range(3)]
    high = [max(p[k] for p in coords) for k in range(3)]
    size = [b - a + 1 for a, b in zip(low, high, strict=True)]
    area = size[0] * size[2]
    materials = Counter(
        row[3].split("[", 1)[0].removeprefix("minecraft:") for row in layout["blocks"]
    )
    counts = {
        "blocks": blocks,
        "area": area,
        "size": size,
        "volume": area * size[1],
        "stages": len(layout["stages"]) - 1,
    }
    contract = layout.get("format")
    _check(contract in ("weave/2", "weave/3"), "unsupported physical layout")
    _match(layout, "layout", low=low, high=high, size=size, top=top)
    _match(
        r,
        "report",
        **counts,
        format=contract,
        materials=dict(materials),
        clock=layout["clock"],
        registers=len(layout["registers"]),
        vias=len(layout["vias"]),
        drc_errors=0,
        max_dust=0,
    )
    _match(r["core"], "selected core", **counts, delay_rt=r["delay_rt"])
    _check(
        "redstone_wire" not in materials and blocks == len(layout["blocks"]),
        "dust or duplicate coordinates in Weave 3 layout",
    )
    _match(
        r["game"],
        "release",
        blocks_checked=blocks,
        pretest_image=True,
        world_graph_match=True,
    )
    _check(layout.get("pads"), "published package lacks an external pin map")
    # qualify.audit_world writes only into the separate scratch directory.
    qualify.audit_world(out, out / (top + ".zip"), dest=temp)
    fresh = _read(temp / "audit.json")
    original = _read(out / "audit.json")
    _match(
        fresh,
        "archive audit",
        status="PASS",
        blocks_checked=blocks,
        netlist_match=True,
        difference_count=0,
        physical_graph_sha256=proof_hash,
    )
    for key in (
        "status",
        "snapshot_sha256",
        "physical_graph_sha256",
        "netlist_match",
        "blocks_checked",
        "idle",
        "difference_count",
        "differences",
        "versions",
        "box",
    ):
        _check(original[key] == fresh[key], f"archived audit differs at {key}")
    pins = _read(temp / "pin-audit.json")
    _match(pins, "physical pins", status="PASS", contacts=len(layout["pads"]))
    if (out / "pin-audit.json").is_file():
        _check(
            pins == _read(out / "pin-audit.json"), "pin map differs from actual wiring"
        )
    for prev in (original, r["game"]):
        if "pads" in prev:
            _check(
                prev["pads"] == fresh["pads"], "recorded pad audit differs from archive"
            )
    commands = (out / "place.mcfunction").read_text(encoding="utf-8-sig").splitlines()
    all_commands = commands
    count = len(commands) - commands.count("# @settle")
    if "display" in layout:
        frame = _read(temp / "frame-audit.json")
        _check(
            frame == _read(out / "frame-audit.json")
            and fresh["display_verified"] is True,
            "recorded exhibit audit differs from archive",
        )
        generated = showcase.replay(out, layout)
        decor = generated["commands"]
        _check(
            generated["stats"] == layout["display"] == r["display"]
            and commands[: len(decor)] == decor,
            "exhibit instructions or statistics differ from layout",
        )
        commands = commands[len(decor) :]
    # Preserve startup order as well as membership. A bulb installed before
    # the first settle barrier can capture a transient as persistent state.
    packed = any(e["kind"] == "column" or e.get("folded") for e in layout["events"])
    late = set()
    for register in [
        *layout["registers"].values(),
        *layout.get("captures", {}).values(),
    ]:
        if register.get("storage")=="copper_bulb":
            continue
        x, y, z = register["d"]
        late.add(
            tuple(register["slave"])
            if "sram" in layout or "memories" in layout or register.get("storage")=="locked_repeater"
            else (x, y - 1, z)
            if packed
            else (x - 1, y, z)
        )
    seed = {
        tuple(layout["registers"][name]["slave"])
        for name, bit in layout.get("initial_state", {}).items() if bit and "slave" in layout["registers"][name]
    }
    first, presets, last = [], [], []

    def order(row):
        x, y, z, b, *_ = row
        return emission.layer(b), -y if b.startswith("observer") else y, x, y, z

    for x, y, z, b, *_ in sorted(layout["blocks"], key=order):
        target = last if emission.layer(b) == 6 or (x, y, z) in late else first
        if (x, y, z) in seed:
            target = presets
        target.append(f"setblock {x} {y} {z} minecraft:{b}")
    for batch in (presets, last):
        if batch:
            first.extend(["# @settle", *batch])
    _check(
        commands == first,
        "construction file has missing, extra or misordered commands",
    )
    # A laboratory reload may acquire missing tickets on its own. A player
    # opening this ZIP without Fabric must already have the entire footprint.
    with zipfile.ZipFile(out / (top + ".zip")) as z:
        root = z.namelist()[0].split("/", 1)[0]
        member = (
            root + "/dimensions/minecraft/overworld/data/minecraft/chunk_tickets.dat"
        )
        _check(member in z.namelist(), "missing persistent Overworld chunk tickets")
        tickets = _nbt(z, member)["data"]["tickets"]
        chunks = evidence_audit.check_tickets(all_commands, tickets)
    fresh["forced_chunks"] = chunks
    inspected = _readback(out / "readback.txt", coords, fresh["snapshot_sha256"])
    fab = _read(out / "fab_status.json")
    _match(
        fab,
        "fabrication",
        status="PASS",
        errors=0,
        phase="FINISHED",
        build_only=True,
        reload=False,
        chunks=chunks,
        added_tickets=chunks,
        keep_chunks=True,
        commands_placed=count,
        inspected_positions=inspected,
        q_bits=r["registers"],
        total_vectors=r["game"]["vectors_per_run"],
        vector=-1,
    )
    idle = fresh["idle"]
    initial = tuple(
        "".join(str(idle[k][name]) for name in layout[k])
        for k in ("inputs", "outputs", "registers")
    )
    _initial(out / "initial.csv", initial, fab)
    return initial, coords, fresh


def _initial(path, start, status):
    a, b, q = start
    rows = list(_rows(path))
    _check(len(rows) == 1, f"{path.name}: expected one initial reading")
    row = rows[0]
    _match(
        row,
        path.name,
        status="PASS",
        inputs=a,
        observed=b,
        observed_q=q,
        clock="0" if q else "",
        pending_ticks="0",
    )
    _check(
        int(row["quiet_gt"]) >= status["quiet_ticks"]
        and int(row["settled_gt"]) >= status["min_ticks"],
        f"{path.name}: unsettled initial state",
    )
    return int(row["tick"])


def _trial(out, run, cases, initial, prediction, chunks):
    """Require every physical bit, timing window and activity sample in order."""

    def rows(kind):
        return _rows(out / (run + kind + ".csv"))

    count = qualify.verify_trace(out, run)
    _check(count == len(cases), f"{run}: different number of samples")
    meta = _read(out / (run + "_status.json"))
    _match(
        meta,
        run,
        status="PASS",
        phase="FINISHED",
        detail="complete",
        errors=0,
        total_vectors=count,
        vector=count - 1,
        reload=True,
        build_only=False,
        commands_placed=0,
        chunks=chunks,
        added_tickets=0,
        keep_chunks=True,
        q_bits=len(initial[2]),
    )
    config = _read(out / "lab.json")
    _match(config, "laboratory setup", forceChunks=True, keepChunks=True)
    for key, attr in (
        ("maxTicks", "max_ticks"),
        ("minTicks", "min_ticks"),
        ("quietTicks", "quiet_ticks"),
        ("dynamic", "dynamic"),
        ("settleTicks", "settle_ticks"),
    ):
        if key in config:
            _match(meta, run, **{attr: config[key]})
    startup_path = out / (run + "_initial.csv")
    previous = _initial(startup_path, initial, meta)
    startup = next(_rows(startup_path))
    probe_digest = hashlib.sha256()
    events = []
    lines = zip(
        cases,
        rows(""),
        rows("_states"),
        rows("_timing"),
        rows("_activity"),
        strict=True,
    )
    for i, ((a, b, q), sample, state, timing, activity) in enumerate(lines):
        label = f"{run} vector {i}"
        tick = sample["tick"]
        _match(sample, label, status="PASS", inputs=a, observed=b, expected=b)
        _match(
            state,
            label,
            status="PASS",
            vector=str(i),
            inputs=a,
            clock=a[-1] if q else "",
            expected_q=q,
            observed_q=q,
            tick=tick,
            q_checked="true" if q else "false",
        )
        power = sample["cell_power_hex"]
        prediction.check_probe(i, power, label)
        probe_digest.update(power.encode("ascii"))
        _match(
            timing,
            label,
            vector=str(i),
            sample_tick=tick,
            pending_ticks="0",
            status="PASS",
            start_tick=str(previous + 1),
            changes=activity["changes"],
        )
        elapsed = int(timing["elapsed_gt"])
        quiet = int(timing["quiet_gt"])
        _check(
            int(tick) == previous + 1 + elapsed
            and meta["min_ticks"] <= elapsed <= meta["max_ticks"]
            and meta["quiet_ticks"] <= quiet <= elapsed,
            f"{label}: invalid sample window",
        )
        m = {k: int(v) for k, v in activity.items()}
        changes = m["changes"]
        last = m["until_last_change_gt"]
        _check(
            m["vector"] == i
            and all(v >= 0 for k, v in m.items() if k != "until_last_change_gt")
            and (last == -1 if changes == 0 else last >= 0)
            and elapsed - quiet == max(0, last)
            and m["max_changes_per_gt"] <= changes
            and m["dust_changes"] == m["dust_neighbor_calls"] == 0
            and sum(v for k, v in m.items() if k.endswith("_changes")) <= changes,
            f"{label}: inconsistent activity",
        )
        prediction.check_activity(i, m, label)
        events.extend(
            [
                (str(i), timing["start_tick"], "DRIVE", a),
                (str(i), tick, "SAMPLE", f"PASS elapsed={elapsed} quiet={quiet}"),
            ]
        )
        previous = int(tick)
    _match(meta, run, tick=previous)
    evidence_audit.check_events(
        rows("_events"), prediction, events, startup, chunks, run
    )
    summary = qualify.measure(out / (run + "_activity.csv"))
    return summary, probe_digest.hexdigest()


def _memory(out, r, layout, cases, coords, prediction, chunks):
    """Replay the addressable word model, then verify the zero-write reload."""
    info = _read(out / "memory.json")
    summary = _read(out / "retention/summary.json")
    game = r["game"]
    key = game["lab"]
    _check(summary == game["retention"], "SRAM retention summary differs from report")
    depth, width = info["depth"], info["width"]
    _match(layout["sram"], "SRAM dimensions", words=depth, bits=width)
    _check(
        depth * width == r["registers"] and info["vectors"] == len(cases),
        "SRAM shape mismatch",
    )
    model = memrtl.observations(depth, width, profile=info["profile"])
    writes = 0
    for expected, raw, case in zip(
        model, _rows(out / "workload.csv"), cases, strict=True
    ):
        _check(
            raw == {k: str(v) for k, v in asdict(expected).items()}
            and case == (expected.drive, expected.expected, expected.expected_q),
            f"SRAM workload mismatch at {expected.vector}",
        )
        writes += expected.rising * expected.write_enable
    _match(
        info,
        "memory workload",
        writes=writes,
        edges=r["clock_edges"],
        reload_reads=depth,
    )
    _match(r, "write count", writes=writes)
    script, sweep, order, prior = retention._program(out, layout, info)
    _check(prior == len(cases), "wrong pre-retention vector count")
    signature = info["final_q"]
    _match(
        summary,
        "SRAM retention",
        status="PASS",
        game="Java 26.4",
        depth=depth,
        width=width,
        readback=depth,
        vectors=depth + 1,
        state_bits=depth * width,
        set_bits=signature.count("1"),
        final_q=signature,
        retained_words=info["retained_words"],
        clock_edges=0,
        writes=0,
        source_take="reloaded_" + key,
        reload_take="retained_" + key,
        evidence="retention/" + key,
    )
    stage = out / "retention" / key
    _check(
        (stage / "test.txt").read_text(encoding="ascii") == script
        and _read(stage / "probe-order.json") == order,
        "incorrect reload-only program",
    )
    for name in ("test.txt", "initial.csv", "status.json", "states.csv"):
        same = out / ("reloaded_" + name if name != "test.txt" else name)
        _check(
            _hash(stage / ("prior_" + name)) == _hash(same),
            f"retention: prior {name} mismatch",
        )
    for name in ("memory.json", "readback.csv", "place.mcfunction"):
        _check(
            _hash(stage / name) == _hash(out / name),
            f"retention: copied {name} mismatch",
        )
    _retained(stage, sweep, summary, layout, r, coords, prediction, chunks)
    return {"writes": writes, "readback": depth, "set_bits": signature.count("1")}


def _retained(stage, sweep, summary, layout, r, coords, prediction, chunks):
    _check(
        retention._verify_evidence(stage, sweep) == len(sweep),
        "incomplete retention observations",
    )
    cold = prediction.circuit.predict(sweep, sweep[0], retained=prediction.retained)
    _trial(stage, "retained", sweep, sweep[0], cold, chunks)
    idle = {
        k: dict(zip(layout[k], map(int, bits), strict=True))
        for k, bits in zip(("inputs", "outputs", "registers"), sweep[0], strict=True)
    }
    for kind in ("before", "after"):
        audit = _read(stage / (kind + ".json"))
        sha = summary[kind + "_sha256"]
        _match(
            audit,
            kind,
            status="PASS",
            difference_count=0,
            blocks_checked=r["blocks"],
            snapshot_sha256=sha,
        )
        _match(audit["idle"], kind, pending_ticks=0, **idle)
    _check(
        summary["identical_snapshots"] is True
        and summary["before_sha256"] == summary["after_sha256"],
        "SRAM state changed during read-only sweep",
    )
    _readback(stage / "retained_readback.txt", coords, summary["after_sha256"])


def _cold_plan(out, r, layout, cases):
    """Reject a bad retention program before it can exercise hardware."""
    program = _read(out / "cold-program.json")
    q = program["final_q"]
    samples = program["samples"]
    size = len(layout["inputs"])
    _check(
        samples
        and samples[0] == samples[-1] == list(cases[-1])
        and samples[0][0] == "0" * size
        and q == cases[-1][2],
        "cold reload does not start and end at the final parked state",
    )
    circuit = SimpleNamespace(
        clock=layout["clock"],
        inputs=[n for n in layout["inputs"] if n != layout["clock"]],
        outputs=layout["outputs"],
        state=layout["registers"],
    )
    oracle = patterns.Oracle(out, r["top"], circuit)
    for i, (a, y, state) in enumerate(samples):
        _check(
            len(a) == size
            and not set(a) - set("01")
            and a.endswith("0")
            and state == q,
            f"cold read {i} changes the clock or retained state",
        )
        _check(oracle.step(a[:-1], q)[0] == y, f"cold read {i} disagrees with RTL")
    return q, samples


def _cold(out, r, layout, cases, coords, prediction=None, chunks=None):
    """Replay read-only samples against the last measured Q of the primary run."""
    q, samples = _cold_plan(out, r, layout, cases)
    game = r["game"]
    key = game["lab"]
    stage = out / "cold" / key
    summary = _read(stage / "summary.json")
    _check(game["cold_reload"] == summary, "cold summary differs from report")
    _match(
        summary,
        "cold reload",
        status="PASS",
        vectors=len(samples),
        final_q=q,
        set_bits=q.count("1"),
        writes=0,
        clock_edges=0,
        source_take="reloaded_" + key,
        reload_take="cold_" + key,
        evidence="cold/" + key,
    )
    commands = [
        s
        for s in (out / "test.txt").read_text(encoding="ascii").splitlines()
        if not s.startswith("test ")
    ]
    commands.extend("test " + " ".join(row) for row in samples)
    _check(
        (stage / "test.txt").read_text(encoding="ascii").splitlines() == commands
        and _hash(stage / "place.mcfunction") == _hash(out / "place.mcfunction"),
        "cold reload program or placement mismatch",
    )
    if prediction is None:
        # Standalone cold-audit entry point. The full program is necessary
        # to reconstruct the hidden sample bank at the time of the save.
        initial = tuple(
            "0" * len(layout[k]) for k in ("inputs", "outputs", "registers")
        )
        prediction = evidence_audit.Circuit(layout).predict(
            _program(out, r, layout), initial
        )
    if chunks is None:
        chunks = len(
            evidence_audit.required_chunks(
                (stage / "place.mcfunction")
                .read_text(encoding="utf-8-sig")
                .splitlines()
            )
        )
    _retained(stage, samples, summary, layout, r, coords, prediction, chunks)
    return {
        "vectors": len(samples),
        "set_bits": q.count("1"),
        "state_bits": len(q),
        "writes": 0,
        "clock_edges": 0,
    }


def _assembly(out, r, layout):
    _match(
        r,
        "master counts",
        macro_instances=len(layout["instances"]),
        masters=len({i["master"] for i in layout["instances"]}),
        core_box=layout["core"],
        die=layout["die"],
    )
    floor = _read(out / "floorplan.json")
    _match(
        floor,
        "floorplan",
        name=r["top"],
        kind="chip",
        instances=layout["instances"],
        core=layout["core"],
        die=layout["die"],
        nets=layout["nets"],
        obstructions=layout["keepouts"],
    )
    _match(
        _read(out / "netlist.json"),
        "hierarchical netlist",
        instances=layout["instances"],
    )
    blocks = anvil.read_blocks(
        out / (r["top"] + ".zip"), tuple(layout["low"]), tuple(layout["high"]), margin=0
    )
    checked = macrocheck.verify(out, layout, blocks)
    if (out / "macro-audit.json").is_file():
        _check(
            checked == _read(out / "macro-audit.json"),
            "archived master correspondence differs",
        )
    return {k: v for k, v in checked.items() if k != "detail"}


def _verify(out, temp, installed, reprove, rtl=False, *, publishing=False):
    report = _read(out / "report.json")
    game = report["game"]
    top = report["top"]
    _check(re.fullmatch("[a-zA-Z_][a-zA-Z0-9_]*", top), "invalid top module name")
    _match(game, "game", status="PASS", game="Java 26.4")
    _check(
        re.fullmatch("[a-zA-Z0-9_-]{1,64}", game["lab"]),
        "invalid measurement identifier",
    )
    layout = _read(out / "layout.json")
    recipe = _read(out / "recipe.json")
    _match(recipe, "recipe", top=top, display="display" in layout)
    archive = _archive(out, top, game, layout, installed)
    replay = {}
    digest = _proof(out, report, layout, recipe, temp, reprove, rtl=rtl, replay=replay)
    cases = _program(out, report, layout)
    initial, coords, audit = _construction(out, report, layout, temp, digest)
    runs = game["runs"]
    _check(1 <= len(runs) <= 20, "missing or excessive reload trials")
    wanted = [
        "reloaded" if i == len(runs) - 1 else "placed" if i == 0 else f"repeat_{i}"
        for i in range(len(runs))
    ]
    _check(runs == wanted, "incomplete or incorrectly ordered reload trial list")
    recorded = {
        p.stem
        for p in out.glob("*.csv")
        if re.fullmatch(r"placed|reloaded|repeat_[0-9]+", p.stem)
    }
    _check(recorded == set(runs), "unreported or missing run trace")
    chunks = audit["forced_chunks"]
    prediction = evidence_audit.Circuit(layout).predict(cases, initial)
    probe_hashes = set()
    activity = {}
    for run in runs:
        stats, probe = _trial(out, run, cases, initial, prediction, chunks)
        probe_hashes.add(probe)
        activity[run] = stats
    _check(len(probe_hashes) == 1, "internal probe readings differ between loads")
    _check(
        activity["reloaded"] == report["activity"],
        "recorded activity totals differ from reloaded CSV",
    )
    result = {
        "top": top,
        "directory": out.name,
        "status": "PASS",
        "archive": archive,
        "formal": "PROVED" if reprove or rtl else (
            "REDPROOF_UNSAT" if report["formal"].get("method") == redproof.METHOD else "SMT_UNSAT"
        ),
        "blocks": len(coords),
        "pins": audit["pads"]["contacts"],
        "nc": audit["pads"]["nc"],
        "samples": len(cases),
        "runs": runs,
        "physical_graph_sha256": digest,
        "snapshot_sha256": audit["snapshot_sha256"],
        "activity": activity,
        "forced_chunks": chunks,
        "settled_probe_readings": len(runs) * len(cases) * len(layout["cells"]),
    }
    if rtl:
        result["rtl"] = replay
    if (
        layout.get("oscillator")
        or (out / "osc.json").is_file()
        or game.get("autonomous")
    ):
        spec = _read(out / "osc.json")
        _match(
            _read(out / "osc-status.json"),
            "autonomous reload",
            chunks=chunks,
            added_tickets=0,
            keep_chunks=True,
        )
        clock = (bankaudit if spec.get("mode") == "aperture" else clockaudit).verify(
            out
        )
        if (out / "clock-audit.json").exists():
            _check(
                clock == _read(out / "clock-audit.json"),
                "committed clock evidence differs",
            )
        result["clock"] = clock
    if layout.get("program_rom"):
        from rededa.program_readback import readback
        saved = readback(out, archive=out / (top + ".zip"))
        observed = result.get("clock", {}).get("program_rom", {})
        _check(
            saved["status"] == observed.get("status") == "PASS"
            and saved["hex_sha256"] == observed["program_sha256"]
            and saved["archive_sha256"] == archive["sha256"],
            "saved program and in-world ROM reads differ",
        )
        result["program_readback"] = saved
    if layout.get("instances"):
        result["macros"] = _assembly(out, report, layout)
        if layout.get("memories"):
            result["cold_reload"] = _cold(
                out, report, layout, cases, coords, prediction, chunks
            )
        else:
            _check(
                not game.get("cold_reload") and not layout["registers"],
                "unexpected cold memory evidence",
            )
    elif layout.get("sram") or (out / "memory.json").is_file() or game.get("retention"):
        result["retention"] = _memory(
            out, report, layout, cases, coords, prediction, chunks
        )
    if layout.get("macro", {}).get("kind") == "ROM":
        words = [
            int(w, 16)
            for w in (out / "image.hex").read_text(encoding="ascii").splitlines()
        ]
        _check(len(words) == layout["macro"]["depth"], "ROM image depth mismatch")
        for i, (a, b, _) in enumerate(cases[: report["vectors"]]):
            want = words[i] if i < len(words) else 0
            _check(
                a == patterns.word(i, len(a)) and b == patterns.word(want, len(b)),
                f"image.hex mismatch at address {i}",
            )
    # An older package may not have an aggregate receipt. If present,
    # verify the archived seal as well as the independently replayed data.
    # During initial publication the first (offline) receipt is superseded
    # only *after* the archive and all the independent traces have passed.
    receipt = out / "closure.json"
    frozen = out / "signoff.json"
    _check(
        receipt.is_file() == frozen.is_file() or (publishing and frozen.is_file()),
        "missing frozen signoff or closure receipt",
    )
    if "source_manifest_sha256" in report["formal"]:
        _check(frozen.is_file(), "missing signoff for source-archived project")
    from rededa import closure

    current = closure.implementation(
        out, report, layout, recipe, legacy_unsealed=not frozen.is_file(),
        reprove_socket=bool(rtl or reprove),
    )
    direct = (layout.get("program_rom") or {}).get("direct")
    if layout.get("program_rom"):
        _check(result["program_readback"]["assembly"] == current["program_rom"]["assembly"],
               "assembly readback differs from the signed socket")
    if direct:
        # implementation() re-extracts the real lift devices and replays the
        # independent open proof. --rtl/--reprove additionally solve it afresh.
        result["program_rom"] = current["program_rom"]
        closure.direct_readback(current, result)
        if rtl:
            replay["socket"] = current["program_rom"]["socket"]
    if "phase" in current:
        if rtl or reprove:
            from rededa.phase_proof import audit_project
            audit_project(out, recipe, replay=True)
        result["phase"] = current["phase"]
    if frozen.is_file():
        contract = _read(frozen)
        _check(
            contract == current,
            "frozen implementation differs from recomputed physical signoff",
        )
    else:
        result["closure"] = "LEGACY_UNSEALED"
    if receipt.is_file():
        data = _read(receipt)
        if data.get("status") == "CLOSED":
            from rededa import coverage

            _match(
                data,
                "signoff receipt",
                format="rededa/closure-1",
                game="PASS",
                top=top,
                archive_sha256=archive["sha256"],
                snapshot_sha256=audit["snapshot_sha256"],
                signoff_sha256=_hash(out / "signoff.json"),
                loads=len(runs),
                sampled_vectors=len(runs) * len(cases),
            )
            _match(
                contract,
                "frozen implementation",
                physical_graph_sha256=digest,
                area=report["area"],
                volume=report["volume"],
                blocks=len(coords),
                samples_per_load=len(cases),
            )
            _match(
                data,
                "frozen checks",
                **{k: v for k, v in contract.items() if k != "bindings"},
            )
            for field in ("clock", "cold_reload", "retention"):
                _check(
                    data.get(field) == result.get(field),
                    "different receipt evidence: " + field,
                )
            if direct:
                _check(
                    data.get("program_readback")
                    == {k: v for k, v in result["program_readback"].items() if k != "words"},
                    "saved ROM readback differs from closure receipt",
                )
            if data.get("memory_coverage") or (out / "coverage.json").exists():
                cov = coverage.analyze(out, mode="game")
                _check(
                    cov == _read(out / "coverage.json"),
                    "memory coverage report changed",
                )
                _match(
                    data,
                    "memory coverage",
                    memory_coverage=dict(mode="game", **cov["summary"]),
                )
            result["closure"] = "CLOSED"
        else:
            _check(
                publishing
                and data.get("game") == "RUNNING"
                and data.get("status") == "LAYOUT_PROVED",
                "unverified closure receipt",
            )
    return result


def verify(out, *, installed=False, reprove=False, rtl=False, _publishing=False):
    """Check one released project and return JSON-ready measurements."""
    out = Path(out).resolve()
    try:
        from rededa.verify import device_lab
        backend = (device_lab.backend(_read(out / "report.json").get("format"))
                   if (out / "design.json").is_file() else None)
        if backend is not None:
            board,_,report=backend.verify(out,published=True)
            if reprove:
                from rededa import formal
                with tempfile.TemporaryDirectory(prefix="device-reprove-") as work:
                    result=formal.prove(out/"input.sv",board.top,device_lab.read(out,"physical.json"),Path(work))
                    _check(result["status"]=="PROVED","device reproof failed")
            summary=device_lab.summary(report)
            if installed:
                summary["archive"]=device_lab.validate_archive(out,report["game"],True)
            return summary
        with tempfile.TemporaryDirectory(prefix="rededa-verify-v2-") as temp:
            return _verify(
                out, Path(temp), installed, reprove, rtl, publishing=_publishing
            )
    except (
        ValueError,
        TypeError,
        IndexError,
        KeyError,
        AttributeError,
        RuntimeError,
        OverflowError,
        OSError,
        EOFError,
        csv.Error,
        zipfile.BadZipFile,
        ImportError,
    ) as exc:
        raise ValueError(f"{out.name}: {exc}") from exc
    except Exception as exc:
        if not type(exc).__module__.startswith("z3"):
            raise
        raise ValueError(f"{out.name}: {exc}") from exc


def _select(names):
    projects = []
    skipped = []
    for name in names or [BUILDS]:
        folder = Path(name)
        if not folder.exists() and folder.name == str(folder):
            folder = BUILDS / folder
            if not folder.exists():
                matches = []
                for report in BUILDS.glob("*/report.json"):
                    meta = _read(report)
                    if (
                        meta.get("top") == str(name)
                        and meta.get("game", {}).get("status") == "PASS"
                    ):
                        matches.append(report.parent)
                _check(
                    len(matches) <= 1, f"multiple builds of {name}, specify a directory"
                )
                if matches:
                    folder = matches[0]
        folder = folder.resolve()
        if (folder / "report.json").exists() or list(folder.glob("*.zip")):
            projects.append(folder)
            continue
        _check(folder.is_dir(), f"missing project or collection {folder}")
        start = len(projects)
        for child in sorted(folder.iterdir()):
            if not child.is_dir():
                continue
            report = child / "report.json"
            if list(child.glob("*.zip")) or (
                report.is_file()
                and _read(report).get("game", {}).get("status") == "PASS"
            ):
                projects.append(child)
            else:
                skipped.append(str(child))
        _check(len(projects) > start, f"no published projects found in {folder}")
    return list(dict.fromkeys(projects)), skipped


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="build directory, collection or built-in top",
    )
    p.add_argument(
        "--installed", action="store_true", help="compare every installed world file"
    )
    p.add_argument(
        "--reprove",
        action="store_true",
        help="rebuild and prove a fresh miter with the archived proof engine",
    )
    p.add_argument(
        "--rtl",
        action="store_true",
        help="rebuild the original ordered RTL units, prove them, and cross-check archived gold",
    )
    p.add_argument("--json", action="store_true", help="emit JSON to stdout")
    opts = p.parse_args(argv)
    try:
        jobs, skipped = _select(opts.paths)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        p.error(str(exc))
    rows = []
    for job in jobs:
        try:
            result = verify(
                job, installed=opts.installed, reprove=opts.reprove, rtl=opts.rtl
            )
        except ValueError as exc:
            result = {"status": "FAIL", "top": job.name, "error": str(exc)}
        rows.append(result)
        if not opts.json:
            if result["status"] == "FAIL":
                print("FAIL |", result["error"], file=sys.stderr, flush=True)
            else:
                print(
                    f"PASS | {result['top']} | {result['blocks']:,} blocks | {result['pins']} pins | "
                    f"{len(result['runs'])} x {result['samples']} samples | {result['formal']}",
                    flush=True,
                )
    failed = sum(r["status"] != "PASS" for r in rows)
    if opts.json:
        print(
            json.dumps(
                {
                    "status": "FAIL" if failed else "PASS",
                    "projects": rows,
                    "unpublished": skipped,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        for entry in skipped:
            print("UNPUBLISHED |", entry)
        print(f"{len(rows) - failed}/{len(rows)} published projects passed.")
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
