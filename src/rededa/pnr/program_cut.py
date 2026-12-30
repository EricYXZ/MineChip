"""Certified cut between a 64 x 32 instruction ROM and a synchronous CPU.

The open circuit has 32 separate data terminals. Closing it ties them to
the actual PC flop outputs, low address bit first. Only this closed machine
is eligible for a phase cover. The open implementation is a placement view
of that particular image, with no independent reachability assumptions.

The receipt carries the complete 64-word image, the original and projected
PC names, hashes of both ordered source sets and separate RedProof results.
Changing a ROM word requires a new cover and proofs. Ordinary board inputs
such as reset and programming switches remain free throughout the proof.
The placed mask and its wiring still require block-level extraction.
"""

from __future__ import annotations

from pathlib import Path
import re

from . import open_program

from .. import (
    formal,
    gold,
    native_hdl,
    phase_check,
    phase_proof,
    phase_reduce,
    redproof,
    reference_rtl_native,
    reference_rtl_parse,
    rtl,
    rtl_proof,
)
from ..verify.phase_proof import _proof, _require, _save, _sha

_OPTIONS = dict(frontend="native", adder="prefix", case_style="parallel")


def _read_open(files, top, defines, keep):
    """A PC used only by the external ROM is still a live state root."""
    graph = rtl.read_design(files, top, defines=defines, **_OPTIONS)
    missing = [name for name in keep if name not in graph.state_bits]
    if not missing:
        return graph
    # Normally the board also uses its PC for immediate-field overrides.
    # A bare instruction interface can leave the PC's only fanout on the
    # other side of this cut. Give those DFFs temporary liveness roots
    # before the *same* native linker's temporal trim.
    modules = reference_rtl_parse.parse_modules(files, defines=defines)
    synth = native_hdl.Synthesis(modules, top, "prefix", "parallel", 4096)
    synth.module(modules[top], {}, "")
    roots = {}
    for i, name in enumerate(missing):
        _require(name in synth.pending, f"missing instruction address Q {name!r}")
        key = f"$program_cut_{i}"
        _require(key not in synth.outputs, "reserved program cut output")
        roots[key] = synth.ref(name)
    synth.outputs.update(roots)
    graph = synth.link()
    for key in roots:
        del graph.outputs[key]
    return graph


def _image(words):
    _require(
        len(words) == 64 and all(type(w) is int and 0 <= w < 2**32 for w in words),
        "expected exactly 64 unsigned 32-bit instruction words",
    )
    return "".join(f"{w:08x}\n" for w in words).encode("ascii")


def _interface(program):
    """Find a standalone, purely combinational one-port instruction table."""
    modules = reference_rtl_parse.parse_modules([program])
    if len(modules) != 1:
        return None
    name, child = next(iter(modules.items()))
    if sorted(p.direction for p in child.ports) != ["input", "output"]:
        return None
    shape, _, sequential = reference_rtl_native._Design(modules, True).compile(name, None)
    if sequential or sorted(shape) != [("input", 6), ("output", 32)]:
        return None
    return name, {p.direction: p.name for p in child.ports}


def _table(files):
    candidates = []
    for path in files:
        try:
            if _interface(path) is not None:
                candidates.append(path)
        except (ValueError, KeyError):
            continue
    _require(len(candidates) == 1, "expected a unique instruction table compilation unit")
    return candidates[0]


def _check_rom(program, words):
    """Check even addresses and instruction bits unused by the running CPU."""
    interface = _interface(program)
    _require(interface is not None, "expected a combinational instruction ROM")
    module = reference_rtl_native.compile_module([program], interface[0])
    ref = gold.decode(module, (), tool=gold.SELF_REFERENCE)
    inputs, outputs = list(ref.inputs), list(ref.outputs)
    try:
        for row, word in enumerate(words):
            values = {"0": False, "1": True}
            values.update({ref.inputs[k]: bool(row & (1 << i)) for i, k in enumerate(inputs)})
            for key, gate, args in ref.gates:
                values[key] = formal._gold_gate(redproof._Boolean, gate, [values[a] for a in args])
            actual = sum(int(values[ref.outputs[k]]) << i for i, k in enumerate(outputs))
            _require(actual == word, f"instruction table and image differ at word {row}")
    except KeyError as exc:
        raise ValueError("undefined bit in instruction ROM") from exc


