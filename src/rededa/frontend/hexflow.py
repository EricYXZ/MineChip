"""Named, fan-out Hex dataflow and its independent four-bit level contract."""

from __future__ import annotations

import itertools
import random
import re

from .hex import BINARY, require

FORMAT = "minechip/hex-2"
MODULAR = ("wrap_add", "wrap_sub")
RESERVED = {
    "input",
    "output",
    "module",
    "endmodule",
    "wire",
    "logic",
    "reg",
    "assign",
    "always",
    "always_latch",
    "if",
    "else",
    "begin",
    "end",
    "inout",
    "integer",
    "__proto__",
    "constructor",
    "prototype",
}


def is_flow(spec):
    return isinstance(spec, dict) and spec.get("format") == FORMAT


def upgrade(spec):
    """Leave all valid legacy circuits byte-for-byte reproducible."""
    if (
        isinstance(spec, dict)
        and set(spec) == {"format", "top", "input", "stages"}
        and spec["format"] == "minechip/hex-1"
        and isinstance(spec["stages"], list)
        and all(isinstance(s, dict) for s in spec["stages"])
        and (len(spec["stages"]) > 32 or sum(s.get("op") == "latch" for s in spec["stages"]) > 1)
    ):
        stages = []
        prev = spec["input"]
        for i, op in enumerate(spec["stages"]):
            require(not ({"id", "from"} & op.keys()), "name branches using minechip/hex-2")
            name = f"step{i}"
            stages.append({"id": name, "from": prev, **op})
            prev = name
        return {**spec, "format": FORMAT, "stages": stages, "outputs": {"y": prev}}
    return spec


def identifier(name):
    require(
        isinstance(name, str)
        and re.fullmatch("[a-zA-Z_][a-zA-Z_0-9]{0,63}", name)
        and not name.startswith("__mc_")
        and name not in RESERVED,
        f"invalid or reserved name {name!r}",
    )
    return name


def state(spec):
    return [s["id"] for s in spec["stages"] if s["op"] == "latch"]


def cut(kind, name):
    return f"__mc_{kind}_{name}" if name else kind


def retained(names, held):
    if type(held) is int and held == 0:
        return dict.fromkeys(names, 0)
    require(
        isinstance(held, dict)
        and set(held) == set(names)
        and all(type(x) is int and 0 <= x < 16 for x in held.values()),
        f"provide a 0..15 held value for each latch {list(names)}",
    )
    return held.copy()


def ports(spec):
    require(
        set(spec) - {"rtl_sha256", "binary_outputs"}
        == {"format", "top", "input", "stages", "outputs"},
        "expected minechip/hex-2 with top, input, stages and outputs",
    )
    identifier(spec["top"])
    root = identifier(spec["input"])
    stages = spec["stages"]
    require(isinstance(stages, list) and len(stages) <= 128, "use up to 128 named stages")
    pins = {root: 4}
    known = {root}
    needed = set()

    def pin(value, width):
        identifier(value)
        require(value not in pins and value not in known, f"provide a distinct input for {value}")
        pins[value] = width

    for i, s in enumerate(stages):
        require(isinstance(s, dict) and isinstance(s.get("op"), str), f"invalid stage {i}")
        name = identifier(s.get("id"))
        require(name not in known and name not in pins, f"duplicate stage {name}")
        src = identifier(s.get("from"))
        require(src in known, f"{name} must read an earlier stage or the main input")
        known.add(name)
        needed.add(src)
        op = s["op"]
        keys = set(s) - {"op", "id", "from"}
        if op in (*BINARY, *MODULAR):
            require(keys == {"arg"}, f"{name} needs one operand")
            arg = s["arg"]
            if type(arg) is int:
                require(0 <= arg <= 15, "strength must be in 0..15")
            elif isinstance(arg, str) and arg in known:
                require(op not in MODULAR, "wrap arithmetic needs a local operand")
                require(arg != name, f"feedback at {name} requires a named latch")
                needed.add(arg)
            elif isinstance(arg, str) and pins.get(arg) == 4:
                # The router fans a single physical barrel out along a restored rail.
                pass
            else:
                pin(arg, 4)
        elif op == "latch":
            require(keys == {"enable"}, "provide a separate active-high latch enable")
            pin(s["enable"], 1)
        elif op == "mux16":
            require(
                keys == {"data"} and isinstance(s["data"], list) and len(s["data"]) == 16,
                "mux16 requires sixteen strength inputs",
            )
            for item in s["data"]:
                pin(item, 4)
        else:
            require(op == "invert" and not keys, f"unsupported named stage {op}")
    out = spec["outputs"]
    require(isinstance(out, dict) and 1 <= len(out) <= 64, "provide 1..64 named outputs")
    if "binary_outputs" in spec:
        require(
            "rtl_sha256" in spec
            and isinstance(spec["binary_outputs"], list)
            and all(isinstance(name, str) and name in out for name in spec["binary_outputs"]),
            "scalar outputs must originate from RTL",
        )
    for name, src in out.items():
        require(identifier(name) not in pins and identifier(src) in known, f"invalid output {name}")
        needed.add(src)
    require(known == needed, f"unused stages {sorted(known - needed)}")
    require(len(pins) <= 64, "too many external inputs")
    return pins


