"""Pipeline memory read cones without delaying any write, address or feedback."""

from __future__ import annotations

import re
from pathlib import Path

from ..frontend import arrayinfer, hierarchy, macro_rtl, rtl
from ..export import masterbook
from . import retiming


def _groups(keys):
    result = {}
    for k in keys:
        result.setdefault(k.split("[", 1)[0], []).append(k)
    return result


def _split(files, top, kind, descriptors, config):
    if kind == "chip":
        return macro_rtl.split(
            files, top, descriptors, allow_registers=True, frontend="native", **config
        )
    return arrayinfer.split(
        files,
        top,
        allow_feedback=True,
        allow_dual=True,
        allow_two_reads=True,
        allow_rom=True,
        frontend="native",
        **config,
    )


def detect(files, top, kwargs, config, folder):
    """Use the same hard-memory cut as P&R. Never lower the cells into FFs."""
    kind = kwargs.get("macro", "auto")
    if kind == "logic":
        return None
    text = "\n".join(Path(p).read_text(encoding="utf-8-sig") for p in files)
    text = re.sub(r"//[^\n]*|/\*.*?\*/", "", text, flags=re.S)
    libraries = kwargs.get("libraries") or masterbook.bundled_bindings(text)
    if kind == "auto":
        if libraries or re.search(r"\b(?:minechip|rededa)_(?:rom|sram(?:_1r1w|_2r1w)?)\b", text):
            kind = "chip"
        elif re.search(r"\]\s*\[|\]\s*<=|\]\s*\w+\s*\[|\x60include", text):
            kind = "inferred"
        else:
            return None
    if kind not in ("chip", "inferred", "sram", "rom"):
        raise ValueError("pipeline: unrecognized memory type")
    specs, _ = hierarchy.catalog(libraries)
    descriptors = [s.descriptor for s in specs.values()]
    design = _split(files, top, kind, descriptors, config)
    if not design or not design.instances:
        if kwargs.get("macro", "auto") == "auto":
            return None
        raise ValueError("pipeline: no supported memory cut in the requested top")
    models = hierarchy.reference_models(design, specs)
    roots = list(files)
    if models:
        folder.mkdir(parents=True, exist_ok=True)
        p = folder / "source-models.v"
        p.write_text("\n".join(models.values()), encoding="utf-8", newline="\n")
        roots.append(p)
    info = dict(kind=kind, units=len(files), descriptors=descriptors)
    return design, roots, info


def recover(staged, top, info, config):
    return _split(staged[: info["units"]], top, info["kind"], info["descriptors"], config)


def _subgraph(d, chosen, *, state=False):
    """Give the scalar ports local names while preserving every original bit."""
    graph = rtl.Graph()
    graph.initial_state = {}
    leaf = {1: 1}
    qnames = {pair[0]: k for k, pair in d.registers.items()} if state else {}
    ins, outs, states = {}, {}, {}
    for index, (name, key) in enumerate(d.graph.inputs.items()):
        if name in qnames:
            local = f"q{index}"
            states[qnames[name]] = local
            leaf[key] = graph.state_bits[local] = graph.make("IN", local)
        else:
            local = f"i{index}"
            ins[local] = name
            leaf[key] = graph.inputs[local] = graph.make("IN", local)
            graph.ports[local] = ("In", [local])

    def pin(x):
        return leaf[abs(x)] * (1 if x > 0 else -1)

    for key, (op, parents) in d.graph.nodes.items():
        if key not in leaf:
            leaf[key] = graph.make(op, *(pin(x) for x in parents))
    if state:
        graph.clock = "clk"
        graph.ports["clk"] = ("In", ["clk"])
        for k, (_, data) in d.registers.items():
            graph.next_bits[states[k]] = pin(d.graph.outputs[data])
            if k in getattr(d.graph, "initial_state", {}):
                graph.initial_state[states[k]] = d.graph.initial_state[k]
    for idx, name in enumerate(chosen):
        local = f"o{idx}"
        outs[local] = name
        graph.outputs[local] = pin(d.graph.outputs[name])
        graph.ports[local] = ("Out", [local])
    return rtl.trim(graph), ins, outs, states


