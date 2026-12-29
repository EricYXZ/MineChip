"""Native or Slang language front end with a shared signed Boolean DAG.
read_design lowers hierarchical RTL. read retains the original stack API.
Literal 1 is true, -1 is false. Vectors always run from LSB to MSB.
"""

import re
from functools import reduce

from .logic import ONE


class Graph:
    def __init__(self):
        self.nodes = {1: ("TRUE", ())}
        self.cache, self.inputs, self.outputs, self.ports = {}, {}, {}, {}
        self.clock = None
        self.state_bits, self.next_bits = {}, {}
        self.net_names, self.dead_state, self.unused_inputs = {}, [], []

    def make(self, op, *xs):
        if op in ("OR", "AND"):
            if op == "AND":
                return -self.make("OR", *(-x for x in xs))
            vals = set(xs) - {-1}
            if 1 in vals or any(-x in vals for x in vals):
                return 1
            if len(vals) < 2:
                return next(iter(vals), -1)
            xs = tuple(sorted(vals))
        elif op == "XOR":
            a, b = xs
            if a == b or a == -b:
                return -1 if a == b else 1
            if abs(a) == 1 or abs(b) == 1:
                return -a * b
            xs = tuple(sorted(xs))
        key = op, xs
        if key not in self.cache:
            i = len(self.nodes) + 1
            self.nodes[i] = key
            self.cache[key] = i
        return self.cache[key]

    def add(self, a, b, sub=False):
        carry = 1 if sub else -1
        out = []
        for x, y in zip(a, b, strict=True):
            y = -y if sub else y
            p = self.make("XOR", x, y)
            out.append(self.make("XOR", p, carry))
            carry = self.make("OR", self.make("AND", x, y), self.make("AND", carry, p))
        return out


def trim(g):
    """Retain the temporal transitive fan-in of all externally visible bits.

    A live state bit makes the logic at its D input live too. Iterating this
    relation keeps multi-cycle dependencies even when Q is never a port.
    External data inputs are always retained for interface equivalence.
    """
    transition = {v: g.next_bits[k] for k, v in g.state_bits.items()}
    todo = list(map(abs, g.outputs.values()))
    live = {ONE}
    while todo:
        i = todo.pop()
        if i in live:
            continue
        live.add(i)
        op, args = g.nodes[i]
        if i in transition:
            todo.append(abs(transition[i]))
        elif op != "IN":
            todo.extend(map(abs, args))
    g.unused_inputs = [k for k, v in g.inputs.items() if v not in live]
    g.dead_state = [k for k, v in g.state_bits.items() if v not in live]
    if g.clock and len(g.dead_state) == len(g.state_bits):
        g.inputs[g.clock] = g.make("IN", g.clock)
        g.inputs = {
            name: g.inputs[name]
            for direction, keys in g.ports.values()
            if direction == "In"
            for name in keys
        }
        g.unused_inputs.append(g.clock)
        g.clock = None
    live.update(g.inputs.values())
    if len(live) == len(g.nodes):
        return g
    fresh = Graph()
    remap = {ONE: ONE}

    def pin(x):
        return remap[abs(x)] if x > 0 else -remap[abs(x)]

    for i, (op, args) in g.nodes.items():
        if i == ONE or i not in live:
            continue
        remap[i] = fresh.make(op, *(args if op == "IN" else map(pin, args)))
    g.nodes, g.cache = fresh.nodes, fresh.cache
    g.outputs = {k: pin(v) for k, v in g.outputs.items()}
    g.inputs = {k: pin(v) for k, v in g.inputs.items()}
    g.state_bits = {k: pin(v) for k, v in g.state_bits.items() if v in live}
    g.next_bits = {k: pin(g.next_bits[k]) for k in g.state_bits}
    g.net_names = {k: pin(v) for k, v in g.net_names.items() if abs(v) in live}
    return g


def read_design(
    path,
    top,
    *,
    adder="ripple",
    parameters=None,
    include_dirs=(),
    defines=(),
    max_unroll=4096,
    case_style="priority",
    frontend="native",
):
    """Elaborate a single-clock or combinational SystemVerilog design.

    MineChip HDL is the default. Use frontend="slang" for a comparison.
    The returned graph has separate external inputs, present state and D pins.
    A single source file or an ordered sequence of files is accepted.
    """
    if frontend == "native":
        from ..frontend.native import elaborate
    elif frontend == "slang":
        from ..frontend import elaborate
    else:
        raise ValueError(f"unsupported synthesis frontend {frontend!r}")

    return elaborate(
        path,
        top,
        adder=adder,
        parameters=parameters,
        include_dirs=include_dirs,
        defines=defines,
        max_unroll=max_unroll,
        case_style=case_style,
    )