def _compose(core, words, address):
    """Build a dense, topological signed DAG with a private ROM node range.

    Keep the selectors and data columns out of the CPU's structural hash.
    Even identical or empty ROM columns receive distinct, positive IDs.
    """
    _require(
        len(address) == len(set(address)) == 6 and set(address) <= core.state_bits.keys(),
        "six distinct instruction address Qs are required",
    )
    port, labels = open_program.data_port(core)
    graph = rtl.Graph()
    graph.clock = core.clock
    graph.ports = {k: v for k, v in core.ports.items() if k != port}
    mapping = {1: 1}
    for name, old in core.inputs.items():
        if name not in labels:
            graph.inputs[name] = mapping[old] = graph.make("IN", name)
    for name, old in core.state_bits.items():
        graph.state_bits[name] = mapping[old] = graph.make("IN", name)

    def append(op, args):
        key = len(graph.nodes) + 1
        graph.nodes[key] = (op, tuple(args))
        return key

    def pin(i):
        return mapping[i] if i > 0 else -mapping[-i]

    pc = [graph.state_bits[k] for k in address]
    # The mismatch of a word index is the OR of its disagreeing PC bits.
    rows = [
        append("OR", (-q if row & (1 << i) else q for i, q in enumerate(pc))) for row in range(64)
    ]
    data = {}
    for i, name in enumerate(labels):
        taps = [-rows[j] for j, word in enumerate(words) if word & (1 << i)]
        data[name] = mapping[core.inputs[name]] = append("OR", taps or [-1])
    for k, (op, args) in core.nodes.items():
        if k not in mapping:
            _require(op in ("OR", "XOR"), "invalid open instruction graph")
            mapping[k] = append(op, map(pin, args))
    graph.outputs = {k: pin(v) for k, v in core.outputs.items()}
    graph.next_bits = {k: pin(v) for k, v in core.next_bits.items()}
    return graph, rows, data


def _open(graph, rows, data, certificate, address):
    """Use only substitutions independently certified on the closed graph."""
    _require(phase_check.check(graph, certificate) is True, "invalid phase cover")
    core = rtl.Graph()
    core.clock = graph.clock
    core.ports = {k: v for k, v in graph.ports.items() if v[0] == "In"}
    core.ports[next(iter(data)).rsplit("[", 1)[0]] = ("In", list(data))
    core.ports.update({k: v for k, v in graph.ports.items() if v[0] == "Out"})
    core.inputs = {**graph.inputs, **data}
    core.outputs = graph.outputs.copy()
    core.state_bits = graph.state_bits.copy()
    core.next_bits = graph.next_bits.copy()
    core.nodes = graph.nodes.copy()
    for k in rows:
        del core.nodes[k]
    for name, k in data.items():
        core.nodes[k] = ("IN", (name,))
    roots = {f"$program_cut_{i}": core.state_bits[k] for i, k in enumerate(address)}
    _require(roots.keys().isdisjoint(core.outputs), "reserved program cut output")
    core.outputs.update(roots)
    # Its IDs still match the certified graph. The open view alone is not
    # inductive when arbitrary values are presented at the ROM terminals.
    reduced = phase_reduce._project(core, certificate)
    for key in roots:
        del reduced.outputs[key]
    _require(not set(data) <= set(reduced.unused_inputs), "instruction data bus is bypassed")
    return reduced


def _close(raw, addresses, program):
    lines = raw.splitlines()
    _require(len(lines) >= 4 and "endmodule" in lines, "missing structural instruction header")
    matches = list(re.finditer(r", input wire \[31:0\] ([A-Za-z_][A-Za-z_0-9$]*)", lines[2]))
    _require(len(matches) == 1, "missing structural instruction data port")
    match = matches[0]
    port = match[1]
    lines[2] = lines[2][:match.start()] + lines[2][match.end():]
    lines.insert(3, f"wire [31:0] {port};")
    bus = "{" + ",".join(reversed(addresses)) + "}"
    module, pins = _interface(program)
    lines.insert(lines.index("endmodule"),
                 f"{module} imem(.{pins['input']}({bus}), .{pins['output']}({port}));")
    return ("\n".join(lines) + "\n").encode() + program.read_bytes()


