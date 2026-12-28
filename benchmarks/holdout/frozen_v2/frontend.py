"""Elaborated SystemVerilog to a technology-neutral, two-state Boolean DAG.

Slang performs language elaboration only. Every wire and register bit first
becomes a symbolic reference. Procedural execution records blocking updates
and pending NBA writes separately. A final, iterative linker resolves module
ports, wire aliases and drivers, with FF outputs as the only state cut.
"""

import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from os import PathLike

import pyslang as sl
from pyslang import ast as A

from .logic import ONE, ZERO, Logic, as_int, const, resize
from .rtl import Graph


@dataclass
class Frame:
    live: dict = field(default_factory=dict)
    pending: dict = field(default_factory=dict)
    local: set = field(default_factory=set)
    clocked: bool = False
    return_var: object = None
    returned: int = ZERO

    def fork(self):
        return Frame(
            self.live.copy(),
            self.pending.copy(),
            self.local.copy(),
            self.clocked,
            self.return_var,
            self.returned,
        )


def _sources(path):
    if isinstance(path, (str, PathLike)):
        return [str(path)]
    return [str(p) for p in path]


def _options(values):
    if not values:
        return []
    if isinstance(values, dict):
        return [str(k) if v is None else f"{k}={v}" for k, v in values.items()]
    if isinstance(values, str):
        return [values]
    return list(values)


def elaborate(
    path, top, *, adder, parameters, include_dirs, defines, max_unroll, case_style
):
    if not re.fullmatch(r"[A-Za-z_]\w*", top):
        raise ValueError("expected a simple top module name")
    if max_unroll < 1:
        raise ValueError("max_unroll must be positive")
    if case_style not in ("priority", "parallel"):
        raise ValueError("case_style must be 'priority' or 'parallel'")
    opts = A.CompilationOptions()
    opts.topModules = {top}
    opts.paramOverrides = _options(parameters)
    manager = sl.SourceManager()
    for folder in _sources(include_dirs):
        manager.addUserDirectories(folder)
    pp = sl.parsing.PreprocessorOptions()
    pp.predefines = _options(defines)
    options = sl.Bag([opts, pp])
    c = A.Compilation(options)
    c.addSyntaxTree(sl.syntax.SyntaxTree.fromFiles(_sources(path), manager, options))
    roots = c.getRoot().topInstances
    diagnostics = c.getAllDiagnostics()
    # Slang only sets hasIssuedErrors for diagnostics that have already
    # been emitted. Parse errors in a collected syntax tree also count.
    if c.hasIssuedErrors or any(d.isError() for d in diagnostics) or len(roots) != 1:
        raise ValueError(
            sl.DiagnosticEngine.reportAll(c.sourceManager, diagnostics)
            or "top module not found"
        )
    design = Design(roots[0], manager, adder, max_unroll)
    design.case_style = case_style
    design.walk(roots[0].body)
    return design.link()


