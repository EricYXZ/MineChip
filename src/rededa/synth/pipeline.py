"""Schedule feed-forward streams, feedback cuts and memory read responses."""

from __future__ import annotations

from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from .. import gold, redproof, rtl
from ..export import dump
from ..verify import latency, retiming as state_proof
from . import memory_pipeline, retiming


def _require(condition, reason):
    if not condition:
        raise ValueError(f"pipeline: {reason}")


def _flatten(original):
    """Remove feed-forward delays only if every nonconstant path has one age."""
    _require(not original.initial_state, "preset registers require a separate power-up contract")
    state = {wire: original.next_bits[k] for k, wire in original.state_bits.items()}
    dag = TopologicalSorter()
    for node, (op, pins) in original.nodes.items():
        if node in state:
            dag.add(node, abs(state[node]))
        else:
            dag.add(node, *(map(abs, pins) if op not in ("IN", "TRUE") else ()))
    unfolded = rtl.Graph()
    unfolded.ports = original.ports
    unfolded.inputs = {name: unfolded.make("IN", name) for name in original.inputs}
    ages = {1: None}
    remap = {1: 1}

    def signal(lit):
        return remap[abs(lit)] * (1 if lit > 0 else -1)

    def age(references):
        group = {ages[abs(key)] for key in references} - {None}
        _require(len(group) <= 1, "different sample ages meet at an endpoint or gate")
        return next(iter(group), None)

    try:
        order = tuple(dag.static_order())
    except CycleError as exc:
        raise ValueError(
            "pipeline: feedback and enables that hold state cannot be retimed"
        ) from exc
    for node in order:
        op, pins = original.nodes[node]
        if node == 1:
            continue
        if node in state:
            data = state[node]
            remap[node] = signal(data)
            span = ages[abs(data)]
            ages[node] = None if span is None else span + 1
        elif op == "IN":
            remap[node] = unfolded.inputs[pins[0]]
            ages[node] = 0
        else:
            ages[node] = age(pins)
            remap[node] = unfolded.make(op, *(signal(x) for x in pins))
    before = age(original.outputs.values())
    _require(
        before is not None and before <= 16 and bool(before) == bool(original.clock),
        "expected a nonconstant combinational cone or 1..16 feed-forward stages",
    )
    unfolded.outputs = {name: signal(v) for name, v in original.outputs.items()}
    return unfolded, before


def _weights(graph):
    weights = {}
    arrivals = {}
    for key, (op, args) in graph.nodes.items():
        weights[key] = (
            3 if op == "XOR" else max(1, (len(args) - 1).bit_length()) if op == "OR" else 0
        )
        arrivals[key] = (
            weights[key] + max((arrivals[abs(x)] for x in args), default=0) if weights[key] else 0
        )
    return weights, arrivals