def reference(spec):
    pins = ports(spec)
    names = [("input " if bits == 1 else "input [3:0] ") + name for name, bits in pins.items()]
    for name in state(spec):
        names += [f"input [3:0] {cut('held', name)}", f"output [3:0] {cut('stored', name)}"]
    names += [f"output [3:0] {name}" for name in spec["outputs"]]
    lines = [f"module {spec['top']}(" + ", ".join(names) + ");"]
    wires = {spec["input"]: spec["input"]}
    for i, stage in enumerate(spec["stages"]):
        op = stage["op"]
        a = wires[stage["from"]]
        arg = stage.get("arg")
        b = f"4'd{arg}" if type(arg) is int else wires.get(arg, arg)
        key = wires[stage["id"]] = f"__mc_level_{i}"
        lines.append(f"wire [3:0] {key};")
        if op == "add":
            acc = f"__mc_sum_{i}"
            lines += [f"wire [4:0] {acc};", f"assign {acc} = {{1'b0,{a}}} + {{1'b0,{b}}};"]
            expr = f"{acc}[4] ? 4'hf : {acc}[3:0]"
        elif op in MODULAR:
            symbol = "+" if op == "wrap_add" else "-"
            expr = f"{a} {symbol} {b}"
        elif op == "sub":
            expr = f"({a} < {b}) ? 4'd0 : {a} - {b}"
        elif op == "compare":
            expr = f"({a} >= {b}) ? {a} : 4'd0"
        elif op == "ge":
            expr = f"({a} >= {b}) ? 4'hf : 4'd0"
        elif op == "max":
            expr = f"({a} > {b}) ? {a} : {b}"
        elif op == "invert":
            expr = f"~{a}"
        elif op == "latch":
            expr = f"{stage['enable']} ? {a} : {cut('held', stage['id'])}"
            lines.append(f"assign {cut('stored', stage['id'])} = {key};")
        elif op == "mux16":
            expr = stage["data"][-1]
            for j in range(14, -1, -1):
                expr = f"({a} == 4'd{j}) ? {stage['data'][j]} : ({expr})"
        lines.append(f"assign {key} = {expr};")
    lines.extend(f"assign {k} = {wires[v]};" for k, v in spec["outputs"].items())
    return "\n".join([*lines, "endmodule", ""])


def operate(op, a, b):
    if op == "add":
        return min(15, a + b)
    if op == "sub":
        return max(0, a - b)
    if op == "wrap_add":
        return (a + b) % 16
    if op == "wrap_sub":
        return (a - b) % 16
    if op == "max":
        return max(a, b)
    if op == "compare":
        return a if a >= b else 0
    if op == "ge":
        return 15 * int(a >= b)
    require(op == "invert", f"unexpected expression {op}")
    return 15 - a


def evaluate(spec, inputs, held):
    current = inputs.copy()
    q = retained(state(spec), held)
    for stage in spec["stages"]:
        name, op = stage["id"], stage["op"]
        src = current[stage["from"]]
        if op == "latch":
            if inputs[stage["enable"]]:
                q[name] = src
            current[name] = q[name]
        elif op == "mux16":
            current[name] = inputs[stage["data"][src]]
        else:
            arg = stage.get("arg")
            current[name] = operate(op, src, current.get(arg, arg))
    return {n: current[k] for n, k in spec["outputs"].items()}, q


def vectors(spec):
    widths = ports(spec)
    data = [k for k, w in widths.items() if w == 4]
    control = [k for k, w in widths.items() if w == 1]
    zero = dict.fromkeys(widths, 0)
    yield zero
    if not control and len(data) <= 2:
        for word in itertools.product(range(16), repeat=len(data)):
            yield dict(zip(data, word, strict=True))
    else:
        rng = random.Random(2604)
        count = 16 if control else 256
        for i in range(count):
            frame = {**zero, data[0]: i % 16}
            for j, pin in enumerate(data[1:]):
                frame[pin] = (
                    (i // 16 + j - i % 16) % 16 if not control and j < 16 else rng.randrange(16)
                )
            yield frame
            if control:
                # Open all gates, close all of them and perturb the data.
                # Independently clock each stage in topological order as well.
                yield {**frame, **dict.fromkeys(control, 1)}
                yield frame
                changed = {**frame, **{k: 15 - frame[k] for k in data}}
                yield changed
                for gate in control:
                    yield {**changed, gate: 1}
                    yield changed
        if control:
            # Seek a non-zero retained state, including stages with complementary data.
            best = max(
                ({**zero, data[0]: level, **dict.fromkeys(control, 1)} for level in range(16)),
                key=lambda row: sum(evaluate(spec, row, 0)[1].values()),
            )
            closed = {**best, **dict.fromkeys(control, 0)}
            yield closed
            yield best
            yield closed
    yield zero