def emit(d, top, request):
    from . import pipeline

    prefix = "mc_mem_"
    while any(k.startswith(prefix) for k in d.inputs + d.outputs + [d.clock or ""]):
        prefix += "_"
    clock = d.clock or ("clk" if "clk" not in _groups(d.inputs + d.outputs) else prefix + "clk")
    ports = [f"    input wire {clock}"]
    for direction, group in (("In", d.inputs), ("Out", d.outputs)):
        ports += [pipeline._port(k, direction, bits) for k, bits in _groups(group).items()]
    declarations, lines, modules = [], [], []
    correspondence = {}
    bindings = {k: k for k in d.inputs + d.outputs}
    for i, inst in enumerate(d.instances):
        name = f"{prefix}m{i}"
        width = inst.width
        params = [f".DEPTH({inst.depth})", f".WIDTH({width})"]
        if inst.kind == "rom":
            init = sum(v << (width * j) for j, v in enumerate(inst.words))
            params.append(f".INIT({inst.depth * width}'h{init:x})")
        pins = [] if inst.kind == "rom" else [f".clk({clock})"]
        for group in (inst.inputs, inst.outputs):
            for key, bits in _groups(group).items():
                bus = f"{name}_{key}"
                span = f"[{len(bits) - 1}:0] " if len(bits) > 1 else ""
                declarations.append(f"    wire {span}{bus};")
                pins.append(f".{key}({bus})")
                for j, k in enumerate(bits):
                    bindings[group[k]] = f"{bus}[{j}]" if len(bits) > 1 else bus
        lines.append(f"    minechip_{inst.kind} #({', '.join(params)}) {name}({', '.join(pins)});")
        for local, source in inst.state.items():
            correspondence[source] = dict(op="BUF", pins=[f"{name}.{local}"], invert=False)
    # The write cones and registers see the current inputs, never delayed samples.
    controls = [v for cell in d.instances for v in cell.inputs.values()]
    same = request == "retime"
    if same and not d.registers:
        raise ValueError("pipeline: asynchronous memory outputs need a positive response latency")
    if same:
        controls.extend(d.outputs)
    elif d.registers:
        # Expose peripheral Q bits to the independently scheduled response.
        for i, (k, (q, data)) in enumerate(d.registers.items()):
            reg = f"{prefix}q{i}"
            signal = reg + "_d"
            declarations += [f"    reg {reg};", f"    wire {signal};"]
            flipped = bool(getattr(d.graph, "initial_state", {}).get(k))
            phase = "~" if flipped else ""
            lines.append(f"    always @(posedge {clock}) {reg} <= {phase}{signal};")
            bindings[q], bindings[data] = phase + reg, signal
            correspondence[k] = dict(op="BUF", pins=[reg], invert=flipped)
            controls.append(data)

    def attach(mod, instance, ins, outs, use_clock):
        pairs = [f".{k}({bindings[v]})" for k, v in {**ins, **outs}.items()]
        if use_clock:
            pairs.insert(0, f".clk({clock})")
        lines.append(f"    {mod} {instance}({', '.join(pairs)});")

    graph, ins, outs, states = _subgraph(d, controls, state=same)
    mod = top + "_mc_access"
    if same:
        body, plan = retiming.emit(graph, mod, "backward", "retime", zero_parked=True)
        modules.append(body.decode())
        for source, local in states.items():
            rule = plan["correspondence"][local]
            correspondence[source] = {**rule, "pins": ["access." + p for p in rule["pins"]]}
        extra = 0
    else:
        # Serialize current-cycle logic exactly once, sharing common subexpressions.
        body = [
            f"module {mod}("
            + ", ".join([f"input wire {k}" for k in ins] + [f"output wire {k}" for k in outs])
            + ");"
        ]
        ids = {v: k for k, v in graph.inputs.items()}
        ids[1] = "1'b1"

        def ref(x):
            return ("~" if x < 0 else "") + ids[abs(x)]

        for key, (op, args) in graph.nodes.items():
            if key not in ids:
                ids[key] = f"n{key}"
                expr = (" ^ " if op == "XOR" else " | ").join(map(ref, args))
                body.append(f"    wire n{key} = {expr};")
        body.extend(f"    assign {k} = {ref(v)};" for k, v in graph.outputs.items())
        modules.append("\n".join(body + ["endmodule", ""]))
        read, left, right, _ = _subgraph(d, d.outputs)
        stages = (
            request.split("+")[1]
            if isinstance(request, str) and re.fullmatch(r"retime\+\d+", request)
            else request
        )
        data, plan = pipeline.emit(read, top + "_mc_response", stages)
        extra = plan["physical_cycles"]
        modules.append(data.decode())
        attach(top + "_mc_response", "response", left, right, True)
    attach(mod, "access", ins, outs, same)
    before = int(bool(d.clock))
    plan.update(
        format="minechip/memory-pipeline-1",
        clock=clock,
        request=request,
        extra_cycles=extra,
        source_cycles=before,
        physical_cycles=before + extra,
        correspondence=correspondence,
        memories=[i.kind for i in d.instances],
        write_latency_change=0,
    )
    code = "\n".join(
        [
            f"module {top} (",
            ",\n".join(ports),
            ");",
            *declarations,
            *lines,
            "endmodule",
            "",
            *modules,
        ]
    )
    return code.encode(), plan