def _partition(graph, stages, weights, arrivals):
    """Compare early/late layerings and share each register crossing by source."""
    depth = max(1, max(arrivals.values()))
    remaining = dict.fromkeys(graph.nodes, 0)
    for node, (op, args) in reversed(graph.nodes.items()):
        if not weights[node]:
            continue
        for pin in map(abs, args):
            remaining[pin] = max(remaining[pin], remaining[node] + weights[node])
    best = None
    for name in ("early", "late", "balanced"):
        layer = {}
        for node in graph.nodes:
            lo = max(0, arrivals[node] * stages - 1) // depth
            hi = max(lo, ((depth - remaining[node]) * stages - 1) // depth)
            layer[node] = (
                min(stages - 1, {"early": lo, "late": hi, "balanced": (lo + hi) // 2}[name])
                if weights[node]
                else 0
            )
        costs = [0] * stages
        delay = {}
        last = dict(layer)
        for key, (_, args) in graph.nodes.items():
            index = layer[key]
            if weights[key]:
                for pin in map(abs, args):
                    last[pin] = max(last[pin], index)
                delay[key] = weights[key] + max(
                    (delay[abs(v)] for v in args if layer[abs(v)] == index), default=0
                )
            else:
                delay[key] = 0
            costs[index] = max(costs[index], delay[key])
        for pin in map(abs, graph.outputs.values()):
            last[pin] = stages
        registers = [0] * stages
        for node in graph.nodes:
            if node == 1:
                continue
            for level in range(layer[node], last[node]):
                registers[level] += 1
        rank = max(costs), sum(registers), max(registers)
        if best is None or rank < best[0]:
            best = rank, layer, last, dict(schedule=name, logic_weights=costs, registers=registers)
    return best[1:]


def _port(name, direction, labels):
    _require(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", name), "simple ANSI port names required")
    width = ""
    if len(labels) > 1:
        indices = [int(label[len(name) + 1 : -1]) for label in labels]
        width = f"[{indices[-1]}:{indices[0]}] "
    return f"    {'input' if direction == 'In' else 'output'} wire {width}{name}"


def emit(original, top, request):
    graph, before = _flatten(original)
    weights, arrivals = _weights(graph)
    if request == "retime":
        _require(before > 0, "retiming needs an existing register pipeline")
        stages = before
    elif request == "auto":
        stages = max(1, min(8, (max(arrivals.values()) + 3) // 4))
    else:
        _require(
            type(request) is int or isinstance(request, str) and request.isdecimal(),
            "supply auto, retime or a stage count of 1..16",
        )
        stages = int(request)
    _require(1 <= stages <= 16, "stage count must be 1..16")
    layer, last, plan = _partition(graph, stages, weights, arrivals)
    _require(sum(plan["registers"]) <= 2048, "more than 2048 pipeline bits")
    prefix = "mc_pipe_"
    while any(name.startswith(prefix) for name in graph.ports):
        prefix += "_"
    ports = [_port(k, d, labels) for k, (d, labels) in graph.ports.items()]
    clock = original.clock
    if clock is None:
        clock = "clk" if "clk" not in graph.ports else prefix + "clk"
        ports.insert(0, f"    input wire {clock}")

    def ref(pin, index):
        key = abs(pin)
        op, args = graph.nodes[key]
        if key == 1:
            return "1'b1" if pin > 0 else "1'b0"
        _require(layer[key] <= index <= last[key], "invalid stage dependency")
        value = args[0] if op == "IN" and index == 0 else f"{prefix}{key}_{index}"
        return value if pin > 0 else "~" + value

    wires = []
    registers = []
    equations = []
    captures = []
    for node, (op, args) in graph.nodes.items():
        if node == 1:
            continue
        level = layer[node]
        if op != "IN":
            dest = ref(node, level)
            wires.append(f"    wire {dest};")
            text = (" ^ " if op == "XOR" else " | ").join(ref(v, level) for v in args)
            equations.append(f"    assign {dest} = {text};")
        for age in range(level, last[node]):
            q = ref(node, age + 1)
            registers.append(f"    reg {q};")
            captures.append(f"        {q} <= {ref(node, age)};")
    outputs = [f"    assign {name} = {ref(pin, stages)};" for name, pin in graph.outputs.items()]
    lines = [
        "// Generated by MineChip. Outputs are valid after pipeline fill.",
        f"module {top} (",
        ",\n".join(ports),
        ");",
        *wires,
        *registers,
        *equations,
        f"    always @(posedge {clock}) begin",
        *captures,
        "    end",
        *outputs,
        "endmodule",
        "",
    ]
    plan.update(
        format="minechip/pipeline-1",
        source_cycles=before,
        physical_cycles=stages,
        clock=clock,
        request=request,
    )
    return "\n".join(lines).encode("utf-8"), plan


def _experiments(graph):
    flat, before = _flatten(graph)
    depth = max(_weights(flat)[1].values())
    return sorted(
        {
            1,
            min(2, max(1, depth)),
            min(3, max(1, depth)),
            min(6, max(1, (depth + 5) // 6)),
            before or 1,
        }
    )


def _metrics(row):
    return {
        k: row[k] for k in ("blocks", "volume", "delay_rt", "period_gt", "wallclock") if k in row
    }


def _winner(trials):
    valid = [row for row in trials if "rejected" not in row]
    if not valid:
        failures = " / ".join(dict.fromkeys(row["rejected"] for row in trials))
        raise ValueError("no legal pipeline: " + failures)

    def rank(row):
        return (
            row.get("wallclock", {}).get("cycle_ms", 0)
            if row.get("objective") == "wallclock"
            else 0,
            row.get("period_gt", 2 * row["delay_rt"] + 4),
            row["blocks"],
            row["volume"],
            row["stages"],
        )

    return min(valid, key=rank)


def _stateful(graph, request):
    if not graph.state_bits:
        return False
    if isinstance(request, str) and re.fullmatch(r"retime\+\d+", request):
        return True
    if request not in ("auto", "retime"):
        return False
    try:
        _flatten(graph)
    except ValueError:
        return True
    return False


def _automatic(graph, top, options, kwargs, *, recurrent=False):
    from .. import optimize, weave

    _require(
        not options.floorplan and not options.lamp_panel and not options.activity_edges,
        "automatic stage search needs unconstrained register positions",
    )
    process = weave.load_process(Path(kwargs.get("process", weave.PDK)))
    trials = []
    with TemporaryDirectory(prefix="minechip-stage-search-") as scratch:
        for count in retiming.candidates(graph) if recurrent else _experiments(graph):
            row = dict(stages=1, schedule=count) if recurrent else dict(stages=count)
            if options.objective == "wallclock":
                row["objective"] = "wallclock"
            trials.append(row)
            try:
                path = Path(scratch) / f"trial_{count}.sv"
                path.write_bytes(
                    retiming.emit(graph, top, count, "auto")[0]
                    if recurrent
                    else emit(graph, top, count)[0]
                )
                staged = rtl.read_design(
                    path,
                    top,
                    adder=kwargs.get("adder", "auto"),
                    case_style=kwargs.get("case_style", "priority"),
                    frontend="native",
                )
                result = optimize.search(
                    staged,
                    process,
                    options,
                    [],
                    workdir=Path(scratch) / str(count),
                    return_path=kwargs.get("return_path", "auto"),
                    wall_budget=kwargs.get("wall_budget"),
                )
                row.update(_metrics(result[0]))
                del result
            except (ValueError, TimeoutError) as exc:
                row["rejected"] = str(exc)
    chosen = _winner(trials)
    generated, plan = (
        retiming.emit(graph, top, chosen["schedule"], "auto")
        if recurrent
        else emit(graph, top, chosen["stages"])
    )
    plan.update(request="auto", trials=trials)
    return generated, plan


def prepare(files, top, out, request, kwargs, options):
    _require(
        kwargs.get("frontend", "native") == "native"
        and kwargs.get("proof_engine") in (None, "redproof-native"),
        "native HDL and RedProof are required",
    )
    _require(
        not kwargs.get("cell") and not kwargs.get("reuse_macros"),
        "submitted cells and frozen placements cannot be repipelined",
    )
    _require(
        options.mapper not in ("bulb", "compound") and not options.clock_gating,
        "fixed cells and local clock gating cannot be pipelined",
    )
    folder = out / "pipeline"
    _require(not folder.exists() and not (out / "report.json").exists(), "use a fresh --out")
    config = dict(
        parameters=kwargs.get("parameters") or {},
        defines=kwargs.get("defines") or (),
        include_dirs=kwargs.get("include_dirs") or (),
    )
    lowering = dict(
        adder=kwargs.get("adder", "auto"), case_style=kwargs.get("case_style", "priority")
    )
    memory = memory_pipeline.detect(files, top, kwargs, config, folder)
    if memory is not None:
        graph, files, memory_info = memory
        generated, plan = memory_pipeline.emit(graph, top, request)
    else:
        graph = rtl.read_design(files, top, frontend="native", **lowering, **config)
        recurrent = _stateful(graph, request)
        if request == "auto":
            generated, plan = _automatic(graph, top, options, kwargs, recurrent=recurrent)
        elif recurrent:
            generated, plan = retiming.emit(graph, top, "backward", request)
        else:
            generated, plan = emit(graph, top, request)
    ref = gold.elaborate(
        files, top, graph.state_bits, folder / "formal", proof_engine="redproof-native", **config
    )
    manifest = folder / "formal/rtl/manifest.json"
    source = dict(
        top=top,
        files=[p.name for p in files],
        parameters=config["parameters"],
        defines=config["defines"],
        state=list(graph.state_bits),
        **lowering,
        rtl_sha256=ref.source_digest,
        source_manifest_sha256=sha256(manifest.read_bytes()).hexdigest(),
    )
    if memory is not None:
        source["memory"] = memory_info
    if "correspondence" in plan:
        source["sampling_version"] = 1
        _sampling(plan)
    dump(folder / "source.json", source)
    (folder / "input.sv").write_bytes(b"\n".join(p.read_bytes() for p in files))
    path = folder / "generated.sv"
    path.write_bytes(generated)
    options = {
        **kwargs,
        "parameters": {},
        "include_dirs": (),
        "defines": (),
        "macro": "chip" if memory is not None else "logic",
        "libraries": (),
    }
    print(
        f"Pipeline | {plan['source_cycles']} -> {plan['physical_cycles']} cycles | {sum(plan['registers'])} bits",
        flush=True,
    )
    return [path], options, (ref, plan)


def _sampling(plan):
    """A response FF sees the address and state stable *before* its edge."""
    added = plan["extra_cycles"]
    plan.update(
        sample_phase="before_rising_edge" if added else "same_cycle",
        first_valid_edge=added,
    )


def _check(ref, physical, plan, folder, **options):
    if "correspondence" in plan:
        return state_proof.check(ref, physical, plan, folder / "latency", **options)
    return latency.check(
        ref, physical, plan["source_cycles"], plan["physical_cycles"], folder / "latency", **options
    )


def finish(out, report, design, timeout_ms):
    ref, plan = design
    folder = out / "pipeline"
    proof = _check(
        ref,
        redproof._read(out / "physical.json"),
        plan,
        folder,
        top=report["top"],
        timeout_ms=timeout_ms,
    )
    report["formal"]["latency"] = proof
    report["pipeline"] = plan
    dump(out / "formal/equivalence.json", report["formal"])
    dump(out / "report.json", report)
    recipe = redproof._read(out / "recipe.json")
    recipe["pipeline"] = plan["request"]
    dump(out / "recipe.json", recipe)
    print(
        "Fixed-latency proof |",
        proof["status"],
        "|",
        proof["checked_bits"],
        "output bits",
        flush=True,
    )


def audit(out, report, recipe, physical):
    from minechip.verify import _sources

    folder = out / "pipeline"
    _require(
        folder.is_dir() and folder.resolve().parent == out.resolve(),
        "missing or redirected pipeline evidence",
    )
    source = redproof._read(folder / "source.json")
    top = recipe["top"]
    proof = {
        **source,
        "method": redproof.METHOD,
        "proof_engine": "redproof-native",
        "reference_engine": gold.SELF_ENGINE,
    }
    packed = (folder / "generated.sv").read_bytes()
    if "memory" in source:
        packed += b"\n" + (out / "memory-models.v").read_bytes()
    _require(
        source["top"] == top and (out / "input.sv").read_bytes() == packed,
        "generated circuit differs from the archived pipeline",
    )
    with TemporaryDirectory(prefix="minechip-latency-") as scratch:
        staged = _sources(folder, source, proof, Path(scratch), split=True)
        config = redproof._read(folder / "formal/gold.recipe.json")
        payload = gold.native_payload(staged, config)
        _require(
            redproof._bytes(payload)
            == redproof._bytes(redproof._read(folder / "formal/gold.json")),
            "source reference changed",
        )
        ref = gold.decode(
            payload["modules"][top], source["state"], source["rtl_sha256"], payload["creator"]
        )
        opts = dict(parameters=source["parameters"], defines=source["defines"])
        if "memory" in source:
            graph = memory_pipeline.recover(staged, top, source["memory"], opts)
            regenerated, plan = memory_pipeline.emit(graph, top, recipe["pipeline"])
        else:
            graph = rtl.read_design(
                staged,
                top,
                frontend="native",
                **opts,
                adder=source.get("adder", "ripple"),
                case_style=source.get("case_style", "priority"),
            )
            recurrent = _stateful(graph, recipe["pipeline"])
        if "memory" in source:
            _require(recipe["physical"]["macro"] == "chip", "missing physical memory instances")
        elif recipe["pipeline"] == "auto":
            _require("trials" in report["pipeline"], "missing automatic stage trials")
            trials = report["pipeline"]["trials"]
            _require(
                (
                    [item.get("schedule") for item in trials] == retiming.candidates(graph)
                    and all(item["stages"] == 1 for item in trials)
                )
                if recurrent
                else [item["stages"] for item in trials] == _experiments(graph),
                "unexpected pipeline candidates",
            )
            winner = _winner(trials)
            regenerated, plan = (
                retiming.emit(graph, top, winner["schedule"], "auto")
                if recurrent
                else emit(graph, top, winner["stages"])
            )
            plan.update(request="auto", trials=trials)
            _require(
                _metrics(winner) == _metrics(report["core"]),
                "physical search differs from selected stage budget",
            )
        elif recurrent:
            regenerated, plan = retiming.emit(graph, top, "backward", recipe["pipeline"])
        else:
            regenerated, plan = emit(graph, top, recipe["pipeline"])
        if "sampling_version" in source:
            _require(
                source["sampling_version"] == 1 and "correspondence" in plan,
                "unsupported sampling convention",
            )
            _sampling(plan)
        _require(
            regenerated == (folder / "generated.sv").read_bytes()
            and list(graph.state_bits) == source["state"]
            and redproof._bytes(plan) == redproof._bytes(report["pipeline"]),
            "retiming schedule differs",
        )
    result = _check(
        ref,
        physical,
        plan,
        folder,
        top=top,
        replay=True,
        timeout_ms=report["formal"]["timeout_ms"],
    )
    _require(
        redproof._bytes(report["formal"].get("latency")) == redproof._bytes(result),
        "latency contract differs from independent replay",
    )
    return result
