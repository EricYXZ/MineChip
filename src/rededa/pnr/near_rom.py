"""A source-preserving, firmware-independent ROM cut.

The placer opens the child output references *before* native linking. In
particular, two identical ROM bits (or two constants) never collapse into
one pin. The original closed graph, RTL and board ports remain unchanged.

For independent replay, ReferenceRTL opens the same child in its own raw
wire equations. RedProof compares all Q/D and visible outputs for arbitrary
values on all physical landing devices. Additional endpoints prove
the actual address probes, including bits ignored by the factory image.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from .. import formal, gold, native_hdl, redproof, reference_rtl_native, reference_rtl_parse
from ..frontend.reference_rtl_bits import Equations
from .program_rom import Shape


_DATA_PORT = "rom_data"
DATA = tuple(f"{_DATA_PORT}[{i}]" for i in range(32))
_ADDR_PORT = "__minechip_program_address"
_ADDR = tuple(f"{_ADDR_PORT}[{i}]" for i in range(6))


def _require(ok, message):
    if not ok:
        raise ValueError("direct program ROM: " + message)


@dataclass(frozen=True)
class _ROM:
    name: str
    address: tuple[str, ...]
    data: tuple[str, ...]
    words: tuple[int, ...]
    data_port: str
    address_port: str

    @property
    def shape(self):
        return Shape(len(self.address), len(self.data))

    @property
    def data_leads(self):
        return _leads(self.data_port, len(self.data))

    @property
    def address_leads(self):
        return _leads(self.address_port, len(self.address))

    def binding(self, address):
        return dict(
            direct=True,
            socket=True,
            instance=self.name,
            data=list(self.data_leads),
            probe_signals=list(self.address_leads),
            address=list(address),
            projected_address=list(address),
            words=list(self.words),
            program_sha256=sha256(self.shape.hex(self.words)).hexdigest(),
        )


def _leads(port, width):
    return (port,) if width == 1 else tuple(f"{port}[{i}]" for i in range(width))


def _fresh(base, reserved):
    while base in reserved:
        base += "_"
    return base


def _specialized_table(modules, parent, instance, parameters, *, shape_only):
    """Evaluate actual parameter expressions in the declaring module's scope.

    The reference elaborator preserves packed constant widths, including
    arbitrarily wide images. Never reconstruct a payload from a signal name.
    """
    native = reference_rtl_native
    child = modules[instance.module]
    if not instance.parameters:
        return native._Design(modules, shape_only).compile(instance.module, None)
    design = native._Design(modules, shape_only)
    context = native._Scope(design, "")
    overrides = native._top_overrides(parameters)
    for p in parent.parameters:
        context.parameter(p, context, overrides.get(p.name, p.init))
    for item in parent.items:
        if item is instance:
            break
        if isinstance(item, reference_rtl_parse.Decl) and item.kind in ("parameter","localparam"):
            context.parameter(item, context, item.init)
    bindings = native._pairs(instance.parameters,
                             [p.name for p in child.parameters if p.kind == "parameter"])
    native._Scope(design, "").module(child, bindings, context)
    if shape_only:
        return design.ports, design.storage, design.sequential
    _require(not design.sequential and not design.presets, "state in ROM table")
    return design.net.encode()


def _known_gate(op, inputs):
    """An out-of-range slice may feed an unselected branch. No unknown
    value may influence an actual word, even via a reconvergent path."""
    if None not in inputs:
        return formal._gold_gate(redproof._Boolean,op,inputs)
    choices=product(*((False,True) if x is None else (x,) for x in inputs))
    outcomes={formal._gold_gate(redproof._Boolean,op,values) for values in choices}
    return next(iter(outcomes)) if len(outcomes)==1 else None


def _image_of(modules, instance, reserved=(), *, module=None):
    """Interpret the entire function, including sparse cases and defaults."""
    if module is None:
        module = reference_rtl_native._Design(modules, False).compile(instance.module, None)
    ref = gold.decode(module, (), tool=gold.SELF_REFERENCE)
    _require(not ref.clock, "expected an asynchronous read port")
    shape = Shape(len(ref.inputs), len(ref.outputs))
    words = []
    for row in range(shape.depth):
        values = {"0": False, "1": True, "x": None, "z": None}
        values.update({k: bool(row & (1 << i)) for i, k in enumerate(ref.inputs.values())})
        try:
            for key, op, args in ref.gates:
                values[key] = _known_gate(op, [values[a] for a in args])
            _require(all(values[k] is not None for k in ref.outputs.values()), "undefined word")
            words.append(sum(int(values[k]) << i for i, k in enumerate(ref.outputs.values())))
        except KeyError as exc:
            raise ValueError("undefined bit in instruction table") from exc
    prefix = instance.name + "."
    return _ROM(
        instance.name,
        tuple(prefix + pin for pin in ref.inputs),
        tuple(prefix + pin for pin in ref.outputs),
        tuple(words),
        _fresh(_DATA_PORT, reserved),
        _fresh(_ADDR_PORT, reserved),
    )


def _find(modules, top, parameters=None):
    """Bound enumeration by the native router’s horizontal resource capacity."""
    candidates = []
    for item in modules[top].items:
        if not isinstance(item, reference_rtl_parse.Instance):
            continue
        child = modules.get(item.module)
        if child is None or sorted(p.direction for p in child.ports) != ["input", "output"]:
            continue
        shape, _, sequential = _specialized_table(
            modules, modules[top], item, parameters, shape_only=True)
        sizes = dict(shape)
        if not sequential and 1 <= sizes["input"] < 9 and 1 <= sizes["output"] <= 512:
            candidates.append(item)
    _require(len(candidates) == 1, "no unique combinational table within routing capacity")
    instance = candidates[0]
    module = _specialized_table(modules, modules[top], instance, parameters, shape_only=False)
    return _image_of(modules, instance, {pin.name for pin in modules[top].ports}, module=module)


def open_design(
    g,
    files,
    top,
    *,
    adder=None,
    case_style="parallel",
    parameters=None,
    include_dirs=(),
    defines=(),
    max_unroll=4096,
):
    """Return a fresh native placement graph, or None for an unsupported cut.

    No graph edit is made if the open interpretation changes live state,
    board inputs or visible outputs, if any data pin has no consumer, or
    if the socket address does not comprise distinct register outputs.
    """
    if not g.clock or not g.state_bits:
        return None
    files = [files] if isinstance(files, (str, Path)) else list(files)
    try:
        modules = reference_rtl_parse.parse_modules(
            files, include_dirs=include_dirs, defines=defines
        )
        tile = _find(modules, top, parameters)
        synth = native_hdl.Synthesis(modules, top, adder or g.adder, case_style, max_unroll)
        values = {}
        for key, raw in (parameters or {}).items():
            v = int(raw)
            width = max(32, (v if v >= 0 else ~v).bit_length() + 1)
            values[key] = native_hdl.num(v, native_hdl.width(width, modules[top]))
        synth.module(modules[top], values, "")
        # Leave the original assignment graph intact. Binding the raw child
        # output references as IN leaves takes precedence over alias folding.
        synth.ports[tile.data_port] = ("In", list(tile.data_leads))
        for name, pin in zip(tile.data_leads, tile.data, strict=True):
            synth.inputs[name] = synth.refs[pin]
        for name, pin in zip(tile.address_leads, tile.address, strict=True):
            synth.outputs[name] = synth.refs[pin]
        core = synth.link()
        by_q = {value: name for name, value in core.state_bits.items()}
        address = [by_q[core.outputs.pop(name)] for name in tile.address_leads]
    except (KeyError, ValueError):
        return None
    if (
        len(set(address)) != len(tile.address)
        or core.clock != g.clock
        or list(core.state_bits) != list(g.state_bits)
        or list(core.outputs) != list(g.outputs)
        or list(core.inputs) != [*g.inputs, *tile.data_leads]
        or core.initial_state != getattr(g, "initial_state", {})
        or set(tile.data_leads).intersection(core.unused_inputs)
    ):
        return None
    core.program_rom = tile.binding(address)
    return core


class _OpenEquations(Equations):
    """Cut the child in ReferenceRTL before BUF resolution and dead code removal."""

    def __init__(self, tile):
        super().__init__()
        self.tile = tile

    def encode(self):
        _require(not {self.tile.data_port, self.tile.address_port} & self.ports.keys(),
                 "ambiguous generated socket ports")
        by_name = {name: wire for wire, name in self.labels.items()}
        data = [by_name[name] for name in self.tile.data]
        address = [by_name[name] for name in self.tile.address]
        for key in data:
            _require(self.gates.pop(key)[0] == "BUF", "invalid ROM data driver")
        self.inputs.update(data)
        self.ports[self.tile.data_port] = dict(direction="input", offset=0, upto=0, bits=data)
        self.ports[self.tile.address_port] = dict(direction="output", offset=0, upto=0, bits=address)
        return super().encode()


def _reference(modules, top, parameters, state):
    """Recover the actual wiring again, without the signed mapper or its graph."""
    tile = _find(modules, top, parameters)
    design = reference_rtl_native._Design(modules, False)
    design.net = _OpenEquations(tile)
    module = design.compile(top, parameters)
    ref = gold.decode(module, state, tool=gold.SELF_REFERENCE)
    by_q = {value: name for name, value in ref.state.items()}
    address = [by_q.get(ref.outputs[name]) for name in tile.address_leads]
    _require(None not in address and len(set(address)) == len(tile.address), "wrong address register wiring")
    return ref, tile.binding(address), {"creator": gold.SELF_REFERENCE, "modules": {top: module}}


def _cut(physical, info, spec):
    from .. import socket_proof

    _require(
        info.get("direct") is True
        and info.get("socket") is True
        and info["address_q"] == spec["address"]
        and len(info["address_probes"]) == len(spec["address"])
        and info.get("data_signals", spec["data"]) == spec["data"]
        and info.get("address_signals", spec["probe_signals"]) == spec["probe_signals"]
        and not set(spec["probe_signals"]).intersection(physical.graph["outputs"]),
        "address pins do not match the RTL instance",
    )
    graph = socket_proof._cut(physical, info, spec)
    outputs = graph["outputs"].copy()
    for name, pos in zip(spec["probe_signals"], info["address_probes"], strict=True):
        outputs[name] = physical.ids[tuple(pos)]
    return dict(graph, outputs=outputs)


def _boot(folder, program, words, files, *, replay):
    """Bind an adjacent assembly only when it reproduces the exact RTL image.

    Generated source-only projects need no assembler sidecar. On replay,
    consult the archived copy exclusively, never the source workspace.
    """
    from ..synth.rv32_assembler import assemble

    source = folder / "boot.S"
    listing = source.with_suffix(".lst")
    _require(not source.is_symlink() and not listing.is_symlink(), "redirected boot program")
    if not replay:
        roots = [files] if isinstance(files, (str, Path)) else files or ()
        paths = [Path(f) for f in roots if program is not None and Path(f).read_bytes() == program]
        if len(paths) == 1 and program is not None:
            matching = []
            for candidate in paths[0].parent.iterdir():
                if (candidate.suffix.lower() not in (".s", ".asm") or candidate.is_symlink()
                        or not candidate.is_file() or candidate.stat().st_size > 2**20):
                    continue
                raw = candidate.read_bytes()
                try:
                    image = assemble(raw.decode("utf-8-sig"))
                    if image.verilog().encode("ascii") == program and list(image.words) == list(words):
                        matching.append((raw, image))
                except ValueError:
                    continue
            # Do not attach an arbitrary source when several generate the same image.
            if len(matching) == 1:
                raw, image = matching[0]
                source.write_bytes(raw)
                listing.write_bytes(image.listing().encode("utf-8"))
    if not source.is_file():
        _require(not listing.exists(), "missing archived boot assembly")
        return None
    _require(source.stat().st_size <= 2**20, "oversized boot assembly")
    raw = source.read_bytes()
    image = assemble(raw.decode("utf-8-sig"))
    _require(
        image.verilog().encode("ascii") == program
        and list(image.words) == list(words)
        and listing.read_bytes() == image.listing().encode("utf-8"),
        "archived boot assembly, RTL image or listing differs",
    )
    return sha256(raw).hexdigest()


def _socket(project, top, physical, info, timeout_ms, *, replay, files=None, reprove=False):
    from minechip.verify import _sources

    project = Path(project)
    recipe = redproof._read(project / "recipe.json")
    proof = redproof._read(project / "formal/equivalence.json")
    _require(
        proof["top"] == recipe["top"] == top
        and proof.get("proof_engine") == recipe.get("proof_engine") == "redproof-native"
        and recipe["frontend"] == "native"
        and proof["status"] == "PROVED",
        "missing closed native board proof",
    )
    # Reuse the closed proof's ordered, byte-checked source archive. Never
    # trust a generated HDL model, an external program listing or a pin hint.
    with TemporaryDirectory() as scratch:
        staged = _sources(project, recipe, proof, Path(scratch))
        modules = reference_rtl_parse.parse_modules(
            staged, include_dirs=[staged[0].parent], defines=recipe["defines"]
        )
        ref, spec, payload = _reference(modules, top, recipe["parameters"], physical.graph["state"])
        from ..synth.rv32_assembler import Image
        shape = Shape.circuit(spec)
        program = None
        if shape.depth == 64 and shape.width == 32:
            generated = Image(tuple(spec["words"]), ()).verilog().encode("ascii")
            if sum(p.read_bytes() == generated for p in staged) == 1:
                program = generated
    # The optional blind reflash monitor needs a frozen open oracle. This
    # exact payload is regenerated from source on every proof replay.
    raw = redproof._bytes(payload)
    del modules, payload
    graph = _cut(physical, info, spec)
    directory = project / "firmware/socket"
    _require(
        not directory.is_symlink() and not directory.parent.is_symlink(),
        "redirected firmware evidence",
    )
    if replay:
        trial = redproof.replay(ref, graph, directory, top=top, timeout_ms=timeout_ms)
        if reprove:
            with TemporaryDirectory() as scratch:
                fresh = redproof.prove(
                    ref, graph, scratch, top=top, timeout_ms=timeout_ms, lemmas=True
                )
            _require(
                fresh["status"] == "PROVED"
                and fresh["miter_sha256"] == trial["miter_sha256"]
                and fresh["checked_bits"] == trial["checked_bits"],
                f"fresh socket proof failed: {fresh.get('reason', fresh['status'])}",
            )
    else:
        trial = redproof.prove(ref, graph, directory, top=top, timeout_ms=timeout_ms, lemmas=True)
    _require(
        trial["status"] == "PROVED"
        and trial["data_bits"] == proof["data_bits"] + shape.width
        and trial["state_bits"] == proof["state_bits"]
        and trial["output_bits"] == proof["output_bits"] + shape.address_bits
        and trial["checked_bits"] == proof["checked_bits"] + shape.address_bits,
        f"open board proof failed: {trial.get('reason', trial['status'])}",
    )
    binary = shape.binary(spec["words"])
    boot_sha = _boot(directory.parent, program, spec["words"], files, replay=replay)
    receipt = dict(
        format="minechip/direct-socket-1",
        status="PROVED",
        top=top,
        instance=spec["instance"],
        cpu_sha256=sha256(raw).hexdigest(),
        rtl_sha256=proof["rtl_sha256"],
        program_sha256=spec["program_sha256"],
        binary_sha256=sha256(binary).hexdigest(),
        assembly_sha256=boot_sha,
        projected_address=spec["address"],
        miter=trial["miter_sha256"],
        checked_bits=trial["checked_bits"],
        address_bits=shape.address_bits,
        free_instruction_bits=shape.width,
        # ReferenceRTL represents out-of-range read branches by X leaves.
        # RedProof quantifies each separately, including on the open bus.
        quantified_undefined_bits=trial["undef_sources"],
    )
    image = directory.parent / "program.hex"
    machine = directory.parent / "program.bin"
    binding = directory / "binding.json"
    oracle = directory / "gold.json"
    _require(
        not any(p.is_symlink() for p in (image, machine, binding, oracle)),
        "redirected socket binding",
    )
    if replay:
        _require(
            image.read_bytes() == shape.hex(spec["words"])
            and machine.read_bytes() == binary
            and oracle.read_bytes() == raw
            and redproof._bytes(redproof._read(binding)) == redproof._bytes(receipt),
            "firmware differs from archived RTL or physical proof",
        )
    else:
        image.write_bytes(shape.hex(spec["words"]))
        machine.write_bytes(binary)
        oracle.write_bytes(raw)
        redproof._dump(binding, receipt)
    return spec, receipt


def prove(project, top, physical, info, *, files=None, timeout_ms=600000):
    """Call after the unmodified board has passed its closed RedProof miter."""
    return _socket(project, top, physical, info, timeout_ms, replay=False, files=files)[1]


def verify(project, top, physical, info, *, timeout_ms=600000, reprove=False):
    """Return the source-derived image and a replayed all-firmware receipt."""
    return _socket(project, top, physical, info, timeout_ms, replay=True, reprove=reprove)
