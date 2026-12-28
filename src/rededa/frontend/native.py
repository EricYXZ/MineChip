"""Two-state synthesis from MineChip's own HDL parser.

Each declared bit has a symbolic reference until module binding is complete.
No reference interpreter, golden netlist or solver netlist participates in
the construction. Clocked updates read the old frame and write a separate
pending map. Unknown widths, unhandled statements and ambiguous nets fail.
"""

from __future__ import annotations
from contextlib import contextmanager
from dataclasses import dataclass
import ast
import re
from .. import reference_rtl_parse as sv
from ..logic import ONE, ZERO, const, as_int, resize, Logic
from ..rtl import Graph, trim

LIMIT = 65536


def error(node, reason):
    raise ValueError(f"{getattr(node, 'where', 'native HDL')}: {reason}")


def width(n, node):
    if not 1 <= n <= LIMIT:
        error(node, "invalid or excessive packed width")
    return n


@dataclass(frozen=True, slots=True)
class Word:
    bits: tuple
    signed: bool = False
    first: int = 0
    delta: int = 1

    def wide(self, n, signed=None):
        return resize(self.bits, n, self.signed if signed is None else signed)


@dataclass(frozen=True, slots=True)
class Pin:
    names: tuple
    word: Word
    writable: bool = True


@dataclass(frozen=True, slots=True)
class Array:
    """A small one-dimensional bank flattened in numeric row, then LSB order."""

    rows: dict[int, Pin]
    width: int
    signed: bool
    kind: str


def array_at(expr, scope):
    if expr.op == "[]" and expr.args[0].op == "id":
        candidate = scope.get(expr.args[0].value)
        if isinstance(candidate, Array):
            return candidate
    return None


def is_static(e, scope):
    """Compile-time expressions may only depend on constants and loop indices."""
    if e.op == "id":
        symbol = scope.get(e.value)
        return isinstance(symbol, Pin) and not symbol.names and as_int(symbol.word.bits) is not None
    return all(is_static(arg, scope) for arg in e.args)


def num(n, w=32, signed=True):
    return Word(const(n, w), signed)


def unknown(e):
    """Return a sized placeholder only for an entirely unknown binary literal."""
    text = e.value.lower().replace("_", "")
    if text in ("'x", "'z"):
        return num(0, 1, False)
    match = re.fullmatch(r"(\d+)'(s?)b[xz?]+", text)
    if match:
        return num(0, width(int(match[1]), e), bool(match[2]))
    return None


def literal(e, context=0):
    raw = e.value.replace("_", "")
    if raw.startswith('"'):
        val = ast.literal_eval(e.value).encode("ascii")
        return num(int.from_bytes(val, "big"), width(8 * len(val), e), False)
    if raw in ("'0", "'1"):
        return num(-int(raw[-1]), max(context, 1), False)
    if raw.isdecimal():
        val = int(raw)
        return num(val, width(max(32, val.bit_length() + 1), e))
    m = re.fullmatch(r"([0-9]*)'([sS]?)([bBoOdDhH])([0-9a-fA-F]+)", raw)
    if not m:
        error(e, "only binary hardware literals are supported")
    size, s, b, digits = m.groups()
    val = int(digits, dict(b=2, o=8, d=10, h=16)[b.lower()])
    return num(val, width(int(size) if size else max(32, val.bit_length() + bool(s)), e), bool(s))


def mapping(connections, declarations, node):
    names = [x.name for x in declarations]
    named = any(key for key, v in connections)
    result = {}
    for j, (key, value) in enumerate(connections):
        if not named:
            if j >= len(names):
                error(node, "too many port or parameter connections")
            key = names[j]
        if key not in names or key in result:
            error(node, f"unknown or repeated connection {key!r}")
        result[key] = value
    return result


