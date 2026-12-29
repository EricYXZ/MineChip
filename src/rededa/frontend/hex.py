"""A four-bit signal-strength language and independent reference RTL."""

from __future__ import annotations

import itertools
import random
import re

FORMAT = "minechip/hex-1"
BINARY = ("add", "sub", "compare", "ge", "max")
UNARY = ("invert", "decode")
RESERVED = {"held", "stored", "y", "module", "input", "output", "wire", "reg", "assign"}


def require(ok, reason):
    if not ok:
        raise ValueError("Hex: " + reason)


def ports(spec):
    from . import hexflow

    if hexflow.is_flow(spec):
        return hexflow.ports(spec)
    require(
        isinstance(spec, dict)
        and set(spec) == {"format", "top", "input", "stages"}
        and spec["format"] == FORMAT,
        f"expected {FORMAT} with top, input and stages",
    )
    stages = spec["stages"]
    require(isinstance(stages, list) and 1 <= len(stages) <= 32, "use 1..32 stages")
    result = {}

    def name(value, width):
        require(
            isinstance(value, str)
            and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,63}", value)
            and value not in RESERVED
            and not re.fullmatch(r"(?:n|y|sum)[0-9]+", value),
            f"invalid or reserved name {value!r}",
        )
        require(value not in result, f"provide a distinct external input for {value}")
        if width:
            result[value] = width

    name(spec["top"], 0)
    name(spec["input"], 4)
    for i, stage in enumerate(stages):
        require(isinstance(stage, dict) and isinstance(stage.get("op"), str), f"invalid stage {i}")
        op = stage["op"]
        if op in BINARY:
            require(set(stage) == {"op", "arg"}, f"{op} requires an arg")
            if type(stage["arg"]) is int:
                require(0 <= stage["arg"] <= 15, "strength must be in 0..15")
            else:
                name(stage["arg"], 4)
        elif op == "latch":
            require(
                set(stage) == {"op", "enable"} and 1 not in result.values(),
                "use one transparent-high latch with a dedicated enable",
            )
            name(stage["enable"], 1)
        elif op == "mux16":
            require(
                set(stage) == {"op", "data"}
                and isinstance(stage["data"], list)
                and len(stage["data"]) == 16,
                "mux16 requires sixteen named strength inputs",
            )
            for item in stage["data"]:
                name(item, 4)
        else:
            require(op in UNARY and set(stage) == {"op"}, f"unsupported stage {op}")
            require(op != "decode" or i + 1 == len(stages), "decode must be the last stage")
    require(len(result) <= 64, "too many external inputs")
    return result


def outputs(spec):
    from . import hexflow

    if hexflow.is_flow(spec):
        return list(spec["outputs"])
    return [f"y{i}" for i in range(16)] if spec["stages"][-1]["op"] == "decode" else ["y"]


