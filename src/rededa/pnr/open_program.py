"""Firmware-independent phase reduction for a 32-bit instruction input.

All 32 pins are ordinary external inputs. Each cycle may supply a different
word at the same PC. The RTL handles instruction legality and register index
limits in hardware. Neither the phase cover nor either all-state proof sees
a program, a table of legal instructions, or a trace. Replacing the image
therefore leaves the certified CPU and its placement interface unchanged.
"""

from __future__ import annotations

from pathlib import Path
import re

from .. import phase_proof, redproof, reference_rtl_native, rtl
from ..verify.phase_proof import _require, _sha

DATA = tuple(f"rom_data[{i}]" for i in range(32))
_IMAGE = re.compile(rb"\$readmem[hb]\b|`include\b")


def _sources(files):
    files = [Path(f) for f in files]
    _require(
        files and len({p.name for p in files}) == len(files), "missing or duplicate socket RTL"
    )
    for path in files:
        _require(
            phase_proof._unit(path.name)
            and not _IMAGE.search(path.read_bytes()),
            "instruction socket requires self-contained RTL free of ROM images",
        )
    return files


def original(files, top, defines):
    """Retain every state in the independent reference, including unused PC bits."""
    from .program_cut import _read_open

    # Constant folding may make a Q disappear from one fan-in cone before
    # the two interpreters meet. Keep additional roots for the original
    # miter; only the independently checked projection may drop them.
    reference = reference_rtl_native.compile_module(files, top, defines=defines)
    names = list(reference["netnames"])
    del reference
    return _read_open(files, top, defines, names)


def data_port(graph):
    """Identify the unambiguous, independent instruction input by shape."""
    ports = [(name, bits) for name, (direction, bits) in graph.ports.items()
             if direction == "In" and len(bits) == 32 and set(bits) <= graph.inputs.keys()]
    _require(len(ports) == 1, "expected one 32-bit instruction port")
    return ports[0]


def partition(folder, *, graph=None):
    """Recover the signed proof partition or derive it from the transition relation."""
    if graph is not None:
        from .phase_reduce import discover
        _require(graph.inputs, "phase reduction requires a primary control")
        return discover(graph) or dict(reset=next(iter(graph.inputs)), phases=2, loop=1)
    cert = redproof._read(folder / "cover.json")
    return {key: cert[key] for key in ("reset", "phases", "loop")}


def bound_partition(folder, report):
    return partition(folder) == dict(reset=report["reset_partition"],
                                     phases=report["phases"], loop=report["loop"])


def check_interface(graph, address):
    """Keep six direct PC state bits and all 32 independent data terminals."""
    _require(
        len(address) == 6
        and all(type(k) is str for k in address)
        and len(set(address)) == 6
        and set(address) <= graph.state_bits.keys(),
        "six distinct live instruction address Qs are required",
    )
    _, data = data_port(graph)
    _require(
        len(set(graph.inputs.values())) == len(graph.inputs)
        and set(data).isdisjoint(graph.unused_inputs),
        "expected all 32 instruction bits as independent live inputs",
    )


def protect(graph, address, certificate, *, replay):
    """Protect PC flops that will also drive physical memory outside the CPU."""
    check_interface(graph, address)
    pc = {graph.state_bits[k] for k in address}
    if not replay:
        for key in map(str, pc):
            certificate["constants"].pop(key, None)
            certificate["aliases"].pop(key, None)
        certificate["aliases"] = {
            k: v for k, v in certificate["aliases"].items() if abs(v) not in pc
        }
    _require(
        all(str(i) not in certificate[field] for i in pc for field in ("constants", "aliases"))
        and all(type(v) is int and abs(v) not in pc for v in certificate["aliases"].values()),
        "phase replacement crosses an instruction address terminal",
    )


def binding(address, correspondence, *, data):
    """List terminal names in increasing address-bit and instruction-bit order."""
    return dict(
        address=list(address),
        projected_address=[correspondence[k] for k in address],
        data=list(data),
    )


