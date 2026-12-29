"""State-preserving backward retiming for synchronous feedback networks."""

from __future__ import annotations

from copy import deepcopy
import re

from ..frontend.events import specialize


def candidates(graph):
    return ["boundary", "backward", "complement"]


def _enabled(graph, d, q):
    """Recognize an exact hold cofactor. Keep that control on both split flops."""
    todo = [abs(d)]
    seen = set()
    while todo and len(seen) < 4096:
        key = todo.pop()
        if key in seen:
            continue
        seen.add(key)
        op, pins = graph.nodes[key]
        if op != "IN":
            todo.extend(map(abs, pins))
    if q not in seen:
        return None, d
    for control, node in graph.inputs.items():
        if node not in seen:
            continue
        for off in (0, 1):
            if specialize(graph, d, {control: off}) == q:
                active = specialize(graph, d, {control: 1 - off})
                return (-node if off else node), active
    return None, d


def emit(original, top, mode, request, *, zero_parked=False):
    from .pipeline import _port, _require

    graph = deepcopy(original)
    _require(
        mode in candidates(graph) and graph.clock and graph.state_bits, "expected clocked state"
    )
    extra = (
        int(request.split("+")[1])
        if isinstance(request, str) and re.fullmatch(r"retime\+\d+", request)
        else 0
    )
    _require(0 <= extra <= 16, "retime+N requires 0..16 added captures")
    prefix = "mc_rt_"
    while any(name.startswith(prefix) for name in graph.ports):
        prefix += "_"
    ports = [_port(k, d, labels) for k, (d, labels) in graph.ports.items()]
    names = {v: k for k, v in graph.inputs.items()}
    names.update({v: f"{prefix}s{i}" for i, v in enumerate(graph.state_bits.values())})
    names[1] = "1'b1"

    def net(pin):
        return ("~" if pin < 0 else "") + names.get(abs(pin), f"{prefix}n{abs(pin)}")

    regs, wires, equations, events, boot = [], [], [], [], []
    correspondence, holds = {}, {}
    moved = 0

    def register(value, initial=None, enable=None):
        key = f"{prefix}r{len(regs)}"
        regs.append(f"    reg {key};")
        if initial is not None:
            boot.append(f"    initial {key} = 1'b{int(initial)};")
        cond = "" if enable is None else f"if ({net(enable)}) "
        events.append(f"        {cond}{key} <= {value};")
        return key

    for name, q in graph.state_bits.items():
        d = graph.next_bits[name]
        control, data = _enabled(graph, d, q) if mode == "backward" else (None, d)
        op, args = graph.nodes[abs(data)]
        if mode == "backward" and op in ("OR", "XOR") and len(args) <= 6:
            pins, inverse = args, data < 0
            # Push a negative result phase into the data pins. This preserves
            # zero power-up without a preset in a hard-memory assembly.
            if inverse:
                if op == "OR":
                    pins, op = [-p for p in pins], "AND"
                else:
                    pins = [-pins[0], *pins[1:]]
                inverse = False
            moved += 1
        else:
            op = "BUF"
            inverse = mode == "complement"
            pins = [-data if inverse else data]
        # A single high child is a valid preimage of 1 for either OR or XOR.
        seed = graph.initial_state.get(name, 0) ^ int(inverse)
        if zero_parked and seed:
            # An array's parked Qs must be zero. Select the complementary
            # representation instead of introducing an unbuildable preset.
            inverse = not inverse
            if op in ("OR", "AND"):
                op = "OR" if op == "AND" else "AND"
                pins = [-p for p in pins]
            else:
                pins = [-pins[0], *pins[1:]]
            seed = 0
        children = [
            register(
                net(pin),
                int((i == 0 or op == "AND") and seed)
                if not zero_parked and (seed or name in graph.initial_state)
                else None,
                control,
            )
            for i, pin in enumerate(pins)
        ]
        if control is not None:
            holds[name] = net(control)
        wires.append(f"    wire {net(q)};")
        expr = {"XOR": " ^ ", "AND": " & "}.get(op, " | ").join(children)
        equations.append(f"    assign {net(q)} = {'~' if inverse else ''}({expr});")
        correspondence[name] = dict(op=op, pins=children, invert=inverse)

    for node, (op, pins) in graph.nodes.items():
        if op in ("TRUE", "IN"):
            continue
        _require(op in ("OR", "XOR"), "unexpected sequential primitive")
        wires.append(f"    wire {net(node)};")
        expr = (" ^ " if op == "XOR" else " | ").join(net(pin) for pin in pins)
        equations.append(f"    assign {net(node)} = {expr};")
    spans = [len(regs)] + [len(graph.outputs)] * extra
    for name, pin in graph.outputs.items():
        output = net(pin)
        for _ in range(extra):
            output = register(output)
        equations.append(f"    assign {name} = {output};")
    _require(len(regs) <= 2048, "more than 2048 retimed registers")
    lines = [
        "// State correspondence is checked independently against extracted Q and D.",
        f"module {top} (",
        ",\n".join(ports),
        ");",
        *regs,
        *wires,
        *boot,
        *equations,
        f"    always @(posedge {graph.clock}) begin",
        *events,
        "    end",
        "endmodule",
        "",
    ]
    plan = dict(
        format="minechip/state-retime-1",
        request=request,
        schedule=mode,
        clock=graph.clock,
        registers=spans,
        source_cycles=1,
        physical_cycles=1 + extra,
        extra_cycles=extra,
        correspondence=correspondence,
        moved_gates=moved,
        enables=holds,
    )
    return "\n".join(lines).encode(), plan
