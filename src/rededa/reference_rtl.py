"""A second RTL interpreter for physical equivalence checking.

Only Slang's language elaboration is shared with the synthesis path. This
module creates its own compilation, interprets typed statements, links real
port directions and emits a bit equation table for gold.decode. It takes no
physical state names, mapping choices or graph built by the synthesizer.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pyslang as sl
from pyslang import ast as A

from .reference_rtl_bits import Equations, bits, number, resize


def _paths(paths):
    if isinstance(paths, (str, os.PathLike)):
        paths = [paths]
    return [str(Path(p)) for p in paths]


def _bindings(values):
    if isinstance(values, dict):
        return [k if v is None else f"{k}={v}" for k, v in values.items()]
    return [values] if isinstance(values, str) else list(values or ())


def _elaborate(paths, top, parameters, include_dirs, defines):
    sources = _paths(paths)
    if not sources:
        raise ValueError("the reference needs at least one source file")
    manager = sl.SourceManager()
    for folder in _paths(include_dirs):
        manager.addUserDirectories(folder)
    compiler = A.CompilationOptions()
    compiler.topModules = {top}
    compiler.paramOverrides = _bindings(parameters)
    preprocessor = sl.parsing.PreprocessorOptions()
    preprocessor.predefines = _bindings(defines)
    options = sl.Bag([compiler, preprocessor])
    design = A.Compilation(options)
    design.addSyntaxTree(sl.syntax.SyntaxTree.fromFiles(sources, manager, options))
    modules = design.getRoot().topInstances
    diagnostics = design.getAllDiagnostics()
    if design.hasIssuedErrors or any(d.isError() for d in diagnostics):
        raise ValueError(sl.DiagnosticEngine.reportAll(manager, diagnostics))
    if len(modules) != 1 or modules[0].name != top:
        raise ValueError(f"cannot identify the unique reference top {top!r}")
    return design, modules[0]


def compile_module(paths, top, *, parameters=None, include_dirs=(), defines=()):
    """Build a source-only module dictionary accepted by gold.decode."""
    design, module = _elaborate(paths, top, parameters, include_dirs, defines)
    interpreter = _Interpreter(module, design.sourceManager)
    try:
        return interpreter.run()
    except ValueError as exc:
        if interpreter.location is None:
            raise
        manager = design.sourceManager
        loc = manager.getFullyExpandedLoc(interpreter.location)
        file = Path(manager.getFileName(loc)).name
        line = manager.getLineNumber(loc)
        col = manager.getColumnNumber(loc)
        raise ValueError(f"{file}:{line}:{col}: {exc}") from exc


def rom_shape(paths, top, *, parameters=None, include_dirs=(), defines=()):
    """Inspect ROM dimensions before creating any bit vectors or truth tables."""
    design, module = _elaborate(paths, top, parameters, include_dirs, defines)
    widths = []
    for port in module.body.portList:
        _Interpreter._port(port)
        kind = "input" if port.direction == A.ArgumentDirection.In else "output"
        widths.append((kind, _width(port.type)))
    storage_bits = 0
    sequential = False

    def inspect(item):
        nonlocal storage_bits, sequential
        if isinstance(item, A.GenerateBlockSymbol) and item.isUninstantiated:
            return A.VisitAction.Skip
        if isinstance(item, A.VariableSymbol) and item.type.isUnpackedArray:
            if not item.type.hasFixedRange:
                raise ValueError("ROM requires fixed-size arrays")
            storage_bits += item.type.fixedRange.width * _width(item.type.arrayElementType)
        if isinstance(item, A.ProceduralBlockSymbol):
            kind = item.procedureKind
            if kind in (A.ProceduralBlockKind.AlwaysFF, A.ProceduralBlockKind.AlwaysLatch):
                sequential = True
            if isinstance(item.body, A.TimedStatement) and isinstance(
                item.body.timing, A.SignalEventControl
            ):
                sequential |= item.body.timing.edge != A.EdgeKind.None_

    module.visit(inspect)
    return widths, storage_bits, sequential


def _width(t):
    if not t.isIntegral or not 1 <= t.bitWidth <= 65536:
        raise ValueError(f"unsupported reference word type {t}")
    return t.bitWidth


def _constant(value, width):
    if not isinstance(value, sl.SVInt) or value.hasUnknown:
        raise ValueError("reference requires a known integral constant (no X/Z)")
    return bits(int(value), width)


def _index(t, value):
    if not t.fixedRange.containsPoint(value):
        raise ValueError(f"out of range reference select {value} in {t.fixedRange}")
    return t.fixedRange.translateIndex(value)


def _indices(t):
    span = t.fixedRange
    step = 1 if span.left >= span.right else -1
    return range(span.right, span.left + step, step)


def _assignment(expr):
    if not isinstance(expr, A.AssignmentExpression) or expr.isCompound or expr.timingControl:
        raise ValueError(f"unsupported reference assignment {expr.syntax}")
    return expr.left, expr.right


class _Interpreter:
    def __init__(self, instance, manager):
        self.instance = instance
        self.manager = manager
        self.location = None
        self.prefix = instance.name + "."
        self.net = Equations()
        self.signals = {}
        self.owners = {}
        self.calls = set()
        self.lvalues = []
        self.iterators = {}
        self.unroll = 0

    def run(self):
        for port in self.instance.body.portList:
            symbol = self._port(port)
            pins = self.word(symbol)
            span = port.type.fixedRange
            direction = "input" if port.direction == A.ArgumentDirection.In else "output"
            self.net.ports[port.name] = {
                "direction": direction,
                "bits": list(pins),
                "offset": span.lower,
                "upto": int(span.left < span.right),
            }
            if direction == "input":
                self.net.inputs.update(pins)
        self.scope(self.instance.body)
        self.location = None
        return self.net.encode()

    @staticmethod
    def _port(port):
        if (
            port.direction not in (A.ArgumentDirection.In, A.ArgumentDirection.Out)
            or not port.internalSymbol
            or port.internalExpr
            or port.initializer
        ):
            raise ValueError(f"unsupported reference port {port.name}")
        _width(port.type)
        return port.internalSymbol

    def word(self, symbol, row=None):
        name = symbol.hierarchicalPath
        if not name.startswith(self.prefix) or not isinstance(
            symbol, (A.NetSymbol, A.VariableSymbol)
        ):
            raise ValueError(f"unsupported reference symbol {name!r}")
        name = name[len(self.prefix) :]
        t = symbol.type
        if row is not None:
            if not t.isUnpackedArray or not t.hasFixedRange:
                raise ValueError("expected a fixed-size reference memory")
            _index(t, row)
            t = t.arrayElementType
            name += f"[{row}]"
        if name not in self.signals:
            width = _width(t)
            labels = [name] if width == 1 else [f"{name}[{i}]" for i in _indices(t)]
            if len(labels) != width:
                raise ValueError(f"unsupported multidimensional reference word {name!r}")
            self.signals[name] = tuple(self.net.wire(x) for x in labels)
            self.owners[name] = symbol
        elif self.owners[name] != symbol:
            raise ValueError(f"ambiguous reference net {name!r}")
        return self.signals[name]

    def assign(self, targets, data):
        if len(targets) != len(data):
            raise ValueError("reference assignment width mismatch")
        for target, value in zip(targets, data, strict=True):
            self.net.drive(target, value)

    def connect(self, instance):
        for conn in instance.portConnections:
            port, binding = conn.port, conn.expression
            symbol = self._port(port)
            if binding is None:
                # A used, undriven input is caught by the final fan-in traversal.
                continue
            pins = self.word(symbol)
            if port.direction == A.ArgumentDirection.In:
                self.assign(pins, self.eval(binding, {}))
            else:
                lhs, rhs = _assignment(binding)
                if not isinstance(rhs, A.EmptyArgumentExpression):
                    raise ValueError(f"unsupported conversion on output {port.name}")
                self.assign(self.targets(lhs, {}), pins)
        self.scope(instance.body)

    def scope(self, scope):
        for item in scope:
            self.location = item.location
            if isinstance(
                item,
                (
                    A.PortSymbol,
                    A.ParameterSymbol,
                    A.GenvarSymbol,
                    A.SubroutineSymbol,
                    A.StatementBlockSymbol,
                ),
            ):
                continue
            if isinstance(item, A.GenerateBlockSymbol):
                if not item.isUninstantiated:
                    self.scope(item)
            elif isinstance(item, A.GenerateBlockArraySymbol):
                for entry in item.entries:
                    if not entry.isUninstantiated:
                        self.scope(entry)
            elif isinstance(item, A.InstanceSymbol):
                self.connect(item)
            elif isinstance(item, A.NetSymbol):
                if item.delay or item.netType.name != "wire":
                    raise ValueError(f"unsupported reference net {item.hierarchicalPath}")
                if item.initializer:
                    self.assign(self.word(item), self.eval(item.initializer, {}))
            elif isinstance(item, A.VariableSymbol):
                if item.initializer is not None:
                    raise ValueError("explicit HDL register initialization is unsupported")
            elif isinstance(item, A.ContinuousAssignSymbol):
                if item.delay:
                    raise ValueError("delayed assignments are unsupported")
                lhs, rhs = _assignment(item.assignment)
                self.assign(self.targets(lhs, {}), self.eval(rhs, {}))
            elif isinstance(item, A.ProceduralBlockSymbol):
                self.process(item)
            else:
                raise ValueError(f"unsupported reference declaration {item.kind}")

    def literal(self, expr, env):
        value = number(self.eval(expr, env), expr.type.isSigned)
        if value is None:
            raise ValueError(f"expected a static integer {expr.syntax}")
        return value

    def _slice(self, expr, env):
        """Compute the offset and width of a constant packed selection."""
        t = expr.value.type
        _width(t)
        if isinstance(expr, A.ElementSelectExpression):
            return _index(t, self.literal(expr.selector, env)), 1
        start = self.literal(expr.left, env)
        other = self.literal(expr.right, env)
        if expr.selectionKind == A.RangeSelectionKind.IndexedUp:
            other = start + other - 1
        elif expr.selectionKind == A.RangeSelectionKind.IndexedDown:
            other = start - other + 1
        a, b = _index(t, start), _index(t, other)
        return min(a, b), abs(b - a) + 1

    def targets(self, lhs, env):
        if isinstance(lhs, A.NamedValueExpression):
            return self.word(lhs.symbol)
        if isinstance(lhs, A.ConcatenationExpression):
            return tuple(k for part in reversed(lhs.operands) for k in self.targets(part, env))
        if isinstance(lhs, (A.RangeSelectExpression, A.ElementSelectExpression)):
            if lhs.value.type.isUnpackedArray:
                return self.word(lhs.value.symbol, self.literal(lhs.selector, env))
            offset, width = self._slice(lhs, env)
            return self.targets(lhs.value, env)[offset : offset + width]
        raise ValueError(f"unsupported reference lvalue {lhs.kind}")

    def choices(self, expr, env):
        """Enumerate a dynamic selector with signed bounds and true address labels."""
        t = expr.value.type
        index = self.eval(expr.selector, env)
        signed = expr.selector.type.isSigned
        if not t.hasFixedRange or t.fixedRange.width > 16384:
            raise ValueError("reference selector exceeds fixed array limits")
        for label in _indices(t):
            pattern = bits(label, len(index))
            if number(pattern, signed) == label:
                yield label, self.net.equal(index, pattern)

    def _read(self, pins, env):
        value = tuple(self.iterators.get(key, env.get(key, key)) for key in pins)
        if None in value:
            raise ValueError("incomplete assignment read in a combinational process")
        return value

    def element(self, expr, env):
        memory = expr.value.type.isUnpackedArray
        if not memory:
            source = self.eval(expr.value, env)

        def at(label):
            if memory:
                return self._read(self.word(expr.value.symbol, label), env)
            return (source[_index(expr.value.type, label)],)

        value = number(self.eval(expr.selector, env), expr.selector.type.isSigned)
        if value is not None:
            return at(value)
        span = expr.value.type.fixedRange
        index_width = _width(expr.selector.type)
        if (
            index_width <= 16
            and not expr.selector.type.isSigned
            and span.lower == 0
            and span.width == 1 << index_width
        ):
            result = at(0)
        else:
            result = ("x",) * _width(expr.type)
        for label, enabled in self.choices(expr, env):
            result = self.net.select(enabled, at(label), result)
        return result

    def indexed_part(self, expr, env):
        """Decode every address that overlaps the vector, keeping invalid bits X."""
        source = self.eval(expr.value, env)
        offset = self.eval(expr.left, env)
        signed = expr.left.type.isSigned
        width = _width(expr.type)
        span = expr.value.type.fixedRange
        if span.width != len(source) or (span.width + width) * width > 262144:
            raise ValueError("reference indexed part-select exceeds packed vector limits")
        upward = expr.selectionKind == A.RangeSelectionKind.IndexedUp
        result = ("x",) * width
        for low in range(span.lower - width + 1, span.upper + 1):
            base = low if upward else low + width - 1
            pattern = bits(base, len(offset))
            if number(pattern, signed) != base:
                continue
            select = self.net.equal(offset, pattern)
            if select == "0":
                continue
            labels = range(low, low + width)
            if span.left < span.right:
                labels = reversed(labels)
            value = tuple(
                source[span.translateIndex(i)] if span.containsPoint(i) else "x" for i in labels
            )
            result = self.net.select(select, value, result)
        return result

    def eval(self, expr, env):
        self.location = expr.sourceRange.start
        result = self.expression(expr, env)
        if len(result) != _width(expr.type):
            raise ValueError(f"incorrect width in reference expression {expr.syntax}")
        return result

    def expression(self, expr, env):
        width = _width(expr.type)
        if expr.constant is not None:
            return _constant(expr.constant.value, width)
        if isinstance(expr, (A.IntegerLiteral, A.UnbasedUnsizedIntegerLiteral)):
            return _constant(expr.value, width)
        if isinstance(expr, A.NamedValueExpression):
            if isinstance(expr.symbol, A.ParameterSymbol):
                return _constant(expr.symbol.value.value, width)
            return self._read(self.word(expr.symbol), env)
        if isinstance(expr, A.LValueReferenceExpression) and self.lvalues:
            return self.lvalues[-1]
        if isinstance(expr, A.CallExpression):
            return self.function(expr, env)
        if isinstance(expr, A.ConversionExpression):
            # A mixed signed/unsigned operation propagates its *unsigned*
            # context into both operands before extending them. A standalone
            # assignment, however, extends the RHS in its own signedness.
            signed = expr.operand.type.isSigned
            if expr.conversionKind == A.ConversionKind.Propagated:
                signed = signed and expr.type.isSigned
            return resize(self.eval(expr.operand, env), width, signed)
        if isinstance(expr, A.ConcatenationExpression):
            return tuple(x for part in reversed(expr.operands) for x in self.eval(part, env))
        if isinstance(expr, A.ReplicationExpression):
            return self.eval(expr.concat, env) * self.literal(expr.count, env)
        if isinstance(expr, A.ElementSelectExpression):
            return self.element(expr, env)
        if isinstance(expr, A.RangeSelectExpression):
            if expr.selectionKind != A.RangeSelectionKind.Simple and expr.left.constant is None:
                return self.indexed_part(expr, env)
            offset, width = self._slice(expr, env)
            return self.eval(expr.value, env)[offset : offset + width]
        if isinstance(expr, A.ConditionalExpression):
            condition = self.condition(expr, env)
            if condition in ("0", "1"):
                return self.eval(expr.left if condition == "1" else expr.right, env)
            return self.net.select(condition, self.eval(expr.left, env), self.eval(expr.right, env))
        if isinstance(expr, A.UnaryExpression):
            return self.unary(expr.op.name, self.eval(expr.operand, env))
        if isinstance(expr, A.BinaryExpression):
            return self.binary(expr, self.eval(expr.left, env), self.eval(expr.right, env))
        raise ValueError(f"unsupported reference expression {expr.kind} {expr.syntax}")

    def condition(self, expr, env):
        if len(expr.conditions) != 1 or expr.conditions[0].pattern is not None:
            raise ValueError("reference does not support pattern matching")
        return self.net.fold("OR", self.eval(expr.conditions[0].expr, env))

    def unary(self, op, x):
        n = self.net
        if op == "Plus":
            return x
        if op == "Minus":
            return n.add(("0",) * len(x), x, subtract=True)
        if op == "LogicalNot":
            return (n.inv(n.fold("OR", x)),)
        if op == "BitwiseNot":
            return tuple(n.inv(k) for k in x)
        reductions = {
            "BitwiseAnd": "AND",
            "BitwiseNand": "AND",
            "BitwiseOr": "OR",
            "BitwiseNor": "OR",
            "BitwiseXor": "XOR",
            "BitwiseXnor": "XOR",
        }
        if op in reductions:
            result = n.fold(reductions[op], x)
            return (
                n.inv(result) if op in ("BitwiseNand", "BitwiseNor", "BitwiseXnor") else result,
            )
        raise ValueError(f"unsupported reference unary {op}")

    def binary(self, expr, a, b):
        n, op = self.net, expr.op.name
        signed = expr.left.type.isSigned and expr.right.type.isSigned
        if op in ("LogicalAnd", "LogicalOr"):
            return (
                n.binary("AND" if op == "LogicalAnd" else "OR", n.fold("OR", a), n.fold("OR", b)),
            )
        if op in (
            "LogicalShiftLeft",
            "ArithmeticShiftLeft",
            "LogicalShiftRight",
            "ArithmeticShiftRight",
        ):
            return n.shift(
                a, b, op.endswith("Right"), op.startswith("Arithmetic") and expr.left.type.isSigned
            )
        if len(a) != len(b):
            raise ValueError(f"unsupported mixed-width operator {expr.syntax}")
        if op in ("Add", "Subtract"):
            return n.add(a, b, subtract=op == "Subtract")
        if op == "Multiply":
            return n.multiply(a, b)
        if op in ("Divide", "Mod") and not signed:
            divisor = number(b)
            if divisor and not divisor & (divisor - 1):
                shift = divisor.bit_length() - 1
                return resize(a[shift:] if op == "Divide" else a[:shift], len(a))
            if divisor:
                quotient, remainder = n.divmod_constant(a, divisor)
                return remainder if op == "Mod" else quotient
        if op in ("Equality", "Inequality"):
            equal = n.equal(a, b)
            return (equal if op == "Equality" else n.inv(equal),)
        if op in ("LessThan", "LessThanEqual", "GreaterThan", "GreaterThanEqual"):
            if op in ("GreaterThan", "LessThanEqual"):
                a, b = b, a
            less = n.less(a, b, signed)
            return (n.inv(less) if op.endswith("Equal") else less,)
        if op in ("BinaryAnd", "BinaryOr", "BinaryXor", "BinaryXnor"):
            gate = "XOR" if op == "BinaryXnor" else op.removeprefix("Binary").upper()
            value = tuple(n.binary(gate, x, y) for x, y in zip(a, b, strict=True))
            return tuple(n.inv(k) for k in value) if op == "BinaryXnor" else value
        raise ValueError(f"unsupported reference binary {op} in {expr.syntax}")

    def process(self, block):
        kind, stmt = block.procedureKind, block.body
        clock = None
        if kind in (A.ProceduralBlockKind.Always, A.ProceduralBlockKind.AlwaysFF):
            if not isinstance(stmt, A.TimedStatement):
                raise ValueError("reference requires a process event control")
            control, stmt = stmt.timing, stmt.stmt
            if isinstance(control, A.SignalEventControl):
                if control.edge != A.EdgeKind.PosEdge or control.iffCondition:
                    raise ValueError("reference requires a single positive edge")
                if (
                    not isinstance(control.expr, A.NamedValueExpression)
                    or _width(control.expr.type) != 1
                ):
                    raise ValueError("reference requires a scalar clock signal")
                (clock,) = self.eval(control.expr, {})
            elif (
                not isinstance(control, A.ImplicitEventControl)
                or kind == A.ProceduralBlockKind.AlwaysFF
            ):
                raise ValueError("unsupported reference process event control")
        elif kind not in (A.ProceduralBlockKind.AlwaysComb, A.ProceduralBlockKind.Initial):
            raise ValueError(f"unsupported reference procedure {kind}")
        if kind == A.ProceduralBlockKind.Initial and isinstance(stmt, A.ExpressionStatement):
            if isinstance(stmt.expr, A.CallExpression) and stmt.expr.isSystemCall:
                self.load_image(stmt.expr)
                return
        writes = self.execute(stmt, {}, clock is not None)
        if kind == A.ProceduralBlockKind.Initial and writes:
            raise ValueError("active initial statements are unsupported")
        for output, value in writes.items():
            if value is None:
                raise ValueError(f"inferred latch in reference {self.net.labels[output]}")
            self.net.drive(output, value, clock)

    def merge(self, test, yes, no, edge):
        out = {}
        for pin in sorted(yes.keys() | no.keys()):
            before = pin if edge else None
            a, b = yes.get(pin, before), no.get(pin, before)
            out[pin] = None if a is None or b is None else self.net.choose(test, a, b)
        return out

    def execute(self, stmt, writes, edge):
        # Blocking assignments see the writes of this process so far. At a
        # positive edge, all reads come from the pre-edge values instead.
        env = {} if edge else writes
        if stmt is None or isinstance(stmt, A.EmptyStatement):
            return writes
        self.location = stmt.sourceRange.start
        if isinstance(stmt, A.BlockStatement) and stmt.blockKind == A.StatementBlockKind.Sequential:
            return self.execute(stmt.body, writes, edge)
        if isinstance(stmt, A.StatementList):
            loop_vars = {
                var.hierarchicalPath
                for sub in stmt.list
                if isinstance(sub, A.ForLoopStatement)
                for var in sub.loopVars
            }
            for sub in stmt.list:
                if (
                    isinstance(sub, A.VariableDeclStatement)
                    and sub.symbol.hierarchicalPath in loop_vars
                ):
                    continue
                writes = self.execute(sub, writes, edge)
            return writes
        if isinstance(stmt, A.ForLoopStatement):
            return self.loop(stmt, writes, edge)
        if isinstance(stmt, A.ConditionalStatement):
            test = self.condition(stmt, env)
            if test in ("0", "1"):
                return self.execute(stmt.ifTrue if test == "1" else stmt.ifFalse, writes, edge)
            return self.merge(
                test,
                self.execute(stmt.ifTrue, writes.copy(), edge),
                self.execute(stmt.ifFalse, writes.copy(), edge),
                edge,
            )
        if isinstance(stmt, A.CaseStatement) and stmt.condition == A.CaseStatementCondition.Normal:
            selector = self.eval(stmt.expr, env)
            groups = [
                (item.stmt, [self.eval(label, env) for label in item.expressions])
                for item in stmt.items
            ]
            default_case = stmt.defaultCase
            if default_case is None and self.exhaustive(selector, groups):
                default_case = groups[-1][0]
            default = self.execute(default_case, writes.copy(), edge)
            for branch, labels in reversed(groups):
                tests = [self.net.equal(selector, label) for label in labels]
                match = self.net.fold("OR", tests)
                if match == "0":
                    continue
                chosen = self.execute(branch, writes.copy(), edge)
                default = chosen if match == "1" else self.merge(match, chosen, default, edge)
            return default
        if isinstance(stmt, A.ExpressionStatement):
            assignment = stmt.expr
            if not isinstance(assignment, A.AssignmentExpression):
                raise ValueError(f"unsupported reference statement {stmt.syntax}")
            if edge != assignment.isNonBlocking or assignment.timingControl:
                raise ValueError(
                    "reference requires nonblocking edge writes and blocking combinational writes"
                )
            lhs, data = assignment.left, self.assignment_value(assignment, env)
            if (
                isinstance(lhs, A.ElementSelectExpression)
                and number(self.eval(lhs.selector, env)) is None
            ):
                if not edge:
                    raise ValueError("dynamic combinational writes are unsupported")
                for label, enabled in self.choices(lhs, env):
                    if lhs.value.type.isUnpackedArray:
                        pins = self.word(lhs.value.symbol, label)
                    else:
                        pins = (self.targets(lhs.value, env)[_index(lhs.value.type, label)],)
                    for wire, value in zip(pins, data, strict=True):
                        writes[wire] = self.net.choose(enabled, value, writes.get(wire, wire))
            else:
                for wire, value in zip(self.targets(lhs, env), data, strict=True):
                    if wire in self.iterators:
                        raise ValueError("reference loop counter modified in its body")
                    writes[wire] = value
            return writes
        raise ValueError(f"unsupported reference statement {stmt.kind}")

    def assignment_value(self, assignment, env):
        if not assignment.isCompound:
            return self.eval(assignment.right, env)
        self.lvalues.append(self.eval(assignment.left, env))
        try:
            return self.eval(assignment.right, env)
        finally:
            self.lvalues.pop()

    @staticmethod
    def exhaustive(selector, groups):
        """Recognize complete ordinary cases, including known extension bits."""
        free = sum(x not in ("0", "1") for x in selector)
        if free > 16:
            return False
        labels = {
            value
            for _, items in groups
            for value in items
            if number(value) is not None
            and all(a not in ("0", "1") or a == b for a, b in zip(selector, value, strict=True))
        }
        return len(labels) == 1 << free

    def function(self, call, env):
        if call.isSystemCall or call.subroutineKind != A.SubroutineKind.Function:
            raise ValueError(f"unsupported reference call {call.subroutineName}")
        fn = call.subroutine
        name = fn.hierarchicalPath
        if name in self.calls or not fn.returnValVar:
            raise ValueError(f"unsupported recursive or void reference function {name}")
        frame = dict(env)
        local = set()
        for arg, value in zip(fn.arguments, call.arguments, strict=True):
            if arg.direction != A.ArgumentDirection.In:
                raise ValueError("reference functions require input-only arguments")
            pins = self.word(arg)
            local.update(pins)
            frame.update(zip(pins, self.eval(value, env), strict=True))
        result = self.word(fn.returnValVar)
        local.update(result)
        self.calls.add(name)
        try:
            if isinstance(fn.body, A.ReturnStatement):
                return self.eval(fn.body.expr, frame)
            values = self.execute(fn.body, frame, False)
        finally:
            self.calls.remove(name)
        if any(k not in local and env.get(k) != v for k, v in values.items()):
            raise ValueError("reference functions must not modify external state")
        if any(values.get(k) is None for k in result):
            raise ValueError(f"incomplete reference function {name}")
        return tuple(values[k] for k in result)

    def loop(self, stmt, writes, edge):
        if len(stmt.steps) != 1 or stmt.stopExpr is None:
            raise ValueError("reference needs a static for loop with one step")
        if len(stmt.loopVars) == 1 and not stmt.initializers:
            var = stmt.loopVars[0]
            init = var.initializer
        elif not stmt.loopVars and len(stmt.initializers) == 1:
            target, init = _assignment(stmt.initializers[0])
            if not isinstance(target, A.NamedValueExpression):
                raise ValueError("reference needs a simple loop counter")
            var = target.symbol
        else:
            raise ValueError("reference needs a single loop counter")
        pins = self.word(var)
        if init is None or any(key in self.iterators for key in pins):
            raise ValueError("invalid reference loop initialization")
        value = self.eval(init, {})
        step = stmt.steps[0]
        if isinstance(step, A.AssignmentExpression):
            target = step.left
        elif isinstance(step, A.UnaryExpression) and step.op.name in (
            "Preincrement",
            "Postincrement",
            "Predecrement",
            "Postdecrement",
        ):
            target = step.operand
        else:
            raise ValueError("unsupported reference loop increment")
        if not isinstance(target, A.NamedValueExpression) or target.symbol != var:
            raise ValueError("reference loop step must update its counter")
        try:
            for index in range(4097):
                if number(value) is None:
                    raise ValueError("nonconstant reference loop counter")
                self.iterators.update(zip(pins, value, strict=True))
                if not self.literal(stmt.stopExpr, {}):
                    return writes
                self.unroll += 1
                if index >= 4096 or self.unroll > 65536:
                    raise ValueError("reference loop unroll limit exceeded")
                writes = self.execute(stmt.body, writes, edge)
                if isinstance(step, A.AssignmentExpression):
                    value = self.assignment_value(step, {})
                else:
                    delta = -1 if step.op.name.endswith("decrement") else 1
                    value = bits(number(value) + delta, len(pins))
        finally:
            for pin in pins:
                self.iterators.pop(pin, None)

    def load_image(self, call):
        """Load a complete, bounded ROM image relative to its source unit."""
        radix = {"$readmemh": 16, "$readmemb": 2}.get(call.subroutineName)
        if radix is None or len(call.arguments) != 2:
            raise ValueError(f"unsupported initial call {call.subroutineName}")
        file, dest = call.arguments
        if not isinstance(file, A.StringLiteral) or not isinstance(dest, A.AssignmentExpression):
            raise ValueError("reference readmem needs a literal file and a memory")
        relative = Path(file.value)
        location = self.manager.getFullyExpandedLoc(call.sourceRange.start)
        base = Path(self.manager.getFullPath(location.buffer)).resolve().parent
        path = (base / relative).resolve()
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or not path.is_relative_to(base)
            or path.suffix.lower() not in {".hex", ".mem", ".memh", ".memb"}
            or not path.is_file()
            or path.stat().st_size > 4 * 1024**2
        ):
            raise ValueError("unsafe, missing or oversized readmem image")
        if not isinstance(dest.left, A.NamedValueExpression):
            raise ValueError("readmem destination must name a fixed-size array")
        memory = dest.left.symbol
        t = memory.type
        if not t.isUnpackedArray or not t.hasFixedRange or t.fixedRange.width > 16384:
            raise ValueError("unsupported readmem array")
        span = t.fixedRange
        width = _width(t.arrayElementType)
        if width * span.width > 65536 or span.lower < 0 or span.left > span.right:
            raise ValueError("reference readmem needs a bounded ascending address range")
        text = re.sub(r"/\*.*?\*/|//[^\n]*", " ", path.read_text(encoding="utf-8-sig"), flags=re.S)
        row = span.lower
        seen = set()
        for token in text.split():
            if re.fullmatch(r"@[0-9a-fA-F]+", token):
                row = int(token[1:], 16)
                continue
            if not re.fullmatch(r"[0-9a-fA-F][0-9a-fA-F_]*", token):
                raise ValueError("unknown or unsupported digit in readmem data")
            value = int(token, radix)
            if row in seen or not span.containsPoint(row) or value.bit_length() > width:
                raise ValueError("invalid, duplicate or overflowing readmem word")
            self.assign(self.word(memory, row), bits(value, width))
            seen.add(row)
            row += 1
        if len(seen) != span.width:
            raise ValueError("incomplete reference readmem image")
