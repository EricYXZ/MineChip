"""Bind a zero-start specialization to both its source and its emitted RTL.

First compare the full pre-optimization DAG to a separate RTL interpreter.
Then verify the phase cover on the *original* nodes. For the final miter
replace exactly the certified literals in the original graph, with no
hash-consing, rewriting, or liveness analysis. Expose every other omitted Q
as a free input. Thus dropping an actually needed bit fails even if all
simulated test cases accidentally gave it the same value.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile

from .. import gold, phase_check, phase_reduce, redproof, reference_rtl_native, rtl, rtl_proof


def _require(ok, why):
    if not ok:
        raise ValueError(why)


def _proof(report, label):
    _require(
        report.get("status") == "PROVED",
        f"{label} not proved: {report.get('reason', report.get('status'))}",
    )
    return dict(status="PROVED", bits=report["checked_bits"], miter=report["miter_sha256"])


def projection(
    graph,
    certificate,
    correspondence,
    source,
    top,
    out,
    *,
    replay=False,
    timeout_ms=120000,
    lemmas=False,
):
    """Check the generated implementation independently of the reduction engine."""
    phase_check.check(graph, certificate)
    _require(
        bool(correspondence) and correspondence.keys() <= graph.state_bits.keys(),
        "unknown retained state",
    )
    _require(len(set(correspondence.values())) == len(correspondence), "aliased retained states")
    physical = rtl_proof.as_physical(graph)
    nodes = physical["nodes"]
    for name, value in certificate["constants"].items():
        nodes[int(name)] = ("TRUE" if value else "FALSE", [])
    for name, value in certificate["aliases"].items():
        nodes[int(name)] = ("BUF", [value])
    physical["state"] = {v: graph.state_bits[k] for k, v in correspondence.items()}
    physical["next"] = {v: graph.next_bits[k] for k, v in correspondence.items()}
    module = reference_rtl_native.compile_module([source], top)
    ref = gold.decode(module, physical["state"], tool=gold.SELF_REFERENCE)
    _require(set(ref.inputs) == set(graph.inputs), "specialization changed primary inputs")
    spare = max([*ref.inputs.values(), *ref.state.values(), *(key for key, _, _ in ref.gates)]) + 1
    for key, k in graph.state_bits.items():
        if key in correspondence:
            _require(nodes[k][0] == "STATE", "a retained state was rewritten")
        elif nodes[k][0] == "STATE":
            name = f"unused_state_{k}"
            _require(name not in ref.inputs, "reserved input name")
            nodes[k] = ("IN", [])
            physical["inputs"][name] = k
            ref.inputs[name] = spare
            spare += 1
    if replay:
        return redproof.replay(ref, physical, out, top=top, timeout_ms=timeout_ms)
    return redproof.prove(ref, physical, out, top=top, timeout_ms=timeout_ms, lemmas=lemmas)


def _save(path, data):
    path.write_bytes((json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode())


def _sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def certify(
    files,
    top,
    out,
    *,
    defines=(),
    reset=None,
    phases=None,
    loop=None,
    adder="prefix",
    replay=False,
    timeout_ms=600000,
    socket_address=None,
):
    """Create a new proof, or reconstruct every miter from the supplied RTL.

    Returns the specialized SystemVerilog and deterministic summary. Proof
    replay never modifies or silently refreshes a stored result.
    """
    directory = Path(out)
    files = list(map(Path, files))
    if not replay:
        directory.mkdir(parents=True, exist_ok=True)
        _require(not any(directory.iterdir()), "phase proof needs a fresh directory")
    if socket_address is not None:
        from .. import open_program

        graph = open_program.original(files, top, defines)
    else:
        graph = rtl.read_design(
            files, top, defines=defines, case_style="parallel", adder=adder, frontend="native"
        )
    if reset is None or phases is None or loop is None:
        if replay:
            saved = redproof._read(directory / "binding.json")
            inferred = dict(reset=saved["reset_partition"], phases=saved["phases"], loop=saved["loop"])
        else:
            inferred = phase_reduce.discover(graph)
            _require(inferred, "cannot derive an inductive phase partition")
        reset = reset if reset is not None else inferred["reset"]
        phases = phases if phases is not None else inferred["phases"]
        loop = loop if loop is not None else inferred["loop"]
    cert = directory / "cover.json"
    source = directory / "projected.sv"
    pins = directory / "state-map.json"
    summary = directory / "binding.json"
    if replay:
        for path in (summary, source, pins, cert):
            _require(
                path.is_file() and not path.is_symlink(),
                "missing or redirected phase proof material",
            )
        claimed = redproof._read(summary)
        certificate = redproof._read(cert)
        _require(
            (certificate["reset"], certificate["phases"], certificate["loop"])
            == (reset, phases, loop),
            "phase partition differs",
        )
    else:
        certificate = phase_reduce.cover(graph, reset=reset, phases=phases, loop=loop)
    if socket_address is not None:
        open_program.protect(graph, socket_address, certificate, replay=replay)
    if not replay:
        _save(cert, certificate)
    reduced = phase_reduce.specialize(graph, certificate)
    raw, correspondence = phase_reduce.emit(reduced, top)
    if socket_address is not None:
        open_program.check_interface(reduced, socket_address)
    if replay:
        _require(source.read_bytes() == raw.encode(), "specialized RTL differs")
        _require(redproof._read(pins) == correspondence, "state correspondence differs")
    else:
        source.write_bytes(raw.encode())
        _save(pins, correspondence)
    opts = dict(replay=replay, timeout_ms=timeout_ms)
    projected = _proof(
        projection(
            graph,
            certificate,
            correspondence,
            source,
            top,
            directory / "projection",
            lemmas=socket_address is not None,
            **opts,
        ),
        "projection",
    )
    original = _proof(
        rtl_proof.prove(files, top, graph, directory / "original", defines=defines, **opts),
        "complete source",
    )
    report = dict(
        format="minechip/phase-binding-1",
        status="PROVED",
        start="all-zero Q",
        top=top,
        defines=list(defines),
        adder=adder,
        reset_partition=reset,
        phases=phases,
        loop=loop,
        sources=[dict(name=f.name, sha256=_sha(f)) for f in files],
        projected_sha256=_sha(source),
        state_map_sha256=_sha(pins),
        cover_sha256=_sha(cert),
        full_q=len(graph.state_bits),
        projected_q=len(correspondence),
        inputs=len(graph.inputs),
        outputs=len(graph.outputs),
        constants=len(certificate["constants"]),
        aliases=len(certificate["aliases"]),
        original_proof=original,
        projection_proof=projected,
    )
    if socket_address is not None:
        report["socket"] = open_program.binding(
            socket_address, correspondence, data=open_program.data_port(reduced)[1]
        )
    if replay:
        _require(redproof._bytes(claimed) == redproof._bytes(report), "phase proof binding differs")
    else:
        _save(summary, report)
    return source, report


def _copy_sources(files, folder):
    folder.mkdir()
    units = []
    for file in files:
        file = Path(file)
        dest = folder / file.name
        _require(not dest.exists() and _unit(file.name), "invalid or repeated phase source name")
        shutil.copyfile(file, dest)
        units.append(dest)
    _require(units, "missing phase source files")
    return units


def stage(files, top, proof, project, *, defines=(), open_files=None, **options):
    """Replay an isolated archive before publishing it in the new build."""
    src = Path(proof)
    project = Path(project)
    project.mkdir(parents=True, exist_ok=True)
    target = project / "phase"
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)
    binding = redproof._read(src / "binding.json")
    rom = "rom" in binding
    socket = "socket" in binding
    _require(not (socket and rom), "conflicting program proof formats")
    _require(rom == (open_files is not None), "instruction proof requires matching open sources")
    if rom:
        _require("words" in options and "address" in options, "missing ROM image or address Qs")
    if socket:
        _require("address" in options and "words" not in options, "expected a firmware-free socket")
    views = ["binding.json", "projected.sv", "cover.json", "state-map.json"]
    if rom:
        views.extend(["core.sv", "program.hex"])
    for subdir in ("original", "projection"):
        views.extend([f"{subdir}/redproof.json", f"{subdir}/redproof.trace"])
    with tempfile.TemporaryDirectory(prefix=".phase-", dir=project) as scratch:
        bundle = Path(scratch) / "phase"
        bundle.mkdir()
        roots = _copy_sources(files, bundle / "rtl")
        for name in views:
            artifact = src / name
            _require(
                artifact.is_file()
                and not artifact.is_symlink()
                and artifact.resolve().is_relative_to(src.resolve()),
                "missing or redirected phase proof material",
            )
            (bundle / name).parent.mkdir(exist_ok=True)
            shutil.copyfile(artifact, bundle / name)
        if rom:
            from .. import program_cut

            opened = _copy_sources(open_files, bundle / "open")
            _, report = program_cut.certify(
                roots, opened, top, bundle, defines=defines, replay=True, **options
            )
        elif socket:
            from .. import open_program

            _, report = open_program.certify(
                roots, top, bundle, defines=defines, replay=True, **options
            )
        else:
            _, report = certify(roots, top, bundle, defines=defines, replay=True, **options)
        bundle.rename(target)
    return target / "projected.sv", report


def _unit(name):
    return isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*\.(?:sv|v)", name)


def _archived_sources(folder, entries):
    _require(type(entries) is list and entries, "missing specialized design sources")
    _require(folder.resolve().parent == folder.parent.resolve(), "redirected phase source folder")
    roots = []
    for item in entries:
        _require(
            type(item) is dict and set(item) == {"name", "sha256"} and _unit(item["name"]),
            "invalid phase source name",
        )
        path = folder / item["name"]
        _require(
            path not in roots
            and path.is_file()
            and path.resolve().parent == folder.resolve()
            and _sha(path) == item["sha256"],
            "wrong specialized design source",
        )
        roots.append(path)
    return roots


def audit_project(project, recipe, *, replay):
    """Verify the receipt even when only a physical audit was requested."""
    project = Path(project)
    folder = project / "phase"
    emitted = project / "input.sv"
    with emitted.open("rb") as file:
        marker = file.readline(120).strip() == phase_reduce.HEADER.encode()
    if not marker and not folder.exists():
        _require(not (project / "socket-formal").exists(), "missing open socket phase proof")
        return None
    _require(marker and folder.is_dir(), "missing phase certificate or generated source")
    _require(
        not folder.is_symlink() and all(not p.is_symlink() for p in folder.rglob("*")),
        "redirected phase data",
    )
    report = redproof._read(folder / "binding.json")
    socket = "socket" in report
    _require(not (socket and "rom" in report), "conflicting program proof formats")
    _require(socket or not (project / "socket-formal").exists(), "missing open socket proof")
    _require(
        report["format"] == "minechip/phase-binding-1"
        and report["status"] == "PROVED"
        and report["start"] == "all-zero Q"
        and report["top"] == recipe["top"]
        and recipe["power_on"] is True
        and not recipe.get("defines")
        and not recipe.get("parameters")
        and recipe["proof_engine"] == "redproof-native"
        and recipe["frontend"] == "native",
        "specialized circuit requires a matching native zero-start contract",
    )
    projected = project / "socket-formal" / "rtl" / "gold.sv" if socket else emitted
    _require(
        _sha(emitted) == _sha(project / "formal" / "rtl" / "gold.sv")
        and projected.is_file()
        and not projected.is_symlink()
        and _sha(projected) == _sha(folder / "projected.sv") == report["projected_sha256"]
        and _sha(folder / "cover.json") == report["cover_sha256"]
        and _sha(folder / "state-map.json") == report["state_map_sha256"],
        "specialization differs from the circuit under proof",
    )
    roots = _archived_sources(folder / "rtl", report["sources"])
    instruction = any((folder / k).exists() for k in ("core.sv", "program.hex", "open"))
    instruction |= not socket and b"program_rom imem(.addr(" in emitted.read_bytes()
    _require(instruction == ("rom" in report), "missing or inconsistent instruction cut")
    for name, count in (("original", "full_q"), ("projection", "projected_q")):
        trial = redproof._read(folder / name / "redproof.json")
        _require(
            _proof(trial, name) == report[name + "_proof"]
            and trial["top"] == report["top"]
            and trial["state_bits"] == report[count]
            and trial["output_bits"] == report["outputs"]
            and trial["checked_bits"] == report[count] + report["outputs"]
            and _sha(folder / name / "redproof.trace") == trial["evidence_sha256"],
            "wrong phase proof transcript",
        )
    if socket:
        from .. import open_program

        open_program.audit(folder, roots, report, replay=replay)
    elif instruction:
        from .. import program_cut

        rom = report["rom"]
        _require(type(rom) is dict, "invalid instruction cut")
        opened = _archived_sources(folder / "open", rom.get("open_sources"))
        program_cut.audit(folder, roots, opened, report, replay=replay)
    elif replay:
        certify(
            roots,
            recipe["top"],
            folder,
            replay=True,
            defines=report["defines"],
            reset=report["reset_partition"],
            phases=report["phases"],
            loop=report["loop"],
            adder=report["adder"],
        )
    return report