class Synthesis:
    def __init__(self, modules, top, adder, case_style, max_unroll):
        self.modules = modules
        self.raw = Graph()
        self.logic = Logic(self.raw, adder)
        self.top = top
        self.style = case_style
        self.max_unroll = max_unroll
        if case_style not in ("priority", "parallel"):
            raise ValueError("invalid case style")
        self.drv = {}
        self.driver_sites = {}
        self.declaration_sites = {}
        self.refs = {}
        self.pending = {}
        self.initial = {}
        self.inputs = {}
        self.outputs = {}
        self.ports = {}
        self.clocks = set()
        self.instances = []
        self.limits = []
        self.depth = 0
        self.unrolled = 0
        self.conditions = []
        self.storage_bits = 0
        self.array_work = 0
        self.array_targets = set()
        self.net_bits = set()
        self.write_muxes = {}
        self.calls = set()
        self.function_steps = 0

    @contextmanager
    def assuming(self, *conditions):
        # Keep guards symbolic until a potentially undefined operation needs
        # them. Ordinary RTL must not pay for an auxiliary predicate cone.
        old = len(self.conditions)
        self.conditions.extend(conditions)
        try:
            yield
        finally:
            del self.conditions[old:]

    def limit(self, bad, expr):
        self.limits.append((self.bit("AND", *self.conditions, bad), expr))

    def ref(self, name):
        if name not in self.refs:
            self.refs[name] = self.raw.make("REF", name)
        return self.refs[name]

    def bit(self, op, *args):
        return self.raw.make(op, *args)

    def int(self, e, scope):
        w = self.read(e, scope, {})
        x = as_int(w.bits, w.signed)
        if x is None:
            error(e, "compile-time integer required")
        return x

    def constant(self, e, scope):
        if not is_static(e, scope):
            error(e, "expected a static integer expression")
        return self.int(e, scope)

    def dimensions(self, d, scope):
        if d.packed:
            left, right = (self.constant(e, scope) for e in d.packed)
            return width(abs(left - right) + 1, d), right, 1 if left >= right else -1
        return (32 if d.kind in ("integer", "int", "genvar") else 1), 0, 1

    def declare(self, d, scope, path, override=None):
        n, first, delta = self.dimensions(d, scope)
        if d.unpacked:
            if d.direction or d.init or d.kind not in ("logic", "reg", "wire"):
                error(d, "expected an internal, uninitialized single-dimensional array")
            low, high = sorted(self.constant(x, scope) for x in d.unpacked)
            count = high - low + 1
            self.storage_bits += n * count
            if self.storage_bits > 16384 or count > 4096:
                error(d, "logic array budget exceeded, use a physical memory macro")
            rows = {}
            for row in range(low, high + 1):
                stem = f"{path}{d.name}[{row}]"
                names = tuple(stem if n == 1 else f"{stem}[{first + i * delta}]" for i in range(n))
                self.array_targets.update(names)
                self.declaration_sites.update(dict.fromkeys(names, d))
                if d.kind == "wire":
                    self.net_bits.update(names)
                word = Word(tuple(self.ref(k) for k in names), d.signed, first, delta)
                rows[row] = Pin(names, word)
            scope[d.name] = Array(rows, n, d.signed, d.kind)
            return
        if d.kind in ("parameter", "localparam", "genvar"):
            if override is None and d.init is None:
                if d.kind == "genvar":
                    return
                error(d, f"unbound parameter {d.name}")
            if override is None and not is_static(d.init, scope):
                error(d, "nonconstant parameter expression")
            value = override or self.read(d.init, scope, {}, n if d.packed else 0)
            if as_int(value.bits) is None:
                error(d, "nonconstant parameter")
            if d.packed:
                value = Word(value.wide(n), d.signed, first, delta)
            scope[d.name] = Pin((), value, False)
            return
        name = path + d.name
        names = tuple(name if n == 1 else f"{name}[{first + i * delta}]" for i in range(n))
        self.declaration_sites.update(dict.fromkeys(names, d))
        if d.kind == "wire":
            self.net_bits.update(names)
        scope[d.name] = Pin(
            names,
            Word(tuple(self.ref(k) for k in names), d.signed, first, delta),
            d.direction != "input",
        )

    def pin(self, scope, e):
        if e.value not in scope:
            error(e, f"undeclared name {e.value}")
        pin = scope[e.value]
        if isinstance(pin, Array):
            error(e, "an unpacked array requires a row index")
        if isinstance(pin, sv.Function):
            error(e, "a function requires an argument list")
        return pin

    def natural(self, e, env):
        op = e.op
        args = e.args
        if op in ("id", "lit"):
            w = self.pin(env, e).word if op == "id" else (unknown(e) or literal(e))
            return len(w.bits), w.signed
        if op == "[]":
            bank = array_at(e, env)
            if bank is not None:
                return bank.width, bank.signed
            return 1, False
        if op in (":", "+:", "-:"):
            n = self.int(args[2], env)
            return width(abs(self.int(args[1], env) - n) + 1 if op == ":" else n, e), False
        if op == "call":
            if e.value == "$clog2":
                return 32, True
            if e.value in ("$signed", "$unsigned") and len(args) == 1:
                return self.natural(args[0], env)[0], e.value == "$signed"
            func = env.get(e.value)
            if not isinstance(func, sv.Function):
                error(e, f"unsupported function {e.value!r}")
            return self.dimensions(func.result, env)[0], func.result.signed
        if op == "concat":
            return width(sum(self.natural(a, env)[0] for a in args), e), False
        if op == "repeat":
            return width(self.int(args[0], env) * self.natural(args[1], env)[0], e), False
        if op in ("!", "&&", "||", "==", "!=", "<", ">", "<=", ">=") or (
            len(args) == 1 and op in ("&", "|", "^", "~&", "~|", "~^", "^~")
        ):
            return 1, False
        if op in ("<<", ">>", "<<<", ">>>") or len(args) == 1:
            return self.natural(args[0], env)
        if op == "?:" or len(args) == 2:
            a, b = self.natural(args[-2], env), self.natural(args[-1], env)
            return max(a[0], b[0]), a[1] and b[1]
        error(e, "unsupported expression " + op)

    def range(self, e, w, index):
        n = len(w.bits)
        offset = (index - w.first) * w.delta
        if not 0 <= offset < n:
            error(e, "selection outside packed word")
        return offset

    def indices(self, e, w, scope):
        op = e.op
        a = self.int(e.args[1], scope)
        if op == "[]":
            return [self.range(e, w, a)]
        b = self.int(e.args[2], scope)
        if op == ":":
            if (a - b) * w.delta < 0:
                error(e, "part select reverses declaration")
            base = b
            size = abs(a - b) + 1
        else:
            size = width(b, e)
            lo = a if op == "+:" else a - size + 1
            base = lo if w.delta > 0 else lo + size - 1
        return [self.range(e, w, base + i * w.delta) for i in range(width(size, e))]

    def fit(self, e, scope, live, n, signed):
        word = self.read(e, scope, live, n, signed)
        return word.wide(n, signed and word.signed)

    def truth(self, e, scope, live):
        return self.bit("OR", *self.read(e, scope, live).bits)

    def _decode_rows(self, bank, index, expr):
        """One shared row comparator per address, with no implicit truncation."""
        n = len(index.bits)
        self.array_work += len(bank.rows) * (n + bank.width)
        if self.array_work > 262144:
            error(expr, "logic array decoder budget exceeded")
        result = []
        for row, pin in bank.rows.items():
            pattern = const(row, n)
            if as_int(pattern, index.signed) == row:
                match = self.logic.equal(index.bits, pattern)
                result.append((match, pin))
        if not result:
            error(expr, "array row cannot be represented by its index")
        return result

    @staticmethod
    def _row(bank, index, expr):
        if index not in bank.rows:
            error(expr, "static array row out of range")
        return bank.rows[index]

    def _array_read(self, bank, expr, scope, live):
        index = self.read(expr.args[1], scope, live)
        literal_row = as_int(index.bits, index.signed)

        def value(pin):
            word = pin.word
            return tuple(live.get(k, v) for k, v in zip(pin.names, word.bits, strict=True))

        if literal_row is not None:
            pin = self._row(bank, literal_row, expr)
            return Word(value(pin), bank.signed, pin.word.first, pin.word.delta)
        rows = self._decode_rows(bank, index, expr)
        if len(rows) != 1 << len(index.bits):
            self.limit(-self.bit("OR", *(test for test, _ in rows)), expr)
        # Read all potential source rows from the active frame. The one-hot
        # comparator is shared across lanes and any write to the same index.
        lanes = [(test, value(pin)) for test, pin in rows]
        data = tuple(
            self.bit("OR", *(self.bit("AND", test, line[j]) for test, line in lanes))
            for j in range(bank.width)
        )
        shape = rows[0][1].word
        return Word(data, bank.signed, shape.first, shape.delta)

    def function(self, e, scope, live):
        func = scope.get(e.value)
        if not isinstance(func, sv.Function) or e.value in self.calls or len(self.calls) >= 32:
            error(e, "unknown or recursive function")
        if len(e.args) != len(func.arguments):
            error(e, "incorrect function argument count")
        # A supported function is a pure expression over input arguments
        # and parameters. Do not capture a caller's mutable frame.
        local = {
            k: value
            for k, value in scope.items()
            if isinstance(value, sv.Function) or (isinstance(value, Pin) and not value.names)
        }
        names = {e.value}
        for arg, source in zip(func.arguments, e.args, strict=True):
            if arg.name in names or arg.direction != "input" or arg.init or arg.unpacked:
                error(arg, "expected distinct packed function inputs")
            names.add(arg.name)
            n, first, delta = self.dimensions(arg, local)
            actual = self.read(source, scope, live, n).wide(n)
            local[arg.name] = Pin((), Word(actual, arg.signed, first, delta), False)
        n, first, delta = self.dimensions(func.result, scope)

        def has_return(body):
            return any(
                s.kind == "return" or has_return(s.body) or has_return(s.other) for s in body
            )

        def returns(body):
            self.function_steps += 1
            if not body or self.function_steps > 16384:
                error(func, "incomplete or excessive return paths")
            stmt, rest = body[0], body[1:]
            if stmt.kind == "return":
                return self.read(stmt.expr, local, {}, n).wide(n)
            if stmt.kind != "if":
                error(stmt, "pure return functions support only if and return")
            test = self.truth(stmt.expr, local, {})
            if abs(test) == ONE:
                return returns((stmt.body if test == ONE else stmt.other) + rest)
            with self.assuming(test):
                yes = returns(stmt.body + rest)
            with self.assuming(-test):
                no = returns(stmt.other + rest)
            return self.logic.choose(test, yes, no)

        self.calls.add(e.value)
        try:
            if has_return(func.body):
                data = returns(func.body)
            else:
                self.function_steps += 1
                if self.function_steps > 16384:
                    error(func, "function expansion budget exceeded")
                keys = tuple(f"$function.{self.function_steps}.{e.value}[{i}]" for i in range(n))
                result = Word(tuple(self.ref(k) for k in keys), func.result.signed, first, delta)
                local[e.value] = Pin(keys, result)
                assigned = {}
                self.stmts(local, func.body, False, assigned)
                if assigned.keys() != set(keys):
                    error(func, "incomplete function assignment or side effect")
                data = tuple(assigned[k] for k in keys)
            return Word(data, func.result.signed, first, delta)
        finally:
            self.calls.remove(e.value)

    def read(self, e, scope, live, context=0, sign=None):
        op = e.op
        args = e.args
        bank = array_at(e, scope)
        if bank is not None:
            return self._array_read(bank, e, scope, live)
        if op == "lit":
            undefined = unknown(e)
            if undefined is not None:
                if not self.conditions:
                    error(e, "reachable X/Z value")
                # A zero dummy is sound only if no input or old state can
                # reach this exact branch. The linker must prove that first.
                self.limit(ONE, e)
                return undefined
            return literal(e, context)
        if op == "id":
            pin = self.pin(scope, e)
            w = pin.word
            if not live or not pin.names:
                return w
            return Word(
                tuple(live.get(k, v) for k, v in zip(pin.names, w.bits, strict=True)),
                w.signed,
                w.first,
                w.delta,
            )
        n, s = self.natural(e, scope)
        if op == "call":
            if e.value in ("$signed", "$unsigned") and len(args) == 1:
                return Word(self.read(args[0], scope, live).bits, e.value == "$signed")
            if e.value != "$clog2" or len(args) != 1:
                return self.function(e, scope, live)
            val = self.int(args[0], scope)
            if val < 0:
                error(e, "negative $clog2 operand")
            return num(max(0, val - 1).bit_length())
        if op == "concat":
            return Word(tuple(x for a in reversed(args) for x in self.read(a, scope, live).bits))
        if op == "repeat":
            return Word(self.read(args[1], scope, live).bits * self.int(args[0], scope))
        if op in ("[]", ":", "+:", "-:"):
            w = self.read(args[0], scope, live)
            idx = self.read(args[1], scope, live)
            if as_int(idx.bits, idx.signed) is not None:
                return Word(tuple(w.bits[i] for i in self.indices(e, w, scope)))
            if op == ":" or w.first or w.delta != 1 or idx.signed:
                error(e, "dynamic selector must be unsigned with a zero-based descending source")
            last = len(w.bits) - n
            if last < 0:
                error(e, "selected field wider than its source")
            first = 0 if op != "-:" else n - 1
            last += first
            if first:
                test = (
                    ONE
                    if first >= 1 << len(idx.bits)
                    else self.logic.less(idx.bits, const(first, len(idx.bits)))
                )
                self.limit(test, e)
            if last < (1 << len(idx.bits)) - 1:
                test = self.logic.less(const(last, len(idx.bits)), idx.bits)
                self.limit(test, e)
            shift = self.logic.shift((ZERO,) * first + w.bits, idx.bits)
            return Word(shift[:n])
        if op in ("&&", "||"):
            left = self.truth(args[0], scope, live)
            with self.assuming(left if op == "&&" else -left):
                right = self.truth(args[1], scope, live)
            return Word((self.bit("AND" if op == "&&" else "OR", left, right),))
        if op == "!":
            return Word((-self.truth(args[0], scope, live),))
        if len(args) == 1 and op in ("&", "|", "^", "~&", "~|", "~^", "^~"):
            gate = {"&": "AND", "|": "OR", "^": "XOR"}[op.replace("~", "")]
            val = self.logic.fold(gate, self.read(args[0], scope, live).bits)
            return Word((-val if "~" in op else val,))
        compare = op in ("==", "!=", "<", ">", "<=", ">=")
        if compare:
            a, b = (self.natural(q, scope) for q in args)
            n, s = max(a[0], b[0]), a[1] and b[1]
        else:
            n = max(context, n)
            if sign is not None:
                s = s and sign

        def fit(t):
            return self.fit(t, scope, live, n, s)

        if op == "?:":
            test = self.truth(args[0], scope, live)
            if abs(test) == ONE:
                return Word(fit(args[1] if test == ONE else args[2]), s)
            with self.assuming(test):
                yes = fit(args[1])
            with self.assuming(-test):
                no = fit(args[2])
            return Word(self.logic.choose(test, yes, no), s)
        if op == "+" and len(args) == 2:

            def terms(t):
                if t.op == "+" and len(t.args) == 2:
                    for a in t.args:
                        yield from terms(a)
                else:
                    yield fit(t)

            return Word(self.logic.sum_words(list(terms(e))), s)
        a = fit(args[0])
        if len(args) == 1:
            if op == "~":
                return Word(tuple(-v for v in a), s)
            if op == "+":
                return Word(a, s)
            if op == "-":
                return Word(self.logic.add((ZERO,) * n, a, True), s)
            error(e, "unsupported unary operator " + op)
        if op in ("<<", ">>", "<<<", ">>>"):
            return Word(
                self.logic.shift(
                    a, self.read(args[1], scope, live).bits, op.startswith("<"), s and op == ">>>"
                ),
                s,
            )
        b = fit(args[1])
        if op in ("==", "!="):
            x = self.logic.equal(a, b)
            return Word((x if op == "==" else -x,))
        if op in ("<", ">", "<=", ">="):
            if op in (">", "<="):
                a, b = b, a
            x = self.logic.less(a, b, s)
            return Word((-x if "=" in op else x,))
        if op in ("&", "|", "^", "~^", "^~"):
            gate = {"&": "AND", "|": "OR", "^": "XOR"}[op.replace("~", "")]
            inv = -1 if "~" in op else 1
            return Word(tuple(inv * self.bit(gate, x, y) for x, y in zip(a, b, strict=True)), s)
        if op == "-":
            return Word(self.logic.add(a, b, True), s)
        if op == "*":
            return Word(self.logic.multiply(a, b), s)
        if op in ("/", "%"):
            x, y = as_int(a, s), as_int(b, s)
            if y is None or y <= 0:
                error(e, "positive constant divisor required")
            if x is not None:
                q = abs(x) // y * (-1 if x < 0 else 1)
                return num(q if op == "/" else x - y * q, n, s)
            if s or y & (y - 1):
                error(e, "only unsigned power-of-two division supported")
            cut = y.bit_length() - 1
            return Word(resize(a[cut:] if op == "/" else a[:cut], n))
        error(e, "unsupported operator " + op)

    def destinations(self, e, scope):
        bank = array_at(e, scope)
        if bank is not None:
            return self._row(bank, self.int(e.args[1], scope), e).names
        if e.op in ("[]", ":", "+:", "-:") and array_at(e.args[0], scope) is not None:
            base = e.args[0]
            bank = array_at(base, scope)
            pin = self._row(bank, self.int(base.args[1], scope), base)
            return tuple(pin.names[i] for i in self.indices(e, pin.word, scope))
        if e.op == "id":
            pin = self.pin(scope, e)
            if not pin.writable:
                error(e, "cannot drive input or parameter")
            return pin.names
        if e.op == "concat":
            return tuple(
                name for term in reversed(e.args) for name in self.destinations(term, scope)
            )
        if e.op in ("[]", ":", "+:", "-:") and e.args[0].op == "id":
            pins = self.destinations(e.args[0], scope)
            return tuple(pins[i] for i in self.indices(e, self.pin(scope, e.args[0]).word, scope))
        error(e, "unsupported assignment target")

    def drive(self, node, bindings, clocked=False):
        for name, v in bindings.items():
            if name in self.drv or name in self.pending:
                error(node, f"multiple drivers for {name}")
            (self.pending if clocked else self.drv)[name] = v
            self.driver_sites[name] = node

    def pairs(self, scope, lhs, rhs, values):
        targets = self.destinations(lhs, scope)
        if len(targets) != len(set(targets)):
            error(lhs, "duplicate bit in assignment")
        word = self.read(rhs, scope, values, len(targets))
        return dict(zip(targets, word.wide(len(targets)), strict=True))

    def write_mux(self, test, data, hold):
        """Share a single write aperture across all bits of a selected row.

        Fold mux(enable, mux(hit, new, old), old) only when the two hold
        expressions are identical. They can themselves be earlier writes.
        """
        yes, no = self.write_muxes.get(data), self.write_muxes.get(hold)
        if yes and yes[2] == hold:
            test, data = self.bit("AND", test, yes[0]), yes[1]
        elif no and no[2] == data:
            test, data, hold = self.bit("AND", -test, no[0]), no[1], data
        elif yes and no and yes[0] == no[0] and yes[2] == no[2]:
            test, data, hold = yes[0], self.logic.mux(test, yes[1], no[1]), yes[2]
        result = self.logic.mux(test, data, hold)
        if abs(result) > max(abs(test), abs(data), abs(hold)):
            self.write_muxes[result] = (test, data, hold)
        return result

    def assign(self, stmt, scope, frame, clocked):
        bank = array_at(stmt.lhs, scope)
        live = {} if clocked else frame
        if bank is None:
            if clocked and stmt.lhs.op == "[]" and stmt.lhs.args[0].op == "id":
                base, select = stmt.lhs.args
                if not is_static(select, scope):
                    index = self.read(select, scope, {})
                    if as_int(index.bits) is None:
                        self.write_bit(stmt, scope, frame, base, index)
                        return
            bindings = self.pairs(scope, stmt.lhs, stmt.rhs, live)
            if any(name in self.net_bits for name in bindings):
                error(stmt, "wire cannot be a procedural target")
            frame.update(bindings)
            return
        if bank.kind == "wire":
            error(stmt, "a wire array cannot be a procedural target")
        index = self.read(stmt.lhs.args[1], scope, live)
        row = as_int(index.bits, index.signed)
        data = self.read(stmt.rhs, scope, live, bank.width).wide(bank.width)
        if row is not None:
            targets = self._row(bank, row, stmt.lhs).names
            frame.update(zip(targets, data, strict=True))
            return
        if not clocked:
            error(stmt, "dynamic array writes require a positive edge")
        # Nonblocking assignments read the pre-edge source, but select their
        # hold term from the most recent pending write to each destination.
        # A non-matching address, including an out-of-range write, holds Q.
        for match, pin in self._decode_rows(bank, index, stmt.lhs):
            for key, bit in zip(pin.names, data, strict=True):
                frame[key] = self.write_mux(match, bit, frame.get(key, self.ref(key)))

    def write_bit(self, stmt, scope, frame, base, index):
        pin = self.pin(scope, base)
        if not pin.writable or any(name in self.net_bits for name in pin.names):
            error(stmt, "indexed write requires a variable")
        n = len(index.bits)
        self.array_work += len(pin.names) * (n + 1)
        if self.array_work > 262144:
            error(stmt, "logic array decoder budget exceeded")
        (data,) = self.read(stmt.rhs, scope, {}, 1).wide(1)
        self.array_targets.update(pin.names)
        for i, name in enumerate(pin.names):
            label = pin.word.first + i * pin.word.delta
            pattern = const(label, n)
            hit = (
                self.logic.equal(index.bits, pattern)
                if as_int(pattern, index.signed) == label
                else ZERO
            )
            frame[name] = self.write_mux(hit, data, frame.get(name, self.ref(name)))

    def pattern(self, selector, label):
        """A sized binary casez mask. Input values themselves are two-state."""
        match = re.fullmatch(r"(\d+)'[bB]([01zZ?]+)", label.value.replace("_", ""))
        if (
            label.op != "lit"
            or not match
            or int(match[1]) != len(selector)
            or len(match[2]) != len(selector)
        ):
            error(label, "casez requires an exact-width binary pattern")
        return self.bit(
            "AND",
            *(
                value if digit == "1" else -value
                for value, digit in zip(selector, reversed(match[2]), strict=True)
                if digit in "01"
            ),
        )

    def _case_type(self, stmt, scope):
        """Ordinary case operands all participate in one size and signedness."""
        fields = [stmt.expr] + [v for labels, _ in stmt.cases for v in labels]
        shapes = [self.natural(expr, scope) for expr in fields]
        return shapes[0][0], max(w for w, _ in shapes), all(s for _, s in shapes)

    def stmts(self, scope, body, clocked, frame):
        """Unroll guarded writes into parallel D muxes; combine case decodes."""
        for stmt in body:
            kind = stmt.kind
            live = {} if clocked else frame
            if kind == "for":
                for sub, _ in self.iterations(stmt.start, stmt.expr, stmt.step, scope):
                    self.stmts(sub, stmt.body, clocked, frame)
                continue
            if kind in ("=", "<="):
                if (kind == "<=") != clocked:
                    error(stmt, "use nonblocking writes on edges and blocking writes in logic")
                self.assign(stmt, scope, frame, clocked)
                continue
            if kind == "if":
                cond = self.truth(stmt.expr, scope, live)
                if abs(cond) == 1:
                    self.stmts(scope, stmt.body if cond == ONE else stmt.other, clocked, frame)
                    continue
                arms = [(cond, stmt.body)]
                otherwise = stmt.other
                parallel = False
            elif kind in ("case", "casez"):
                arms = []
                otherwise = ()
                has_default = False
                selected = []
                seen = set()
                unique = kind == "case"
                if kind == "casez":
                    selector = self.read(stmt.expr, scope, live).bits
                    selector_width = len(selector)
                else:
                    selector_width, n, signed = self._case_type(stmt, scope)
                    selector = self.fit(stmt.expr, scope, live, n, signed)
                for labels, branch in stmt.cases:
                    if not labels:
                        if has_default:
                            error(stmt, "duplicate case default")
                        otherwise = branch
                        has_default = True
                        continue
                    matches = []
                    for value in labels:
                        if kind == "casez":
                            matches.append(self.pattern(selector, value))
                            continue
                        bits = self.fit(value, scope, live, n, signed)
                        matches.append(self.logic.equal(selector, bits))
                        # Unsized labels are normally 32 bits. Count a label
                        # only when the selector can actually extend to it.
                        pattern = bits[:selector_width]
                        if (
                            as_int(bits) is None
                            or pattern in seen
                            or resize(pattern, n, signed) != bits
                        ):
                            unique = False
                        else:
                            seen.add(pattern)
                    cond = self.bit("OR", *matches)
                    arms.append((cond, branch))
                    selected.append(cond)
                if not clocked and unique and not has_default and len(seen) == 1 << selector_width:
                    # All 2**width binary values are covered. No hold path.
                    _, otherwise = arms.pop()
                    selected.pop()
                parallel = unique and self.style == "parallel"
            else:
                error(stmt, "unsupported procedural statement " + kind)
            branches = []
            # A case arm is reached only when all earlier tests failed.
            # Keep that prefix on one stack without copying the whole table.
            with self.assuming():
                for condition, statements in [*arms, (ONE, otherwise)]:
                    local = frame.copy()
                    with self.assuming(condition):
                        self.stmts(scope, statements, clocked, local)
                    branches.append((condition, local))
                    self.conditions.append(-condition)
            keys = dict.fromkeys(k for _, values in branches for k in values)
            for k in keys:
                default = branches[-1][1].get(k, self.ref(k))
                if parallel:
                    # Mutually exclusive constants allow one shared decoder.
                    groups = {}
                    for cond, loc in branches[:-1]:
                        val = loc.get(k, self.ref(k))
                        groups.setdefault(val, []).append(cond)
                    if len(groups) == 1 and default in groups:
                        result = default
                    else:
                        fallback = -self.bit("OR", *selected)
                        groups.setdefault(default, []).append(fallback)
                        result = self.bit(
                            "OR",
                            *(
                                self.bit("AND", val, self.bit("OR", *terms))
                                for val, terms in groups.items()
                            ),
                        )
                else:
                    result = default
                    choose = (
                        self.write_mux if clocked and k in self.array_targets else self.logic.mux
                    )
                    for cond, loc in reversed(branches[:-1]):
                        result = choose(cond, loc.get(k, self.ref(k)), result)
                frame[k] = result

    def iterations(self, start, condition, step, scope):
        local = scope.copy()
        name = start.lhs.value
        count = self.constant(start.rhs, scope)
        while True:
            local[name] = Pin((), num(count), False)
            if self.constant(condition, local) == 0:
                break
            self.unrolled += 1
            if self.unrolled > self.max_unroll:
                error(start, "static loop exceeds max_unroll")
            yield local.copy(), count
            count = self.constant(step.rhs, local)

    def primitive(self, obj, scope):
        op = obj.module
        if (
            obj.parameters
            or len(obj.ports) < 2
            or any(name or expr is None for name, expr in obj.ports)
        ):
            error(obj, "expected a positional single-output primitive")
        target = self.destinations(obj.ports[0][1], scope)
        values = [self.read(expr, scope, {}) for _, expr in obj.ports[1:]]
        if len(target) != 1 or any(len(w.bits) != 1 for w in values):
            error(obj, "scalar gates only")
        bits = [w.bits[0] for w in values]
        if op in ("buf", "not"):
            if len(bits) != 1:
                error(obj, "single input expected")
            bit = bits[0]
        else:
            kind = {"nand": "AND", "nor": "OR", "xnor": "XOR"}.get(op, op.upper())
            bit = self.logic.fold(kind, bits)
        self.drive(obj, {target[0]: -bit if op in ("nand", "nor", "xnor", "not") else bit})

    def check_events(self, obj, scope, frame):
        listed = set()
        for name in obj.sensitivity:
            pin = scope.get(name)
            if not isinstance(pin, Pin) or not pin.names:
                error(obj, "expected packed signal names in the sensitivity list")
            listed.update(pin.names)
        pending = list(frame.values())
        seen = set()
        while pending:
            idx = abs(pending.pop())
            if idx in seen:
                continue
            seen.add(idx)
            op, args = self.raw.nodes[idx]
            if op == "REF":
                if args[0] not in listed:
                    error(obj, f"missing sensitivity to {args[0]}")
            else:
                pending.extend(args)

    def initialize(self, scope, lhs, rhs):
        # A preset specifies the parked state. It is not another driver on D.
        if not is_static(rhs, scope):
            error(rhs, "initial register value must be constant")
        for name, bit in self.pairs(scope, lhs, rhs, {}).items():
            decl = self.declaration_sites[name]
            if decl.kind not in ("logic", "reg") or name in self.array_targets:
                error(lhs, "initial values require packed reg or logic variables")
            if name in self.initial:
                error(lhs, f"duplicate initial assignment to {name}")
            if bit not in (-ONE, ONE):
                error(rhs, "initial register value must be binary")
            self.initial[name] = int(bit == ONE)

    def initial_block(self, scope, statements):
        for stmt in statements:
            if stmt.kind == "if":
                branch = stmt.body if self.constant(stmt.expr, scope) else stmt.other
                self.initial_block(scope, branch)
            elif stmt.kind == "=":
                self.initialize(scope, stmt.lhs, stmt.rhs)
            else:
                error(stmt, "only static blocking register assignments in initial blocks")

    def items(self, items, scope, path):
        local = set()
        for obj in items:
            if isinstance(obj, (sv.Decl, sv.Function)):
                name = obj.name if isinstance(obj, sv.Decl) else obj.result.name
                if name in local:
                    error(obj, f"duplicate declaration {name}")
                local.add(name)
                if isinstance(obj, sv.Function):
                    scope[name] = obj
                else:
                    self.declare(obj, scope, path)
        for obj in items:
            if isinstance(obj, sv.Decl):
                if obj.kind not in ("parameter", "localparam", "genvar") and obj.init is not None:
                    lhs = sv.Expr("id", value=obj.name, where=obj.where)
                    if obj.kind == "wire":
                        self.drive(obj, self.pairs(scope, lhs, obj.init, {}))
                    else:
                        self.initialize(scope, lhs, obj.init)
            elif isinstance(obj, sv.Function):
                continue
            elif isinstance(obj, sv.Assign):
                self.drive(obj, self.pairs(scope, obj.lhs, obj.rhs, {}))
            elif isinstance(obj, sv.Generate):
                block = obj.yes if self.constant(obj.condition, scope) else obj.no
                self.items(
                    block.items, scope.copy(), path + (block.name + "." if block.name else "")
                )
            elif isinstance(obj, sv.GenerateFor):
                if not obj.body.name:
                    error(obj, "generate loops need a named block")
                for context, index in self.iterations(obj.start, obj.condition, obj.step, scope):
                    self.items(obj.body.items, context, f"{path}{obj.body.name}[{index}].")
            elif isinstance(obj, sv.Instance):
                if obj.module in ("buf", "not", "and", "nand", "or", "nor", "xor", "xnor"):
                    self.primitive(obj, scope)
                else:
                    self.instance(obj, scope, path)
            elif isinstance(obj, sv.Process):
                if obj.kind == "initial":
                    self.initial_block(scope, obj.body)
                    continue
                if obj.event not in ("posedge", "*", "explicit") or (
                    obj.kind == "always_ff" and obj.event != "posedge"
                ):
                    error(obj, "expected one rising edge or combinational process")
                clocked = obj.event == "posedge"
                if clocked:
                    if obj.clock.op != "id":
                        error(obj, "clock must be a wire")
                    clock = self.read(obj.clock, scope, {})
                    if len(clock.bits) != 1:
                        error(obj, "clock must be scalar")
                    self.clocks.add(clock.bits[0])
                values = {}
                self.stmts(scope, obj.body, clocked, values)
                if obj.sensitivity:
                    self.check_events(obj, scope, values)
                self.drive(obj, values, clocked)
            else:
                error(obj, "unsupported module item " + type(obj).__name__)

    def instance(self, obj, parent, path):
        if obj.module not in self.modules:
            error(obj, "unknown module " + obj.module)
        module = self.modules[obj.module]
        params = mapping(obj.parameters, module.parameters, obj)
        if any(v is None or not is_static(v, parent) for v in params.values()):
            error(obj, "expected static instance parameters")
        values = {k: self.read(v, parent, {}) for k, v in params.items() if v is not None}
        child = self.module(module, values, path + obj.name + ".")
        pins = mapping(obj.ports, module.ports, obj)
        for port in module.ports:
            actual = pins.get(port.name)
            if actual is None:
                if port.direction == "input":
                    error(obj, "missing input connection " + port.name)
                continue
            sym = child[port.name]
            if port.direction == "input":
                word = self.read(actual, parent, {}, len(sym.names))
                self.drive(obj, dict(zip(sym.names, word.wide(len(sym.names)), strict=True)))
            else:
                targets = self.destinations(actual, parent)
                self.drive(obj, dict(zip(targets, sym.word.wide(len(targets)), strict=True)))

    def module(self, m, values, path):
        if self.depth >= 64 or len(self.instances) >= 10000:
            error(m, "excessive module expansion")
        self.depth += 1
        self.instances.append(self.top + ("." + path[:-1] if path else ""))
        scope = {}
        if set(values) - {x.name for x in m.parameters if x.kind == "parameter"}:
            error(m, "unknown top parameter")
        for param in m.parameters:
            self.declare(param, scope, path, values.get(param.name))
        for port in m.ports:
            if port.direction not in ("input", "output"):
                error(port, "only input and output ports supported")
            if port.name in scope:
                error(port, "duplicate port")
            self.declare(port, scope, path)
            if port.init is not None:
                lhs = sv.Expr("id", value=port.name, where=port.where)
                self.initialize(scope, lhs, port.init)
            if not path:
                names = scope[port.name].names
                is_input = port.direction == "input"
                self.ports[port.name] = ("In" if is_input else "Out", list(names))
                for k in names:
                    (self.inputs if is_input else self.outputs)[k] = self.ref(k)
        self.items(m.items, scope, path)
        self.depth -= 1
        return scope

    def link(self):
        for name in self.initial:
            if name not in self.pending:
                error(self.declaration_sites[name], f"initialized bit {name} needs a clocked driver")
        g = Graph()
        g.adder = self.logic.adder
        g.instances = self.instances
        g.ports = self.ports
        # Editor navigation is separate from the proof DAG. A continuous or
        # procedural driver is more useful than a port declaration for Q/D.
        g.source_sites = {
            k: getattr(self.driver_sites.get(k, decl), "where", "")
            for k, decl in self.declaration_sites.items()
        }
        clocks = set()
        for v in self.clocks:
            visited = set()
            while v > 0 and v not in visited:
                visited.add(v)
                op, args = self.raw.nodes[v]
                if op != "REF":
                    break
                name = args[0]
                if name in self.inputs:
                    clocks.add(name)
                    break
                v = self.drv.get(name, 0)
            if not v or op != "REF" or name not in self.inputs:
                raise ValueError("generated or gated clock")
        if len(clocks) > 1:
            raise ValueError("multiple clock domains")
        g.clock = next(iter(clocks), None)
        resolved = {ONE: ONE}
        for k, v in self.inputs.items():
            if k != g.clock:
                resolved[v] = g.inputs[k] = g.make("IN", k)
        for k in self.pending:
            resolved[self.ref(k)] = g.state_bits[k] = g.make("IN", k)

        def pin(v):
            return resolved[abs(v)] * (1 if v > 0 else -1)

        def resolve(root):
            stack = [(abs(root), False)]
            visiting = set()
            while stack:
                i, finish = stack.pop()
                if i in resolved:
                    continue
                op, args = self.raw.nodes[i]
                if op == "REF":
                    key = args[0]
                    if key == g.clock:
                        raise ValueError("clock used as data")
                    if key not in self.drv:
                        error(self.declaration_sites.get(key), "undriven bit " + key)
                    args = (self.drv[key],)
                if finish:
                    visiting.remove(i)
                    resolved[i] = (
                        pin(args[0]) if op == "REF" else g.make(op, *(pin(a) for a in args))
                    )
                else:
                    if i in visiting:
                        site = self.driver_sites.get(key) if op == "REF" else None
                        error(site, "combinational loop or incomplete assignment")
                    visiting.add(i)
                    stack.append((i, True))
                    stack.extend((abs(a), False) for a in args if abs(a) not in resolved)
            return pin(root)

        g.outputs = {k: resolve(v) for k, v in self.outputs.items()}
        g.next_bits = {k: resolve(v) for k, v in self.pending.items()}
        g.net_names = {k: resolved[v] for k, v in self.refs.items() if v in resolved}
        g.guard_proofs = []
        if self.limits:
            from ..redproof import guards

            results = guards(g.nodes, [resolve(test) for test, _ in self.limits])
            for (_, obj), result in zip(self.limits, results, strict=True):
                if result != "unsat":
                    if obj.op == "lit":
                        error(obj, "reachable X/Z value or inconclusive guard")
                    error(obj, "dynamic index is out of range or its guard is inconclusive")
                reason = "unreachable X/Z" if obj.op == "lit" else "dynamic access"
                g.guard_proofs.append(dict(check=reason, result=result, expr=obj.op))
        if not g.outputs:
            raise ValueError("no primary outputs")
        g = trim(g)
        g.initial_state = {k: bit for k, bit in self.initial.items() if k in g.state_bits}
        return g


def elaborate(
    path,
    top,
    *,
    adder="auto",
    parameters=None,
    include_dirs=(),
    defines=(),
    max_unroll=4096,
    case_style="priority",
):
    from pathlib import Path

    files = [path] if isinstance(path, (str, Path)) else list(path)
    if type(max_unroll) is not int or max_unroll < 1:
        raise ValueError("invalid loop budget")
    modules = sv.parse_modules(files, include_dirs=include_dirs, defines=defines)
    if top not in modules:
        raise ValueError(f"unknown top module {top}")
    synthesis = Synthesis(modules, top, adder, case_style, max_unroll)
    values = {}
    for key, raw in (parameters or {}).items():
        value = int(raw)
        signed_bits = (value if value >= 0 else ~value).bit_length() + 1
        values[key] = num(value, width(max(32, signed_bits), modules[top]))
    synthesis.module(modules[top], values, "")
    return synthesis.link()
