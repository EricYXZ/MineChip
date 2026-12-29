"""Nominate a physical 1RW word array from structural RTL, without a bit-blast.

The recognizer only uses the synthesis frontend's constant evaluator for
dimensions. The complete unmodified source still goes through a separate
reference elaboration and the extracted physical array must prove equivalent.
"""

from __future__ import annotations

from .. import native_hdl as hdl
from .. import reference_rtl_parse as sv


def _require(condition, why):
    if not condition:
        raise ValueError(f"native 1RW SRAM: {why}")


def _name(expr):
    _require(expr and expr.op == "id", "expected a direct port or memory name")
    return expr.value


def probe(paths, top, *, parameters=None, include_dirs=(), defines=()):
    """Try the dedicated 1RW geometry before considering a mixed macro design."""
    try:
        return bind(
            paths, top, parameters=parameters or {}, include_dirs=include_dirs, defines=defines
        )
    except (ValueError, OverflowError, KeyError, IndexError, TypeError):
        return None


def _read_port(items, memory, address, depth, constant):
    """Recognize direct or explicitly bounded reads, including generated masks."""
    assignments = [item for item in items if isinstance(item, sv.Assign)]
    readers = [item for item in items if isinstance(item, sv.Process) and item.event == "*"]
    _require(len(assignments) + len(readers) == 1, "expected one asynchronous read")
    if assignments:
        (assign,) = assignments
        value = assign.rhs
        if value.op == "?:":
            test, value, fallback = value.args
            _require(
                test.op == "<"
                and _name(test.args[0]) == address
                and constant(test.args[1]) == depth
                and constant(fallback) == 0,
                "invalid read bounds or invalid-address value",
            )
        else:
            _require(depth & (depth - 1) == 0, "non-binary depth needs a guarded read")
        _require(
            value.op == "[]" and [_name(v) for v in value.args] == [memory, address],
            "read and write must share the same array and address",
        )
        return _name(assign.lhs)

    (reader,) = readers
    _require(
        reader.kind in ("always", "always_comb") and len(reader.body) == 2,
        "expected an initialized read loop",
    )
    clear, loop = reader.body
    _require(
        clear.kind == "=" and constant(clear.rhs) == 0 and loop.kind == "for",
        "read loop must start with a zero default",
    )
    output = _name(clear.lhs)
    index = _name(loop.start.lhs)
    _require(
        constant(loop.start.rhs) == 0
        and loop.expr.op == "<"
        and _name(loop.expr.args[0]) == index
        and constant(loop.expr.args[1]) == depth
        and loop.step.rhs.op == "+"
        and _name(loop.step.rhs.args[0]) == index
        and constant(loop.step.rhs.args[1]) == 1
        and len(loop.body) == 1,
        "read loop must enumerate all words",
    )
    (match,) = loop.body
    _require(
        match.kind == "if"
        and not match.other
        and len(match.body) == 1
        and match.expr.op == "=="
        and {_name(v) for v in match.expr.args} == {index, address},
        "read loop must match the shared address",
    )
    (select,) = match.body
    _require(
        select.kind == "="
        and _name(select.lhs) == output
        and select.rhs.op == "[]"
        and [_name(v) for v in select.rhs.args] == [memory, index],
        "read loop must select the addressed word",
    )
    return output


def bind(paths, top, *, parameters, include_dirs, defines):
    modules = sv.parse_modules(paths, include_dirs=include_dirs, defines=defines)
    _require(top in modules, "top module not found")
    module = modules[top]
    decoder = hdl.Synthesis(modules, top, "ripple", "priority", 4096)
    scope = {}
    _require(
        parameters.keys() <= {p.name for p in module.parameters if p.kind == "parameter"},
        "unknown top parameter",
    )
    for param in module.parameters:
        override = None
        if param.name in parameters:
            value = parameters[param.name]
            if isinstance(value, str) and value.isascii() and value.isdecimal():
                value = int(value)
            _require(type(value) is int and 0 <= value <= 65536, "invalid dimension parameter")
            override = hdl.num(value)
        decoder.declare(param, scope, "", override)

    def constant(expr):
        return decoder.int(expr, scope)

    for item in module.items:
        if isinstance(item, sv.Decl):
            if item.kind in ("parameter", "localparam"):
                decoder.declare(item, scope, "")
            else:
                _require(
                    item.init is None and (item.unpacked or item.kind in ("integer", "int")),
                    "unexpected logic alongside the word array",
                )
        elif not isinstance(item, sv.Assign):
            _require(
                isinstance(item, sv.Process) and item.event in ("posedge", "*"),
                "unsupported memory structure or clock",
            )
    arrays = [d for d in module.items if isinstance(d, sv.Decl) and d.unpacked]
    _require(len(arrays) == 1 and arrays[0].kind in ("reg", "logic"), "expected one register array")
    memory = arrays[0]
    left, right = (constant(k) for k in memory.unpacked)
    width, first, delta = decoder.dimensions(
        sv.Decl(memory.name, memory.kind, packed=memory.packed), scope
    )
    depth = abs(left - right) + 1
    _require(
        min(left, right) == 0 and 2 <= depth <= 1024 and width <= 256 and depth * width <= 16384,
        "unsupported memory dimensions",
    )
    writers = [s for s in module.items if isinstance(s, sv.Process) and s.event == "posedge"]
    _require(len(writers) == 1 and len(writers[0].body) == 1, "expected one positive write edge")
    clock = _name(writers[0].clock)
    (branch,) = writers[0].body
    _require(
        branch.kind == "if" and len(branch.body) == 1 and not branch.other,
        "expected one enabled write without reset",
    )
    (write,) = branch.body
    _require(
        write.kind == "<=" and write.lhs.op == "[]" and _name(write.lhs.args[0]) == memory.name,
        "expected a nonblocking whole-word write",
    )
    address, data = _name(write.lhs.args[1]), _name(write.rhs)
    test = branch.expr
    if test.op in ("&&", "&"):
        test, valid = test.args
        _require(
            valid.op == "<"
            and _name(valid.args[0]) == address
            and constant(valid.args[1]) == depth,
            "write guard must check the address range",
        )
    enable = _name(test)
    output = _read_port(module.items, memory.name, address, depth, constant)
    buses = {}
    for port in module.ports:
        _require(
            not port.unpacked and not port.init and port.name not in buses,
            "ports must be distinct packed signals",
        )
        _require(
            port.direction == ("output" if port.name == output else "input"),
            "incorrect port direction",
        )
        n, start, stride = decoder.dimensions(port, scope)
        buses[port.name] = [
            port.name if n == 1 else f"{port.name}[{start + i * stride}]" for i in range(n)
        ]
        _require(port.name != address or not port.signed, "the address must be unsigned")
    roles = (enable, address, data, clock, output)
    _require(len(buses) == 5 and set(roles) == buses.keys(), "expected exactly five distinct ports")
    _require(
        [len(buses[name]) for name in roles] == [1, (depth - 1).bit_length(), width, 1, width],
        "port widths do not fit the word array",
    )
    states = [
        f"{memory.name}[{row}]" + (f"[{first + bit * delta}]" if width > 1 else "")
        for row in range(depth)
        for bit in range(width)
    ]
    return dict(
        depth=depth,
        width=width,
        inputs=[k for name in roles[:4] for k in buses[name]],
        outputs=buses[output],
        state=states,
    )