class Design:
    def __init__(self, root, manager, adder, max_unroll):
        self.top = root.name
        self.manager = manager
        self.raw = Graph()
        self.logic = Logic(self.raw, adder)
        self.max_unroll = max_unroll
        self.drivers = {}
        self.next = {}
        self.input_keys = {}
        self.output_keys = {}
        self.events = []
        self.guard = ONE
        self.obligations = []
        self.keys_cache = {}
        self.ref_cache = {}
        self.ports = {}
        self.call_stack = set()
        self.returns = []
        self.lvalue_stack = []
        self.instances = [self.top]
        for p in root.body.portList:
            if (
                p.direction.name not in ("In", "Out")
                or not p.type.isIntegral
                or not re.fullmatch(r"[A-Za-z_]\w*", p.name)
            ):
                self.fail(
                    p, "top ports must be packed inputs or outputs with simple names"
                )
            keys = self.keys(p.internalSymbol)
            names = [self.name(k) for k in keys]
            self.ports[p.name] = (p.direction.name, names)
            (self.input_keys if p.direction.name == "In" else self.output_keys).update(
                zip(keys, names)
            )

    def fail(self, obj, msg):
        loc = getattr(obj, "location", None)
        if loc is None and getattr(obj, "sourceRange", None) is not None:
            loc = obj.sourceRange.start
        prefix = ""
        if loc is not None:
            prefix = (
                f"{self.manager.getFileName(loc)}:{self.manager.getLineNumber(loc)}: "
            )
        snippet = " ".join(str(getattr(obj, "syntax", "") or "").split())
        raise ValueError(f"{prefix}{msg}" + (f" ({snippet[:100]})" if snippet else ""))

    @contextmanager
    def when(self, test):
        parent = self.guard
        self.guard = self.raw.make("AND", parent, test)
        try:
            yield
        finally:
            self.guard = parent

    def require_false(self, test, expr, reason):
        """Pending guard. Nothing is accepted until the linked proof succeeds."""
        bad = self.raw.make("AND", self.guard, test)
        if bad == ONE:
            self.fail(expr, reason)
        if bad != ZERO:
            self.obligations.append((bad, expr, reason))

    def keys(self, sym):
        if sym not in self.keys_cache:
            t = sym.type
            if t.isIntegral:
                width = t.bitWidth
            elif (
                isinstance(t.canonicalType, A.FixedSizeUnpackedArrayType)
                and t.arrayElementType.isIntegral
                and t.fixedRange.lower == 0
            ):
                width = t.fixedRange.width * t.arrayElementType.bitWidth
            else:
                self.fail(sym, "expected an integral signal or fixed unpacked bank")
            self.keys_cache[sym] = tuple((sym, i) for i in range(width))
        return self.keys_cache[sym]

    def name(self, k):
        sym, i = k
        n = sym.hierarchicalPath.removeprefix(self.top + ".")
        t = sym.type
        if t.isUnpackedArray:
            t = t.arrayElementType
            j, i = divmod(i, t.bitWidth)
            n += f"[{j}]"
        if t.bitWidth == 1:
            return n
        if t.fixedRange.width == t.bitWidth:
            i = t.fixedRange.right + (i if t.fixedRange.isDescending else -i)
        return f"{n}[{i}]"

    def ref(self, k):
        if k not in self.ref_cache:
            self.ref_cache[k] = self.raw.make("REF", k)
        return self.ref_cache[k]

    def value(self, k, f):
        if k in f.live:
            return f.live[k]
        return self.ref(k)

    def drive(self, keys, values, obj, clocked=False):
        if len(keys) != len(values):
            self.fail(
                obj, f"assignment has {len(values)} bits for a {len(keys)}-bit target"
            )
        for k, v in zip(keys, values):
            if k in self.input_keys or k in self.drivers or k in self.next:
                self.fail(obj, f"multiple drivers on {self.name(k)}")
            (self.next if clocked else self.drivers)[k] = v

    def walk(self, scope):
        for sym in scope:
            if isinstance(sym, A.InstanceSymbol):
                self.instance(sym)
            elif isinstance(sym, A.PrimitiveInstanceSymbol):
                self.primitive(sym)
            elif isinstance(
                sym,
                (
                    A.GenerateBlockSymbol,
                    A.GenerateBlockArraySymbol,
                    A.InstanceArraySymbol,
                ),
            ):
                if not sym.isUninstantiated:
                    self.walk(sym)
            elif isinstance(sym, A.ContinuousAssignSymbol):
                if sym.delay is not None:
                    self.fail(sym, "RTL delays are not synthesizable")
                self.drive(
                    self.lhs(sym.assignment.left, Frame()),
                    self.expr(sym.assignment.right, Frame()),
                    sym,
                )
            elif isinstance(sym, A.ProceduralBlockSymbol):
                self.procedure(sym)
            elif isinstance(sym, A.NetSymbol):
                if sym.initializer is not None:
                    self.drive(self.keys(sym), self.expr(sym.initializer, Frame()), sym)
            elif isinstance(sym, A.VariableSymbol):
                if sym.initializer is not None:
                    self.fail(
                        sym,
                        "variable declaration initialization needs an explicit reset",
                    )
            elif sym.kind.name in (
                "Parameter",
                "Port",
                "Genvar",
                "TypeAlias",
                "TypeParameter",
                "StatementBlock",
                "Subroutine",
                "ExplicitImport",
                "WildcardImport",
                "TransparentMember",
                "EmptyMember",
            ):
                continue
            else:
                self.fail(sym, "unsupported elaborated member " + sym.kind.name)

    def primitive(self, sym):
        op = sym.primitiveType.name
        if (
            op not in ("and", "or", "nand", "nor", "xor", "xnor", "not", "buf")
            or sym.delay
        ):
            self.fail(sym, "unsupported timed, tristate or switch primitive")
        pins = sym.portConnections
        nout = len(pins) - 1 if op in ("buf", "not") else 1
        f = Frame()
        bits = [self.expr(pin, f) for pin in pins[nout:]]
        if any(len(b) != 1 for b in bits):
            self.fail(sym, "primitive arguments must be scalar")
        names = {"nand": "AND", "nor": "OR", "xnor": "XOR"}
        v = (
            bits[0][0]
            if op in ("buf", "not")
            else self.logic.fold(names.get(op, op.upper()), [b[0] for b in bits])
        )
        v = -v if op in ("not", "nor", "nand", "xnor") else v
        for pin in pins[:nout]:
            if not isinstance(pin, A.AssignmentExpression):
                self.fail(pin, "expected a primitive output connection")
            self.drive(self.lhs(pin.left, f), (v,), pin)

    def instance(self, instance):
        if not instance.isModule:
            self.fail(instance, "only module instances are supported")
        self.instances.append(instance.hierarchicalPath)
        f = Frame()
        for conn in instance.portConnections:
            p, e = conn.port, conn.expression
            if not isinstance(p, A.PortSymbol) or p.direction.name not in ("In", "Out"):
                self.fail(instance, "unsupported interface or bidirectional port")
            keys = self.keys(p.internalSymbol)
            if e is None or isinstance(e, A.EmptyArgumentExpression):
                continue
            if p.direction.name == "In":
                self.drive(keys, self.expr(e, f), p)
            else:
                if not isinstance(e, A.AssignmentExpression):
                    self.fail(p, "unsupported output port connection")
                dest = self.lhs(e.left, f)
                bits = tuple(map(self.ref, keys))
                self.drive(dest, resize(bits, len(dest), p.type.isSigned), p)
        self.walk(instance.body)

    def procedure(self, sym):
        stmt = sym.body
        kind = sym.procedureKind.name
        f = Frame()
        sensitivity = None
        if kind == "Initial":
            # An initial branch may disappear after parameter elaboration.
            # Active initialization would require matching physical power-on state.
            self.statement(stmt, f)
            if f.live or f.pending:
                self.fail(sym, "active initial state requires an explicit reset")
            return
        if kind == "AlwaysComb":
            pass
        elif kind in ("Always", "AlwaysFF") and isinstance(stmt, A.TimedStatement):
            ev = stmt.timing
            if isinstance(ev, A.ImplicitEventControl) and kind == "Always":
                pass
            elif (
                isinstance(ev, A.SignalEventControl)
                and ev.edge.name == "PosEdge"
                and not ev.iffCondition
            ):
                edge = self.expr(ev.expr, f)
                if len(edge) != 1:
                    self.fail(ev, "clock must be a single bit")
                self.events.append(edge[0])
                f.clocked = True
            elif kind == "Always" and isinstance(
                ev, (A.EventListControl, A.SignalEventControl)
            ):
                sensitivity = set()
                for event in ev.events if isinstance(ev, A.EventListControl) else [ev]:
                    if not (
                        isinstance(event, A.SignalEventControl)
                        and event.edge.name == "None_"
                        and not event.iffCondition
                        and isinstance(event.expr, A.NamedValueExpression)
                    ):
                        self.fail(
                            event,
                            "sensitivity list must contain only complete, unqualified signals",
                        )
                    sensitivity.add(event.expr.symbol)
            else:
                self.fail(stmt, "expected @* or a single positive clock edge")
            stmt = stmt.stmt
        else:
            self.fail(
                sym, "expected always_comb, always @* or always_ff @(posedge clk)"
            )
        self.statement(stmt, f)
        if sensitivity is not None:
            # Only the active RHS fan-in matters. A locally overwritten
            # temporary no longer contributes a separate sensitivity.
            todo = [abs(v) for k, v in f.live.items() if k[0] not in f.local]
            seen = set()
            while todo:
                i = todo.pop()
                if i in seen:
                    continue
                seen.add(i)
                op, args = self.raw.nodes[i]
                if op == "REF":
                    if args[0][0] not in sensitivity:
                        self.fail(sym, f"missing sensitivity to {self.name(args[0])}")
                else:
                    todo.extend(map(abs, args))
        for k, v in f.live.items():
            if k[0] not in f.local:
                if f.clocked:
                    self.fail(
                        sym, "registered outputs must use nonblocking assignments"
                    )
                self.drive((k,), (v,), sym)
        for k, v in f.pending.items():
            self.drive((k,), (v,), sym, True)

    def merge(self, f, test, a, b):
        # Missing writes take their previous value. An unresolved feedback
        # edge in combinational logic will be rejected by link().
        f.local = a.local | b.local
        f.returned = self.logic.mux(test, a.returned, b.returned)
        for target, x, y in (
            (f.live, a.live, b.live),
            (f.pending, a.pending, b.pending),
        ):
            for k in dict.fromkeys((*x, *y)):
                true = x[k] if k in x else self.ref(k)
                false = y[k] if k in y else self.ref(k)
                target[k] = self.logic.mux(test, true, false)

    def statement(self, s, f):
        if s is None or isinstance(s, A.EmptyStatement):
            return
        if isinstance(s, A.BlockStatement):
            if s.blockKind.name != "Sequential":
                self.fail(s, "parallel blocks are not supported")
            return self.statement(s.body, f)
        if isinstance(s, A.StatementList):
            for item in s.list:
                if f.returned == ONE:
                    break
                if f.returned == ZERO:
                    self.statement(item, f)
                else:
                    finished, active = f.fork(), f.fork()
                    finished.returned, active.returned = ONE, ZERO
                    with self.when(-f.returned):
                        self.statement(item, active)
                    self.merge(f, f.returned, finished, active)
            return
        if isinstance(s, A.ReturnStatement) and f.return_var is not None:
            result = (
                self.expr(s.expr, f)
                if s.expr is not None
                else tuple(self.value(k, f) for k in self.keys(f.return_var))
            )
            self.returns[-1].append((self.guard, result))
            f.returned = ONE
            return
        if isinstance(s, A.ExpressionStatement):
            self.assign(s.expr, f)
            return
        if isinstance(s, A.VariableDeclStatement):
            f.local.add(s.symbol)
            if s.symbol.initializer is not None:
                vals = self.expr(s.symbol.initializer, f)
                f.live.update(zip(self.keys(s.symbol), vals, strict=True))
            return
        if (
            isinstance(s, A.ConditionalStatement)
            and len(s.conditions) == 1
            and not s.conditions[0].pattern
        ):
            test = self.raw.make("OR", *self.expr(s.conditions[0].expr, f))
            if abs(test) == ONE:
                return self.statement(s.ifTrue if test == ONE else s.ifFalse, f)
            yes, no = f.fork(), f.fork()
            with self.when(test):
                self.statement(s.ifTrue, yes)
            with self.when(-test):
                self.statement(s.ifFalse, no)
            self.merge(f, test, yes, no)
            return
        if isinstance(s, A.CaseStatement):
            return self.case(s, f)
        if isinstance(s, A.ForLoopStatement):
            return self.loop(s, f)
        self.fail(s, "unsupported statement " + s.kind.name)

    def case(self, s, f):
        if s.condition.name == "Inside":
            self.fail(s, "case inside is unsupported")
        wildcard = s.condition.name in ("WildcardJustZ", "WildcardXOrZ")
        arg = self.expr(s.expr, f)
        branches = []
        matched = set()
        fallthrough = ONE
        disjoint = True
        for item in s.items:
            tests = []
            for label in item.expressions:
                # Only the pattern side has don't-care positions in this
                # two-valued implementation. Priority still follows RTL order.
                if wildcard:
                    sv = (
                        label.constant.value
                        if label.constant is not None
                        else getattr(label, "value", None)
                    )
                    if isinstance(sv, sl.SVInt) and sv.hasUnknown:
                        disjoint = False
                        required = []
                        for i, lit in enumerate(arg):
                            digit = str(sv[i]).lower()
                            if digit in ("0", "1"):
                                required.append(lit if digit == "1" else -lit)
                            elif digit == "x" and s.condition.name == "WildcardJustZ":
                                required.append(ZERO)
                            elif digit not in ("x", "z"):
                                self.fail(label, "unsupported wildcard pattern")
                        tests.append(self.raw.make("AND", *required))
                        continue
                word = self.expr(label, f)
                tests.append(self.logic.equal(arg, word))
                if word in matched or any(abs(x) != ONE for x in word):
                    disjoint = False
                if all(abs(x) == ONE for x in word) and all(
                    abs(x) != ONE or x == v for x, v in zip(arg, word)
                ):
                    matched.add(word)
            test = self.raw.make("OR", *tests)
            if test == ZERO:
                continue
            branch = f.fork()
            with self.when(self.raw.make("AND", fallthrough, test)):
                self.statement(item.stmt, branch)
            branches.append((test, branch))
            fallthrough = self.raw.make("AND", fallthrough, -test)
        # Drop the implicit hold path for fully enumerated normal cases.
        full = bool(branches) and (
            fallthrough == ZERO or len(matched) == 1 << sum(abs(x) != ONE for x in arg)
        )
        if self.case_style == "parallel" and branches and disjoint:
            if not full:
                default = f.fork()
                with self.when(fallthrough):
                    self.statement(s.defaultCase, default)
                branches.append(
                    (-self.raw.make("OR", *(t for t, _ in branches)), default)
                )
            self.parallel_merge(f, branches)
            return
        if full:
            _, res = branches.pop()
        else:
            res = f.fork()
            with self.when(fallthrough):
                self.statement(s.defaultCase, res)
        for test, branch in reversed(branches):
            merged = f.fork()
            self.merge(merged, test, branch, res)
            res = merged
        f.live, f.pending, f.local, f.returned = (
            res.live,
            res.pending,
            res.local,
            res.returned,
        )

    def parallel_merge(self, f, branches):
        """One-hot decode for disjoint case items. Share equal responses.

        The conditions cover every input exactly once, so a group can also
        be computed by complementing the smaller set of opposite selections.
        """

        def merge(pins):
            groups = {}
            for (test, _), v in zip(branches, pins, strict=True):
                groups.setdefault(v, []).append(test)
            if len(groups) == 1:
                return next(iter(groups))
            if len(groups) == 2:
                (a, ta), (b, _) = sorted(groups.items(), key=lambda item: len(item[1]))
                return self.logic.mux(self.raw.make("OR", *ta), a, b)
            terms = []
            for v, tests in groups.items():
                if v != ZERO:
                    terms.append(self.raw.make("AND", v, self.raw.make("OR", *tests)))
            return self.raw.make("OR", *terms)

        f.local = set().union(*(b.local for _, b in branches))
        f.returned = merge(b.returned for _, b in branches)
        for attr in ("live", "pending"):
            frames = [getattr(b, attr) for _, b in branches]
            dest = getattr(f, attr)
            for k in dict.fromkeys(x for frame in frames for x in frame):
                dest[k] = merge(
                    frame[k] if k in frame else self.ref(k) for frame in frames
                )

    def loop(self, s, f):
        for v in s.loopVars:
            f.local.add(v)
            if v.initializer is not None:
                f.live.update(
                    zip(self.keys(v), self.expr(v.initializer, f), strict=True)
                )
        for e in s.initializers:
            if (
                isinstance(e, A.AssignmentExpression)
                and isinstance(e.left, A.NamedValueExpression)
                and e.left.symbol.type.isPredefinedInteger
                and e.left.symbol.type.isSigned
            ):
                # Classic Verilog declares an integer outside the procedural
                # loop. Its static induction variable is not a flip-flop.
                f.local.add(e.left.symbol)
            self.assign(e, f)
        if s.stopExpr is None:
            self.fail(s, "a static loop bound is required")
        for i in range(self.max_unroll + 1):
            test = as_int(self.expr(s.stopExpr, f))
            if test is None:
                self.fail(s, "loop bounds must be compile-time constants")
            if not test:
                return
            if i == self.max_unroll:
                self.fail(s, f"loop exceeded max_unroll={self.max_unroll}")
            self.statement(s.body, f)
            if f.returned != ZERO:
                self.fail(s, "early return inside an unrolled loop is unsupported")
            for step in s.steps:
                self.assign(step, f)

    def assign(self, e, f):
        if isinstance(e, A.UnaryExpression) and e.op.name in (
            "Preincrement",
            "Postincrement",
            "Predecrement",
            "Postdecrement",
        ):
            dest = self.lhs(e.operand, f)
            a = tuple(self.value(k, f) for k in dest)
            v = self.logic.add(a, const(1, len(a)), sub="decrement" in e.op.name)
            f.live.update(zip(dest, v, strict=True))
            return
        if not isinstance(e, A.AssignmentExpression) or e.timingControl:
            self.fail(e, "expected an assignment without timing control")
        if e.isNonBlocking and not f.clocked:
            self.fail(e, "nonblocking writes require a positive clock edge")
        if e.isCompound:
            self.lvalue_stack.append(self.expr(e.left, f))
        word = self.expr(e.right, f)
        if e.isCompound:
            self.lvalue_stack.pop()
        if isinstance(e.left, A.ElementSelectExpression):
            index = self.select(e.left, f, write=True)
            if not isinstance(index, slice):
                # One gate per row, shared by all its bit lanes.
                keys = self.lhs(e.left.value, f)
                target = f.pending if e.isNonBlocking else f.live
                n = len(word)
                for i in range(min(len(keys) // n, 1 << len(index))):
                    we = self.logic.equal(index, const(i, len(index)))
                    for k, v in zip(keys[i * n : (i + 1) * n], word, strict=True):
                        prev = target[k] if k in target else self.ref(k)
                        target[k] = self.logic.mux(we, v, prev)
                return
        dest = self.lhs(e.left, f)
        target = f.pending if e.isNonBlocking else f.live
        for k, v in zip(dest, word, strict=True):
            target[k] = v

    def select(self, e, f, write=False):
        t = e.value.type
        r = t.fixedRange
        element = t.arrayElementType.bitWidth if t.isArray else 1

        def offset(i):
            if i < r.lower or i > r.upper:
                self.fail(e, "select is out of range")
            if t.isUnpackedArray:
                return i * element
            return abs(i - r.right) * element

        if isinstance(e, A.ElementSelectExpression):
            sub = self.expr(e.selector, f)
            i = as_int(sub, e.selector.type.isSigned)
            if i is not None:
                pos = offset(i)
                return slice(pos, pos + element)
            if r.lower != 0 or (not r.isDescending and not t.isUnpackedArray):
                self.fail(
                    e,
                    "dynamic select needs zero-based ascending addresses or [N:0] bits",
                )
            if e.selector.type.isSigned:
                self.require_false(sub[-1], e, "signed dynamic index may be negative")
            while sub and sub[-1] == ZERO:
                sub = sub[:-1]
            if not write and (1 << len(sub)) > r.width:
                valid = self.logic.less(sub, const(r.width, len(sub)))
                self.require_false(
                    -valid, e, "dynamic index may leave the declared bounds"
                )
            return sub
        lhs = self.expr(e.left, f)
        left = as_int(lhs, e.left.type.isSigned)
        right = as_int(self.expr(e.right, f), e.right.type.isSigned)
        if left is None and right is not None and right > 0:
            if (
                r.lower
                or not r.isDescending
                or element != 1
                or e.selectionKind.name == "Simple"
            ):
                self.fail(
                    e,
                    "dynamic part-select requires a [N:0] packed vector and constant width",
                )
            if right > r.width:
                self.fail(e, "part-select is wider than its source")
            bits = resize(
                lhs, max(len(lhs), r.width.bit_length() + 1), e.left.type.isSigned
            )
            if e.selectionKind.name == "IndexedDown":
                bits = self.logic.add(bits, const(right - 1, len(bits)), sub=True)
            valid = self.logic.less(bits, const(r.width - right + 1, len(bits)))
            self.require_false(-valid, e, "part-select may leave the declared bounds")
            return bits[: (r.width - 1).bit_length()]
        if left is None or right is None:
            self.fail(e, "part-select width must be static")
        if e.selectionKind.name == "IndexedUp":
            left, right = left + right - 1, left
        elif e.selectionKind.name == "IndexedDown":
            right = left - right + 1
        lo, hi = sorted((offset(left), offset(right)))
        return slice(lo, hi + element)

    def lhs(self, e, f):
        if isinstance(e, A.NamedValueExpression):
            return self.keys(e.symbol)
        if isinstance(e, A.ConcatenationExpression):
            return tuple(k for arg in reversed(e.operands) for k in self.lhs(arg, f))
        if isinstance(e, (A.ElementSelectExpression, A.RangeSelectExpression)):
            sub = self.select(e, f)
            if not isinstance(sub, slice):
                self.fail(e, "dynamic write requires a muxed register bank")
            return self.lhs(e.value, f)[sub]
        if isinstance(e, A.MemberAccessExpression) and isinstance(
            e.member, A.FieldSymbol
        ):
            i = e.member.bitOffset
            return self.lhs(e.value, f)[i : i + e.type.bitWidth]
        self.fail(e, "unsupported assignment target")

    def expr(self, e, f):
        if e is None:
            raise ValueError("missing expression")
        n = e.type.bitWidth
        if isinstance(e, A.LValueReferenceExpression) and self.lvalue_stack:
            return self.lvalue_stack[-1]
        if e.constant is not None and isinstance(e.constant.value, sl.SVInt):
            v = e.constant.value
            if v.hasUnknown:
                self.require_false(ONE, e, "reachable X/Z bits are unsupported")
                return const(0, n)
            return const(int(v), n)
        if isinstance(e, (A.IntegerLiteral, A.UnbasedUnsizedIntegerLiteral)):
            if e.value.hasUnknown:
                self.require_false(ONE, e, "reachable X/Z bits are unsupported")
                return const(0, n)
            return const(int(e.value), n)
        if isinstance(e, A.ConversionExpression):
            if not e.type.isIntegral or not e.operand.type.isIntegral:
                self.fail(e, "non-integral conversion")
            return resize(self.expr(e.operand, f), n, e.operand.type.isSigned)
        if isinstance(e, A.NamedValueExpression):
            if isinstance(e.symbol, (A.ParameterSymbol, A.EnumValueSymbol)):
                v = e.symbol.value.value
                if not isinstance(v, sl.SVInt) or v.hasUnknown:
                    self.fail(e, "expected a two-state integral parameter")
                return const(int(v), n)
            return tuple(self.value(k, f) for k in self.keys(e.symbol))
        if isinstance(e, A.ConcatenationExpression):
            return tuple(x for arg in reversed(e.operands) for x in self.expr(arg, f))
        if isinstance(e, A.ReplicationExpression):
            count = as_int(self.expr(e.count, f), e.count.type.isSigned)
            if count is None or count < 0:
                self.fail(e, "replication count must be a constant")
            return self.expr(e.concat, f) * count
        if isinstance(e, (A.ElementSelectExpression, A.RangeSelectExpression)):
            sub = self.select(e, f)
            if isinstance(sub, slice):
                if isinstance(e.value, A.NamedValueExpression) and not isinstance(
                    e.value.symbol, (A.ParameterSymbol, A.EnumValueSymbol)
                ):
                    return tuple(
                        self.value(k, f) for k in self.keys(e.value.symbol)[sub]
                    )
                return self.expr(e.value, f)[sub]
            a = self.expr(e.value, f)
            if isinstance(e, A.RangeSelectExpression):
                return self.logic.shift(a, sub)[:n]
            sub = sub[: (len(a) // n - 1).bit_length()]
            words = [resize(a[i * n : (i + 1) * n], n) for i in range(1 << len(sub))]
            return self.logic.select(words, sub)
        if isinstance(e, A.MemberAccessExpression) and isinstance(
            e.member, A.FieldSymbol
        ):
            i = e.member.bitOffset
            return self.expr(e.value, f)[i : i + n]
        if (
            isinstance(e, A.ConditionalExpression)
            and len(e.conditions) == 1
            and not e.conditions[0].pattern
        ):
            test = self.raw.make("OR", *self.expr(e.conditions[0].expr, f))
            if abs(test) == ONE:
                return self.expr(e.left if test == ONE else e.right, f)
            with self.when(test):
                yes = self.expr(e.left, f)
            with self.when(-test):
                no = self.expr(e.right, f)
            return self.logic.choose(test, yes, no)
        if isinstance(e, A.UnaryExpression):
            a = self.expr(e.operand, f)
            op = e.op.name
            if op == "Plus":
                return a
            if op == "Minus":
                return self.logic.add((ZERO,) * n, a, sub=True)
            if op == "BitwiseNot":
                return tuple(-b for b in a)
            if op == "LogicalNot":
                return (-self.raw.make("OR", *a),)
            if op.startswith("Bitwise"):
                name = op[7:].upper()
                inv = {"NAND": "AND", "NOR": "OR", "XNOR": "XOR"}
                return (
                    self.logic.fold(inv.get(name, name), a)
                    * (-1 if name in inv else 1),
                )
        if isinstance(e, A.BinaryExpression):
            return self.binary(e, f)
        if isinstance(e, A.CallExpression):
            return self.call(e, f)
        self.fail(e, "unsupported expression " + e.kind.name)

    def binary(self, e, f):
        op = e.op.name
        gate = self.raw.make
        if op == "Add":
            pending = [e]
            words = []
            while pending:
                x = pending.pop()
                if (
                    isinstance(x, A.BinaryExpression)
                    and x.op.name == "Add"
                    and x.type.bitWidth == e.type.bitWidth
                ):
                    pending.extend([x.right, x.left])
                else:
                    words.append(self.expr(x, f))
            return self.logic.sum_words(words)
        a, b = self.expr(e.left, f), self.expr(e.right, f)
        if op == "Subtract":
            return self.logic.add(a, b, sub=True)
        if op == "Multiply":
            return self.logic.multiply(a, b)
        if op in ("Divide", "Mod"):
            divisor = as_int(b)
            if divisor and divisor & (divisor - 1) == 0 and not e.left.type.isSigned:
                k = divisor.bit_length() - 1
                return resize(a[k:] if op == "Divide" else a[:k], len(a))
        if op in (
            "LogicalShiftLeft",
            "ArithmeticShiftLeft",
            "LogicalShiftRight",
            "ArithmeticShiftRight",
        ):
            return self.logic.shift(
                a,
                b,
                left=op.endswith("Left"),
                arithmetic=e.left.type.isSigned and op.startswith("Arithmetic"),
            )
        if op in ("BinaryAnd", "BinaryOr", "BinaryXor", "BinaryXnor"):
            kind = op[6:].upper()
            return tuple(
                -gate("XOR", x, y) if kind == "XNOR" else gate(kind, x, y)
                for x, y in zip(a, b, strict=True)
            )
        if op in ("LogicalAnd", "LogicalOr"):
            return (gate(op[7:].upper(), gate("OR", *a), gate("OR", *b)),)
        if op in ("Equality", "Inequality", "CaseEquality", "CaseInequality"):
            return (self.logic.equal(a, b) * (-1 if "Inequality" in op else 1),)
        if op in ("LessThan", "LessThanEqual", "GreaterThan", "GreaterThanEqual"):
            if op in ("GreaterThan", "LessThanEqual"):
                a, b = b, a
            lt = self.logic.less(a, b, e.left.type.isSigned and e.right.type.isSigned)
            return (-lt if op.endswith("Equal") else lt,)
        self.fail(e, "unsupported binary operator " + op)

    def call(self, e, f):
        if e.isSystemCall:
            if e.subroutineName in ("$signed", "$unsigned"):
                return self.expr(e.arguments[0], f)
            self.fail(e, "system function must be constant")
        fn = e.subroutine
        if (
            fn in self.call_stack
            or fn.subroutineKind.name != "Function"
            or not fn.returnType.isIntegral
        ):
            self.fail(e, "expected a nonrecursive function with an integral result")
        call = Frame(live=f.live.copy(), return_var=fn.returnValVar)
        for pin, arg in zip(fn.arguments, e.arguments, strict=True):
            if pin.direction.name != "In":
                self.fail(pin, "function arguments must be inputs")
            call.local.add(pin)
            call.live.update(zip(self.keys(pin), self.expr(arg, f), strict=True))
        call.local.add(fn.returnValVar)
        self.call_stack.add(fn)
        self.returns.append([])
        self.statement(fn.body, call)
        exits = self.returns.pop()
        if exits and call.returned == ONE:
            _, value = exits.pop()
        else:
            value = tuple(self.value(k, call) for k in self.keys(fn.returnValVar))
        for test, bits in reversed(exits):
            value = self.logic.choose(test, bits, value)
        self.call_stack.remove(fn)
        if any(
            k[0] not in call.local and f.live.get(k) != v for k, v in call.live.items()
        ):
            self.fail(e, "function has a nonlocal side effect")
        return value

    def clock_name(self):
        clocks = set()
        for event in self.events:
            seen = set()
            v = event
            while v > 0 and v not in seen:
                seen.add(v)
                op, args = self.raw.nodes[v]
                if op != "REF":
                    break
                k = args[0]
                if k in self.input_keys:
                    clocks.add(self.input_keys[k])
                    break
                v = self.drivers.get(k, 0)
            else:
                raise ValueError("clock reference is not a positive-edge primary input")
            if op != "REF" or k not in self.input_keys or k[0].type.bitWidth != 1:
                raise ValueError("generated or vector clock is unsupported")
        if len(clocks) > 1:
            raise ValueError("multiple clock domains are unsupported")
        return next(iter(clocks), None)

    def link(self):
        g = Graph()
        g.clock = self.clock_name()
        g.ports = self.ports
        g.instances = self.instances
        g.adder = self.logic.adder
        bound = {1: ONE}
        for k, name in self.input_keys.items():
            if name != g.clock:
                bound[self.ref(k)] = g.inputs[name] = g.make("IN", name)
        for k in self.next:
            name = self.name(k)
            if name in g.state_bits or name in g.inputs:
                raise ValueError(f"duplicate state name {name}")
            bound[self.ref(k)] = g.state_bits[name] = g.make("IN", name)

        def resolve(lit):
            active = set()
            todo = [abs(lit)]
            while todo:
                i = todo[-1]
                if i in bound:
                    todo.pop()
                    continue
                op, args = self.raw.nodes[i]
                if op == "REF":
                    k = args[0]
                    if k not in self.drivers:
                        msg = (
                            "clock used as data"
                            if k in self.input_keys
                            else "undriven bit"
                        )
                        raise ValueError(f"{msg}: {self.name(k)}")
                    args = (self.drivers[k],)
                if i in active:
                    active.remove(i)
                    values = tuple(
                        bound[abs(v)] if v > 0 else -bound[abs(v)] for v in args
                    )
                    bound[i] = values[0] if op == "REF" else g.make(op, *values)
                    todo.pop()
                    continue
                active.add(i)
                for j in map(abs, args):
                    if j in active:
                        loop = next(
                            (
                                self.name(self.raw.nodes[v][1][0])
                                for v in reversed(todo)
                                if self.raw.nodes[v][0] == "REF"
                            ),
                            "combinational logic",
                        )
                        raise ValueError(
                            f"combinational loop or incomplete assignment at {loop}"
                        )
                    if j not in bound:
                        todo.append(j)
            return bound[abs(lit)] * (1 if lit > 0 else -1)

        for k, name in self.output_keys.items():
            g.outputs[name] = resolve(self.ref(k))
        for k, lit in self.next.items():
            g.next_bits[self.name(k)] = resolve(lit)
        g.net_names = {
            self.name(k): bound[v] for k, v in self.ref_cache.items() if v in bound
        }
        g.guard_proofs = []
        if self.obligations:
            tests = [
                (resolve(test), obj, reason) for test, obj, reason in self.obligations
            ]
            self.prove_guards(g, tests)
        if not g.outputs:
            raise ValueError("no output ports")
        return trim(g)

    def prove_guards(self, g, tests):
        """Prove every skipped undefined branch unreachable for *all* Q and inputs."""
        import z3

        terms = {ONE: z3.BoolVal(True)}

        def bit(v):
            return terms[v] if v > 0 else z3.Not(terms[-v])

        for i, (op, args) in g.nodes.items():
            if op == "IN":
                terms[i] = z3.Bool(f"v{i}")
            elif op == "XOR":
                terms[i] = z3.Xor(*map(bit, args))
            elif op == "OR":
                terms[i] = z3.Or(*map(bit, args))
        solver = z3.Solver()
        solver.set(timeout=10000)
        for test, obj, reason in tests:
            result = solver.check(bit(test))
            if result != z3.unsat:
                detail = "guard proof inconclusive" if result == z3.unknown else reason
                self.fail(obj, detail)
            g.guard_proofs.append(
                {
                    "check": reason,
                    "result": "unsat",
                    "expr": str(obj.syntax).strip()[:160],
                }
            )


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
