"""Bind portable cold-run receipts to the checked-out RTL and stock CLI policy."""

from __future__ import annotations

from dataclasses import asdict
from hashlib import sha256
from inspect import signature
import json
from pathlib import Path
import re

from minechip.paths import ROOT
from rededa import gold, hierarchy, macro_rtl, optimize, weave
from rededa.export.masterbook import bundled_bindings
from rededa.frontend.source_set import resolve
from rededa.synth import constraints, near_flow

from examples.picorv32.compare_compact import require


def _sha(data):
    return sha256(data).hexdigest()


def _text_bytes(text):
    """Text-mode generated files retain the publishing host's line endings."""
    for newline in ("\n", "\r\n"):
        yield text.replace("\n", newline).encode("utf8")


def _memory_model(files, top, bindings):
    """Regenerate the behavioral declarations only. No master or board is built."""
    source = "\n".join(f.read_text(encoding="utf-8-sig") for f in files)
    clean = re.sub(r"/\*.*?\*/|//[^\n]*", " ", source, flags=re.S)
    specs, _ = hierarchy.catalog(bundled_bindings(clean))
    design = macro_rtl.split(files, top, [s.descriptor for s in specs.values()],
                             allow_registers=True, frontend="native")
    models = hierarchy.reference_models(design, specs)
    require(models, "missing default memory models")
    # hierarchy.realize uses text mode. Only the generated model can take
    # the host's newline convention. User HDL always retains its exact bytes.
    text = "\n".join(models.values())
    for blob in _text_bytes(text):
        if _sha(blob) == bindings["memory-models.v"]:
            return blob
    raise ValueError("changed memory model in cold compile")


def _sources(row, signed, files, top, macro):
    bindings = signed["bindings"]
    names = [p.name for p in files]
    blobs = [p.read_bytes() for p in files]
    require(signed["formal"]["rtl_sha256"] == row["rtl_sha256"], "different cold RTL digest")
    if phase := signed.get("phase"):
        originals = [dict(name=name, sha256=_sha(data))
                     for name, data in zip(names, blobs, strict=True)]
        require(not macro and phase["top"] == top and phase["sources"] == originals
                and not phase["defines"], "changed source of cold phase projection")
        # The independent phase proof binds these original files to the
        # projection. Its exact output is the sole input to the final miter.
        names = ["projected.sv"]
        digests = [phase["projected_sha256"]]
        require(digests[0] == bindings["phase/projected.sv"] == bindings["input.sv"],
                "changed projected cold input")
    else:
        if macro:
            blobs.append(_memory_model(files, top, bindings))
            names.append("memory-models.v")
        digest = sha256()
        for data in blobs:
            digest.update(len(data).to_bytes(8, "big"))
            digest.update(data)
        require(digest.hexdigest() == row["rtl_sha256"] and
                _sha(b"\n".join(blobs)) == bindings["input.sv"], "changed cold RTL input")
        digests = [_sha(b) for b in blobs]
    expected, roots = {}, []
    for i, digest in enumerate(digests):
        name = f"gold_{i}.sv" if i else "gold.sv"
        roots.append(name)
        expected["formal/rtl/" + name] = expected["formal/" + name] = digest
    staged = {name: digest for name, digest in bindings.items()
              if re.fullmatch(r"formal/(?:rtl/)?gold(?:_[0-9]+)?\.svh?", name)}
    require(staged == expected, "changed cold proof source or dependency order")
    reference = gold.native_recipe(top, {}, [], roots, proof_engine="redproof-native")
    require(_sha((json.dumps(reference, indent=2) + "\n").encode()) ==
            bindings["formal/gold.recipe.json"], "changed cold reference parameters")
    return names


def check_sources(row, signed, recipe):
    """Reconstruct default inputs and options without running a physical compile."""
    paths = [(ROOT / Path(name)).resolve(strict=True) for name in row["inputs"]]
    require(paths and all(p.is_relative_to(ROOT) for p in paths), "invalid cold RTL path")
    files, top = resolve(paths)
    require(row["top"] == signed["top"] == top, "changed cold top")
    defaults = signature(weave.compile_chip).parameters
    opts = optimize.Options()
    phase = signed.get("phase")
    graph = opened = None
    if not phase:
        # The same front-end cut decides whether automatic compilation
        # selects the clustered mapper, including its size-dependent budget.
        graph, opened = near_flow.infer(
            files, top, adder=defaults["adder"].default, case_style=defaults["case_style"].default
        )
    macro = not phase and graph is None
    require(bool(signed.get("macros")) == macro, "unexpected cold memory binding")
    names = _sources(row, signed, files, top, macro)
    if opened is not None:
        opts = near_flow.defaults(opts, opened)
    process = weave.load_process(weave.PDK)
    limits = constraints._limits(opts)
    request = dict(format=constraints._FORMAT, top=top, limits=limits, process=process)
    require(signed["constraints"]["requested_process_sha256"]
            == signed["constraints"]["effective_process_sha256"] == constraints._digest(process),
            "non-default cold process")
    for name, data in (("process.json", process), ("constraints.json", request)):
        text = json.dumps(data, ensure_ascii=False, indent=2)
        require(signed["bindings"][name] in {_sha(blob) for blob in _text_bytes(text)},
                "changed cold process or constraint file")
    expected = dict(top=top, files=names, parameters={}, defines=[], proof_engine="redproof-native",
                    constraints_sha256=constraints._digest(request))
    for key in ("frontend", "display", "trace", "cycles", "limit", "auto_edges", "auto_inputs"):
        expected[key] = defaults[key].default
    physical = asdict(opts)
    if macro:
        # Hierarchical recipes persist only the options consumed by the
        # memory assembler, plus the common physical budget fields.
        physical = {k: physical[k] for k in
                    ("base", "mapper", "effort", "objective", "clock_source", "half_rt")}
        physical.update(macro="chip", bank_limit=defaults["bank_limit"].default, **limits)
    else:
        physical["wall_budget"] = defaults["wall_budget"].default
        expected.update(adder=defaults["adder"].default, case_style=defaults["case_style"].default,
                        display=opened is None, power_on=bool(phase or opened is not None))
        if signed["pads"]["run"]:
            # These cold trials use the neutral switch word with no forced reset.
            expected.update(auto_inputs="0" * signed["pads"]["inputs"], reset_input=None)
    physical["return_path"] = defaults["return_path"].default
    expected["physical"] = physical
    # Canonical JSON keeps false, zero and floating-point overrides distinct.
    require(constraints._digest(recipe) == constraints._digest(expected),
            "non-default cold recipe or input order")