def certify(files, top, out, *, address, defines=(), replay=False, timeout_ms=600000):
    """Prove the open original and projected designs, or replay both proofs."""
    files = _sources(files)
    options = partition(Path(out), graph=None if replay else original(files, top, defines))
    source, report = phase_proof.certify(
        files,
        top,
        out,
        defines=defines,
        replay=replay,
        timeout_ms=timeout_ms,
        socket_address=list(address),
        adder="prefix", **options,
    )
    _require(
        all(
            report[which + "_proof"]["bits"] == report[count] + report["outputs"]
            for which, count in (("original", "full_q"), ("projection", "projected_q"))
        ),
        "incomplete CPU or instruction-address proof",
    )
    _check_files(Path(out), files)
    return source, report


def stage(files, top, proof, project, *, address, defines=(), timeout_ms=600000):
    """Publish only the CPU proof. Keep every firmware artifact outside phase/."""
    return phase_proof.stage(
        files, top, proof, project, defines=defines, address=address, timeout_ms=timeout_ms
    )


def _validate(folder, report, top, correspondence):
    socket = report.get("socket")
    _require(
        type(socket) is dict
        and set(socket) == {"address", "projected_address", "data"}
        and "rom" not in report
        and report["format"] == "minechip/phase-binding-1"
        and report["status"] == "PROVED"
        and report["start"] == "all-zero Q"
        and report["top"] == top
        and report["adder"] == "prefix"
        and bound_partition(folder, report)
        and report["state_map_sha256"] == _sha(folder / "state-map.json")
        and report["projected_sha256"] == _sha(folder / "projected.sv"),
        "invalid firmware-independent CPU binding",
    )
    address = socket["address"]
    _require(
        type(address) is list
        and all(type(k) is str for k in address)
        and len(address) == len(set(address)) == 6
        and set(address) <= correspondence.keys()
        and len(correspondence) == len(set(correspondence.values())) == report["projected_q"]
        and len(socket["data"]) == len(set(socket["data"])) == 32
        and socket == binding(address, correspondence, data=socket["data"]),
        "wrong instruction socket correspondence",
    )


def read_core(phase_dir, top):
    """Re-elaborate the open placement view. No ROM image is an input."""
    folder = Path(phase_dir)
    source = folder / "projected.sv"
    pins = folder / "state-map.json"
    summary = folder / "binding.json"
    _require(all(not p.is_symlink() for p in (source, pins, summary)), "redirected socket material")
    correspondence = redproof._read(pins)
    report = redproof._read(summary)
    _validate(folder, report, top, correspondence)
    graph = rtl.read_design(source, top, frontend="native", case_style="parallel", adder="prefix")
    check_interface(graph, report["socket"]["projected_address"])
    _require(
        data_port(graph)[1] == report["socket"]["data"]
        and set(correspondence.values()) == graph.state_bits.keys()
        and len(graph.inputs) == report["inputs"]
        and len(graph.outputs) == report["outputs"],
        "projected CPU pins or retained states differ",
    )
    return graph


def _check_files(folder, roots):
    wanted = {
        "binding.json",
        "state-map.json",
        "projected.sv",
        "cover.json",
        *(
            f"{proof}/redproof.{ext}"
            for proof in ("projection", "original")
            for ext in ("trace", "json")
        ),
    }
    if (folder / "rtl").exists():
        wanted.update(f"rtl/{path.name}" for path in roots)
    found = {path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()}
    _require(found == wanted, "open CPU archive has missing or unexpected files")


def audit(folder, roots, report, *, replay):
    """Audit only the hardware. The enclosing project checks the ROM fabric."""
    roots = _sources(roots)
    _check_files(folder, roots)
    _validate(folder, report, report["top"], redproof._read(folder / "state-map.json"))
    read_core(folder, report["top"])
    _require(
        redproof._read(folder / "original" / "redproof.json")["data_bits"] == report["inputs"]
        and redproof._read(folder / "projection" / "redproof.json")["data_bits"]
        >= report["inputs"],
        "incomplete freely varying instruction interface",
    )
    if replay:
        certify(
            roots,
            report["top"],
            folder,
            address=report["socket"]["address"],
            defines=report["defines"],
            replay=True,
        )