def _sources(files):
    names = [f.name for f in files]
    _require(
        names and len(names) == len(set(names)) and all(map(phase_proof._unit, names)),
        "missing, unsafe or duplicate program compilation unit",
    )
    return [dict(name=f.name, sha256=_sha(f)) for f in files]


def stage(files, open_files, top, proof, project, *, words, address, defines=(), timeout_ms=600000):
    """Copy both source sets and replay before publishing project/phase."""
    return phase_proof.stage(
        files,
        top,
        proof,
        project,
        open_files=open_files,
        words=words,
        address=address,
        defines=defines,
        timeout_ms=timeout_ms,
    )


def _validate_receipt(directory, top, report, correspondence):
    rom = report["rom"]
    _require(
        type(rom) is dict
        and {
            "core_sha256",
            "program_sha256",
            "words",
            "data",
            "address",
            "projected_address",
            "open_sources",
        }
        <= rom.keys(),
        "incomplete instruction receipt",
    )
    image = directory / "program.hex"
    closed = directory / "projected.sv"
    _require(
        report["format"] == "minechip/phase-binding-1"
        and report["status"] == "PROVED"
        and report["top"] == top
        and report["adder"] == "prefix"
        and open_program.bound_partition(directory, report)
        and not image.is_symlink()
        and not closed.is_symlink()
        and rom["core_sha256"] == _sha(directory / "core.sv")
        and rom["program_sha256"] == _sha(image)
        and type(rom["words"]) is list
        and image.read_bytes() == _image(rom["words"])
        and report["projected_sha256"] == _sha(closed)
        and report["state_map_sha256"] == _sha(directory / "state-map.json"),
        "instruction core binding differs",
    )
    _require(
        len(rom["data"]) == len(set(rom["data"])) == 32
        and type(rom["address"]) is list
        and all(type(name) is str for name in rom["address"])
        and len(rom["address"]) == len(set(rom["address"])) == 6
        and set(rom["address"]) <= correspondence.keys()
        and [correspondence[k] for k in rom["address"]] == rom["projected_address"]
        and len(correspondence) == len(set(correspondence.values())) == report["projected_q"],
        "instruction pin correspondence differs",
    )


def audit(folder, roots, opened, report, *, replay):
    """Check ROM-specific material after the shared phase project checks."""
    rom = report["rom"]
    _validate_receipt(folder, report["top"], report, redproof._read(folder / "state-map.json"))
    program = _table(roots)
    raw = (folder / "core.sv").read_bytes().decode("utf8")
    _require(
        _close(raw, rom["projected_address"], program) == (folder / "projected.sv").read_bytes(),
        "open core, PC wiring and closed instruction source disagree",
    )
    if replay:
        certify(
            roots,
            opened,
            report["top"],
            folder,
            words=rom["words"],
            address=rom["address"],
            defines=report["defines"],
            replay=True,
        )
    else:
        _check_rom(program, rom["words"])


def read_core(phase_dir, top):
    """Read the placement view with a free 32-bit instruction bus.

    A placement tool may start once core.sv and state-map.json are emitted.
    Only certify(..., replay=True) establishes the complete proof binding.
    """
    directory = Path(phase_dir)
    source = directory / "core.sv"
    pins = directory / "state-map.json"
    summary = directory / "binding.json"
    for path in (source, pins, summary):
        _require(not path.is_symlink(), "redirected instruction core material")
    correspondence = redproof._read(pins)
    if summary.exists():
        _validate_receipt(directory, top, redproof._read(summary), correspondence)
    graph = _read_open([source], top, (), correspondence.values())
    _require(
        set(correspondence.values()) == graph.state_bits.keys()
        and len(correspondence) == len(graph.state_bits),
        "open core lost a retained state",
    )
    _, data = open_program.data_port(graph)
    _require(
        (not summary.exists() or data == redproof._read(summary)["rom"]["data"])
        and not set(data) <= set(graph.unused_inputs),
        "open core lost its instruction terminals",
    )
    return graph