def integer(e):
    import pyslang as sl
    v = e.constant.value if e.constant is not None else getattr(e, "value", None)
    if not isinstance(v, sl.SVInt) or v.hasUnknown:
        raise ValueError(f"expected a known integer, got {e.syntax}")
    return int(v)


def indices(e):
    from pyslang import ast as A
    if isinstance(e, A.ElementSelectExpression):
        lo = hi = integer(e.selector)
    elif isinstance(e, A.RangeSelectExpression) and e.selectionKind.name == "Simple":
        lo, hi = integer(e.right), integer(e.left)
    else:
        raise ValueError(f"unsupported select {e.syntax}")
    if lo < 0 or hi < lo or hi >= e.value.type.bitWidth:
        raise ValueError(f"bad select {e.syntax}")
    return slice(lo, hi + 1)


def read(path, top):
    import pyslang as sl
    from pyslang import ast as A
    if not re.fullmatch(r"[A-Za-z_]\w*", top):
        raise ValueError("use a simple top name")
    opts = A.CompilationOptions()
    opts.topModules = {top}
    bag = sl.Bag()
    bag.compilationOptions = opts
    c = A.Compilation(bag)
    c.addSyntaxTree(sl.syntax.SyntaxTree.fromFile(str(path)))
    roots = c.getRoot().topInstances
    diags = c.getAllDiagnostics()
    if c.hasIssuedErrors or any(d.isError() for d in diags) or len(roots) != 1:
        raise ValueError(
            sl.DiagnosticEngine.reportAll(c.sourceManager, diags) or "top not found"
        )
    body = roots[0].body
    g = Graph()
    drivers, bits, busy, memo = {}, {}, set(), {}

    def keys(sym):
        t = sym.type
        if (
            not t.isIntegral
            or t.isSigned
            or t.fixedRange.right != 0
            or t.fixedRange.left != t.bitWidth - 1
        ):
            raise ValueError(f"{sym.name}: only unsigned [N:0] signals supported")
        return [(sym.name, j) for j in range(t.bitWidth)]

    def lhs(e):
        if isinstance(e, A.NamedValueExpression):
            return keys(e.symbol)
        if isinstance(e, A.ConcatenationExpression):
            return [k for v in reversed(e.operands) for k in lhs(v)]
        if isinstance(e, (A.RangeSelectExpression, A.ElementSelectExpression)):
            return lhs(e.value)[indices(e)]
        raise ValueError(f"unsupported lhs {e.syntax}")

    for p in body.portList:
        if p.direction.name not in ("In", "Out") or not re.fullmatch(
            r"[A-Za-z_]\w*", p.name
        ):
            raise ValueError(f"unsupported port {p.name}")
        names = [
            f"{p.name}[{j}]" if p.type.bitWidth > 1 else p.name for _, j in keys(p)
        ]
        g.ports[p.name] = (p.direction.name, names)
        if p.direction.name == "In":
            for key, name in zip(keys(p.internalSymbol), names, strict=True):
                bits[key] = g.inputs[name] = g.make("IN", name)

    g.clock = None
    for sym in body:
        if isinstance(sym, A.ProceduralBlockSymbol):
            body_stmt = sym.body
            event = getattr(body_stmt, "timing", None)
            assign = getattr(getattr(body_stmt, "stmt", None), "expr", None)
            if (
                g.clock
                or not isinstance(event, A.SignalEventControl)
                or event.edge.name != "PosEdge"
                or event.iffCondition
                or not isinstance(event.expr, A.NamedValueExpression)
                or not isinstance(assign, A.AssignmentExpression)
                or not assign.isNonBlocking
                or assign.timingControl
                or not isinstance(assign.left, A.NamedValueExpression)
            ):
                raise ValueError(
                    "expected one always_ff @(posedge clk) q <= expression"
                )
            g.clock = event.expr.symbol.name
            g.state = assign.left.symbol.name
            if (
                g.clock not in g.inputs
                or [n for n, (d, _) in g.ports.items() if d == "Out"] != [g.state]
                or not 1 <= assign.left.type.bitWidth <= 3
            ):
                raise ValueError("expected one registered output bus, 1 to 3 bits")
            del g.inputs[g.clock]
            del bits[g.clock, 0]
            state = {}
            for key, name in zip(lhs(assign.left), g.ports[g.state][1], strict=True):
                state[name] = bits[key] = g.make("IN", name)
            g.inputs = {**state, **g.inputs}
            next_state = assign.right
            continue
        if isinstance(sym, A.ContinuousAssignSymbol):
            if sym.delay is not None:
                raise ValueError("RTL delay unsupported")
            dest, e = lhs(sym.assignment.left), sym.assignment.right
        elif isinstance(sym, A.NetSymbol) and sym.initializer is not None:
            dest, e = keys(sym), sym.initializer
        elif sym.kind.name in ("Port", "Net", "Parameter", "Variable", "TypeAlias"):
            if getattr(sym, "initializer", None) is not None:
                raise ValueError(
                    f"variable initializer {sym.name} is not combinational"
                )
            continue
        else:
            raise ValueError(
                f"{sym.kind.name}: native mode accepts flat continuous assignments only"
            )
        if len(dest) != e.type.bitWidth:
            raise ValueError("assignment width mismatch")
        for j, k in enumerate(dest):
            if k in drivers or k in bits:
                raise ValueError(f"multiple drivers {k}")
            drivers[k] = (e, j)

    def resolve(k):
        if k in bits:
            return bits[k]
        if k not in drivers or k in busy:
            raise ValueError(f"undriven or cyclic net {k}")
        busy.add(k)
        e, j = drivers[k]
        if id(e) not in memo:
            memo[id(e)] = lower(e)
        bits[k] = memo[id(e)][j]
        busy.remove(k)
        return bits[k]

    gate = g.make

    def lower(e):
        n = e.type.bitWidth
        if e.constant is not None or isinstance(e, A.IntegerLiteral):
            v = integer(e)
            return [1 if v >> i & 1 else -1 for i in range(n)]
        if isinstance(e, A.ConversionExpression):
            a = lower(e.operand)
            if e.operand.type.isSigned and n > len(a):
                raise ValueError("signed extension unsupported")
            return (a + [-1] * n)[:n]
        if isinstance(e, A.NamedValueExpression):
            return [resolve(k) for k in keys(e.symbol)]
        if isinstance(e, A.ConcatenationExpression):
            return [x for v in reversed(e.operands) for x in lower(v)]
        if isinstance(e, (A.RangeSelectExpression, A.ElementSelectExpression)):
            if isinstance(e.value, A.NamedValueExpression):
                return [resolve(k) for k in lhs(e)]
            return lower(e.value)[indices(e)]
        if isinstance(e, A.ConditionalExpression) and len(e.conditions) == 1:
            s = gate("OR", *lower(e.conditions[0].expr))
            return [
                gate("OR", gate("AND", s, x), gate("AND", -s, y))
                for x, y in zip(lower(e.left), lower(e.right), strict=True)
            ]
        if isinstance(e, A.UnaryExpression):
            a = lower(e.operand)
            op = e.op.name
            if op == "BitwiseNot":
                return [-x for x in a]
            if op == "LogicalNot":
                return [-gate("OR", *a)]
            if op in (
                "BitwiseAnd",
                "BitwiseOr",
                "BitwiseXor",
                "BitwiseNand",
                "BitwiseNor",
                "BitwiseXnor",
            ):
                name = op[7:].upper()
                inv = name.startswith("N") or name == "XNOR"
                return [
                    reduce(
                        lambda x, y: gate(
                            {"NAND": "AND", "NOR": "OR", "XNOR": "XOR"}.get(name, name),
                            x,
                            y,
                        ),
                        a,
                    )
                    * (-1 if inv else 1)
                ]
        if isinstance(e, A.BinaryExpression):
            a, b = lower(e.left), lower(e.right)
            op = e.op.name
            if op in ("Add", "Subtract"):
                return g.add(a, b, op == "Subtract")
            if op in ("LogicalAnd", "LogicalOr"):
                return [gate(op[7:].upper(), gate("OR", *a), gate("OR", *b))]
            if op in ("Equality", "Inequality"):
                neq = gate(
                    "OR", *(gate("XOR", x, y) for x, y in zip(a, b, strict=True))
                )
                return [neq if op == "Inequality" else -neq]
            if op in ("BinaryAnd", "BinaryOr", "BinaryXor", "BinaryXnor"):
                kind = op[6:].upper()
                return [
                    -gate("XOR", x, y) if kind == "XNOR" else gate(kind, x, y)
                    for x, y in zip(a, b, strict=True)
                ]
        raise ValueError(f"unsupported RTL expression {e.syntax}")

    if g.clock:
        g.outputs = dict(zip(g.ports[g.state][1], lower(next_state), strict=True))
        return g
    for p in body.portList:
        if p.direction.name == "Out":
            for key, name in zip(
                keys(p.internalSymbol), g.ports[p.name][1], strict=True
            ):
                g.outputs[name] = resolve(key)
    if not g.outputs:
        raise ValueError("no outputs")
    return g