def reference(spec):
    """Generate the independent RTL contract. The latch is cut at the retained value."""
    from . import hexflow

    if hexflow.is_flow(spec):
        return hexflow.reference(spec)
    pins = ports(spec)
    stateful = 1 in pins.values()
    names = [("input " if bits == 1 else "input [3:0] ") + name for name, bits in pins.items()]
    if stateful:
        names += ["input [3:0] held", "output [3:0] stored"]
    names += ["output [3:0] " + name for name in outputs(spec)]
    lines = [f"module {spec['top']}(" + ", ".join(names) + ");"]
    value = spec["input"]
    for i, stage in enumerate(spec["stages"]):
        op = stage["op"]
        arg = stage.get("arg")
        b = f"4'd{arg}" if type(arg) is int else arg
        key = f"n{i}"
        if op == "decode":
            for j, y in enumerate(outputs(spec)):
                lines.append(f"assign {y} = ({value} == 4'd{j}) ? 4'hf : 4'h0;")
            break
        if op == "add":
            lines += [f"wire [4:0] sum{i};", f"assign sum{i} = {{1'b0,{value}}} + {{1'b0,{b}}};"]
            expr = f"sum{i}[4] ? 4'hf : sum{i}[3:0]"
        elif op == "sub":
            expr = f"({value} < {b}) ? 4'd0 : {value} - {b}"
        elif op == "compare":
            expr = f"({value} >= {b}) ? {value} : 4'd0"
        elif op == "ge":
            expr = f"({value} >= {b}) ? 4'hf : 4'd0"
        elif op == "max":
            expr = f"({value} > {b}) ? {value} : {b}"
        elif op == "invert":
            expr = f"~{value}"
        elif op == "latch":
            expr = f"{stage['enable']} ? {value} : held"
            lines.append(f"assign stored = {key};")
        elif op == "mux16":
            expr = stage["data"][-1]
            for j in range(14, -1, -1):
                expr = f"({value} == 4'd{j}) ? {stage['data'][j]} : ({expr})"
        lines.extend([f"wire [3:0] {key};", f"assign {key} = {expr};"])
        value = key
    else:
        lines.append(f"assign y = {value};")
    lines.append("endmodule")
    return "\n".join(lines) + "\n"


def evaluate(spec, inputs, held):
    """Numerical oracle, independent of both RedProof and the comparator models."""
    from . import hexflow

    if hexflow.is_flow(spec):
        return hexflow.evaluate(spec, inputs, held)
    value = inputs[spec["input"]]
    for stage in spec["stages"]:
        op = stage["op"]
        b = stage.get("arg")
        if isinstance(b, str):
            b = inputs[b]
        if op == "add":
            value = min(15, value + b)
        elif op == "sub":
            value = max(0, value - b)
        elif op == "max":
            value = max(value, b)
        elif op == "compare":
            value = value if value >= b else 0
        elif op == "ge":
            value = 15 * int(value >= b)
        elif op == "invert":
            value = 15 - value
        elif op == "latch":
            if inputs[stage["enable"]]:
                held = value
            value = held
        elif op == "mux16":
            value = inputs[stage["data"][value]]
        elif op == "decode":
            return ({f"y{i}": 15 * int(i == value) for i in range(16)}, held)
    return {"y": value}, held


def vectors(spec):
    """Change data only with the latch settled. Then close, disturb D and read back."""
    from . import hexflow

    if hexflow.is_flow(spec):
        yield from hexflow.vectors(spec)
        return
    widths = ports(spec)
    analog = [name for name, w in widths.items() if w == 4]
    enable = next((k for k, w in widths.items() if w == 1), None)
    zero = dict.fromkeys(widths, 0)
    yield zero

    def words():
        if len(analog) <= 2:
            yield from itertools.product(range(16), repeat=len(analog))
            return
        # Exhaust each address with each data strength. Other channels have
        # different values so shorted select lines cannot pass on all rows.
        rng = random.Random(149)
        for addr, data in itertools.product(range(16), range(16)):
            yield [addr] + [(data + i - addr) % 16 for i in range(len(analog) - 1)]
        for _ in range(128):
            yield [rng.randrange(16) for _ in analog]

    for word in words():
        pins = dict(zip(analog, word, strict=True))
        if enable:
            yield {**pins, enable: 0}
            yield {**pins, enable: 1}
            yield {**pins, enable: 0}
            yield {**{k: 15 - v for k, v in pins.items()}, enable: 0}
        else:
            yield pins
    if enable:
        # Retain a nonzero value across a real save/reload where possible.
        for v in range(15, -1, -1):
            data = {**zero, analog[0]: v, enable: 1}
            if evaluate(spec, data, 0)[1]:
                yield {**data, enable: 0}
                yield data
                yield {**data, enable: 0}
                break
    yield zero


def stones(level):
    require(type(level) is int and 0 <= level <= 15, "strength must be in 0..15")
    return 0 if not level else 1728 if level == 15 else 1 + (level - 1) * 1728 // 14