def certify(
    files, open_files, top, out, *, words, address, defines=(), replay=False, timeout_ms=600000
):
    """Prove the full ROM-connected design and its zero-start specialization.

    Supply 64 unsigned words and six Q names in ascending address-bit order.
    The closed source set includes a standalone combinational table.
    The open set replaces it with one independent 32-bit input. Returns (projected.sv path, phase receipt).
    """
    directory = Path(out)
    files, open_files = list(map(Path, files)), list(map(Path, open_files))
    words, address, defines = list(words), list(address), list(defines)
    image = _image(words)
    sources, open_sources = _sources(files), _sources(open_files)
    program = _table(files)
    _check_rom(program, words)
    summary = directory / "binding.json"
    cert = directory / "cover.json"
    pins = directory / "state-map.json"
    source = directory / "projected.sv"
    core = directory / "core.sv"
    hexfile = directory / "program.hex"
    if replay:
        for path in (summary, source, pins, cert, core, hexfile):
            _require(path.is_file() and not path.is_symlink(), "missing or redirected ROM material")
        claimed = redproof._read(summary)
        _require(hexfile.read_bytes() == image, "instruction image differs")
    else:
        directory.mkdir(parents=True, exist_ok=True)
        _require(not any(directory.iterdir()), "program proof needs a fresh directory")
    design = _read_open(open_files, top, defines, address)
    graph, rows, data = _compose(design, words, address)
    del design
    protected = {*rows, *data.values(), *(graph.state_bits[k] for k in address)}
    partition = open_program.partition(directory, graph=None if replay else graph)
    if replay:
        certificate = redproof._read(cert)
        _require(
            open_program.bound_partition(directory, claimed),
            "instruction phase partition differs",
        )
    else:
        certificate = phase_reduce.cover(graph, **partition)
        for k in protected:
            certificate["constants"].pop(str(k), None)
            certificate["aliases"].pop(str(k), None)
        certificate["aliases"] = {
            k: v for k, v in certificate["aliases"].items() if abs(v) not in protected
        }
    _require(
        all(str(k) not in certificate[s] for k in protected for s in ("constants", "aliases"))
        and all(
            type(v) is int and abs(v) not in protected for v in certificate["aliases"].values()
        ),
        "phase replacement crosses the protected instruction cut",
    )
    reduced = _open(graph, rows, data, certificate, address)
    raw, correspondence = phase_reduce.emit(reduced, top)
    _require(set(address) <= correspondence.keys(), "reduction discarded a PC address bit")
    projected_address = [correspondence[k] for k in address]
    closed = _close(raw, projected_address, program)
    if replay:
        _require(source.read_bytes() == closed, "projected instruction RTL differs")
        _require(core.read_bytes() == raw.encode(), "open core RTL differs")
        _require(redproof._read(pins) == correspondence, "instruction state correspondence differs")
    else:
        _save(cert, certificate)
        _save(pins, correspondence)
        hexfile.write_bytes(image)
        source.write_bytes(closed)
        core.write_bytes(raw.encode())
    options = dict(replay=replay, timeout_ms=timeout_ms)
    projected = _proof(
        phase_proof.projection(
            graph, certificate, correspondence, source, top, directory / "projection", **options
        ),
        "instruction projection",
    )
    original = _proof(
        rtl_proof.prove(files, top, graph, directory / "original", defines=defines, **options),
        "complete instruction source",
    )
    _require(
        sources == _sources(files) and open_sources == _sources(open_files),
        "instruction sources changed during proof",
    )
    report = dict(
        format="minechip/phase-binding-1",
        status="PROVED",
        start="all-zero Q",
        top=top,
        defines=defines,
        adder="prefix",
        reset_partition=partition["reset"],
        phases=partition["phases"],
        loop=partition["loop"],
        sources=sources,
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
        rom=dict(
            words=words,
            address=address,
            projected_address=projected_address,
            data=list(data),
            open_sources=open_sources,
            core_sha256=_sha(core),
            program_sha256=_sha(hexfile),
        ),
    )
    if replay:
        _require(redproof._bytes(claimed) == redproof._bytes(report), "program binding differs")
    else:
        _save(summary, report)
    return source, report
