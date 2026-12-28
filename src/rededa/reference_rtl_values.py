"""Independent expression sizing and symbolic word evaluation for native RTL."""

from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache

from .reference_rtl_bits import Word, bits, number, resize

_LOGICAL = {"==", "!=", "<", "<=", ">", ">=", "&&", "||"}
_SHIFTS = {"<<", ">>", "<<<", ">>>"}
_GATES = {"&": "AND", "|": "OR", "^": "XOR", "~^": "XOR", "^~": "XOR"}
_REDUCE = {**_GATES, "~&": "AND", "~|": "OR"}
_BASED = re.compile(r"(\d*)'(s?)([bodh])([0-9a-fxz?]+)")


@dataclass(frozen=True, slots=True)
class Shape:
    """A packed integral type. The rightmost element always has significance zero."""

    left: int
    right: int = 0
    signed: bool = False

    def __post_init__(self):
        if self.width > 65536:
            raise ValueError("native reference word exceeds 65536 bits")

    @property
    def width(self):
        return abs(self.left - self.right) + 1

    def indices(self):
        step = 1 if self.left >= self.right else -1
        return range(self.right, self.left + step, step)

    def offset(self, label):
        if label not in self.indices():
            raise ValueError(f"select {label} outside [{self.left}:{self.right}]")
        return abs(label - self.right)


def shape(width, signed=False):
    if width < 1:
        raise ValueError("expected a positive reference width")
    return Shape(width - 1, signed=signed)


@lru_cache(maxsize=1024)
def literal(raw: str) -> tuple[Shape, Word]:
    """Parse Verilog constants with signedness preserved and no implicit X-to-zero."""
    if raw.startswith('"'):
        if "\\" in raw or not raw[1:-1].isascii() or len(raw) <= 2:
            raise ValueError("unsupported native string literal")
        data = raw[1:-1].encode("ascii")
        t = shape(8 * len(data))
        return t, bits(int.from_bytes(data, "big"), t.width)
    value = raw.lower().replace("_", "")
    if value in ("'0", "'1"):
        return shape(1), (value[1],)
    if value in ("'x", "'z"):
        return shape(1), (value[1],)
    if re.fullmatch(r"-?\d+", value):
        v = int(value)
        # Unsized decimal constants are signed and at least 32 bits wide.
        width = max(32, (v if v >= 0 else ~v).bit_length() + 1)
        t = shape(width, True)
        return t, bits(v, width)
    match = _BASED.fullmatch(value)
    if match and match[1] and match[3] == "b" and set(match[4]) <= {"x", "z", "?"}:
        t = shape(int(match[1]), bool(match[2]))
        return t, ("x",) * t.width
    if not match or any(d in match[4] for d in "xz?"):
        raise ValueError(f"unsupported or unknown native RTL literal {raw!r} (X/Z)")
    size, sign, base, digits = match.groups()
    radix = {"b": 2, "o": 8, "d": 10, "h": 16}[base]
    v = int(digits, radix)
    t = shape(int(size) if size else max(32, v.bit_length()), bool(sign))
    return t, bits(v, t.width)


@dataclass(slots=True)
class Signal:
    dtype: Shape
    pins: Word
    constant: bool = False
    addresses: Shape | None = None
    rows: dict[int, Word] | None = None


class Values:
    """Compute the natural type first. Propagate context only across sized operators."""

    @contextmanager
    def when(self, *conditions):
        start = len(self.design.conditions)
        self.design.conditions.extend(conditions)
        try:
            yield
        finally:
            del self.design.conditions[start:]

    def lookup(self, expr):
        if expr.op != "id" or expr.value not in self.symbols:
            raise ValueError(f"{expr.where}: undeclared reference name {expr.value!r}")
        return self.symbols[expr.value]

    def constant(self, expr):
        self.check_constant(expr)
        value = number(self.value(expr, {}), self.dtype(expr).signed)
        if value is None:
            raise ValueError(f"{expr.where}: expected a static integer")
        return value

    def check_constant(self, expr):
        """A canceled data term cannot turn a runtime signal into a parameter."""
        if expr.op == "id" and not self.lookup(expr).constant:
            raise ValueError(f"{expr.where}: expected a static integer")
        for arg in expr.args:
            self.check_constant(arg)

    def span(self, bounds, signed=False):
        if bounds is None:
            return shape(1, signed)
        return Shape(*(self.constant(v) for v in bounds), signed)

    def dtype(self, expr):
        if expr not in self.types:
            self.types[expr] = self._dtype(expr)
        return self.types[expr]

    def _dtype(self, expr):
        op, args = expr.op, expr.args
        if op == "lit":
            return literal(expr.value)[0]
        if op == "id":
            return self.lookup(expr).dtype
        if op == "call":
            if expr.value == "$clog2":
                return shape(32, True)
            if expr.value in ("$signed", "$unsigned") and len(args) == 1:
                return shape(self.dtype(args[0]).width, expr.value == "$signed")
            if expr.value not in self.functions:
                raise ValueError(f"{expr.where}: unsupported reference call {expr.value}")
            result = self.functions[expr.value].result
            return self.span(result.packed, result.signed)
        if op == "[]":
            if args[0].op == "id":
                symbol = self.lookup(args[0])
                if symbol.addresses is not None:
                    return symbol.dtype
            return shape(1)
        if op == ":":
            return shape(abs(self.constant(args[1]) - self.constant(args[2])) + 1)
        if op in ("+:", "-:"):
            return shape(self.constant(args[2]))
        if op == "concat":
            return shape(sum(self.dtype(item).width for item in args))
        if op == "repeat":
            return shape(self.constant(args[0]) * self.dtype(args[1]).width)
        if op in _LOGICAL or len(args) == 1 and (op == "!" or op in _REDUCE):
            return shape(1)
        if len(args) == 1 or op in _SHIFTS:
            data = self.dtype(args[0])
            return shape(data.width, data.signed)
        if op in _GATES or op in ("+", "-", "*", "/", "%", "?:"):
            x, y = (self.dtype(part) for part in args[-2:])
            return shape(max(x.width, y.width), x.signed and y.signed)
        raise ValueError(f"{expr.where}: unsupported native reference operator {op!r}")

    @staticmethod
    def read(pins, env):
        result = tuple(env.get(k, k) for k in pins)
        if None in result:
            raise ValueError("read of partially assigned combinational value")
        return result

    def truth(self, expr, env):
        return self.net.fold("OR", self.value(expr, env))

    def value(self, expr, env, width=None, signed=None):
        declared = self.dtype(expr)
        effective_width = max(declared.width, width or 0)
        use_sign = declared.signed and signed is not False
        value = self._value(expr, env, effective_width, use_sign)
        return resize(
            value,
            declared.width if width is None else width,
            use_sign or (expr.op == "lit" and expr.value == "'1"),
        )

    def _value(self, expr, env, width, signed):
        op, args = expr.op, expr.args
        if op == "lit":
            data = literal(expr.value)[1]
            if data[0] in ("x", "z"):
                if not self.design.conditions or self.design.shape_only:
                    raise ValueError("reachable native RTL X/Z value")
                self.net.unknown_checks[tuple(self.design.conditions)] = expr.where
            return data
        if op == "id":
            signal = self.lookup(expr)
            if signal.addresses is not None:
                raise ValueError("an unpacked memory requires an address")
            return self.read(signal.pins, env)
        if op == "call":
            if expr.value == "$clog2" and len(args) == 1:
                n = self.constant(args[0])
                if n < 0:
                    raise ValueError("negative $clog2 argument")
                return bits(max(0, n - 1).bit_length(), 32)
            if expr.value in ("$signed", "$unsigned") and len(args) == 1:
                return self.value(args[0], env)
            return self.function(expr, env)
        if op == "concat":
            return tuple(x for part in reversed(args) for x in self.value(part, env))
        if op == "repeat":
            return self.value(args[1], env) * self.constant(args[0])
        if op in (":", "+:", "-:", "[]"):
            return self.selection(expr, env)
        if op == "?:":
            test = self.truth(args[0], env)
            if test in ("0", "1"):
                return self.value(args[1 if test == "1" else 2], env, width, signed)
            with self.when((test, True)):
                yes = self.value(args[1], env, width, signed)
            with self.when((test, False)):
                no = self.value(args[2], env, width, signed)
            return self.net.select(test, yes, no)
        if len(args) == 1:
            if op in _REDUCE or op == "!":
                if op == "!":
                    return (self.net.inv(self.truth(args[0], env)),)
                result = self.net.fold(_REDUCE[op], self.value(args[0], env))
                return (self.net.inv(result) if "~" in op else result,)
            value = self.value(args[0], env, width, signed)
            if op == "+":
                return value
            if op == "-":
                return self.net.add(bits(0, width), value, subtract=True)
            if op == "~":
                return tuple(self.net.inv(k) for k in value)
            raise ValueError(f"unsupported native unary operator {op}")
        x, y = args
        if op in ("&&", "||"):
            left = self.truth(x, env)
            with self.when((left, op == "&&")):
                right = self.truth(y, env)
            return (self.net.binary(_GATES[op[0]], left, right),)
        if op in _SHIFTS:
            return self.net.shift(
                self.value(x, env, width, signed),
                self.value(y, env),
                op.startswith(">"),
                signed and op == ">>>",
            )
        if op in _LOGICAL:
            a, b = self.dtype(x), self.dtype(y)
            width, signed = max(a.width, b.width), a.signed and b.signed
        return self.operation(
            op, self.value(x, env, width, signed), self.value(y, env, width, signed), signed
        )

    def operation(self, op, a, b, signed):
        n = self.net
        if op in _GATES:
            out = tuple(n.binary(_GATES[op], x, y) for x, y in zip(a, b, strict=True))
            return tuple(n.inv(k) for k in out) if "~" in op else out
        if op in ("==", "!="):
            same = n.equal(a, b)
            return (same if op == "==" else n.inv(same),)
        if op in ("<", ">", ">=", "<="):
            if op in (">", "<="):
                a, b = b, a
            lower = n.less(a, b, signed)
            return (n.inv(lower) if "=" in op else lower,)
        if op in ("+", "-"):
            return n.add(a, b, subtract=op == "-")
        if op == "*":
            return n.multiply(a, b)
        if op in ("/", "%"):
            divisor = number(b, signed)
            if not divisor:
                raise ValueError("native reference division needs a nonzero constant divisor")
            if signed:
                dividend = number(a, True)
                if dividend is None:
                    raise ValueError("signed reference division is restricted to constants")
                q = abs(dividend) // abs(divisor)
                if (dividend < 0) != (divisor < 0):
                    q = -q
                return bits(q if op == "/" else dividend - q * divisor, len(a))
            quotient, remainder = n.divmod_constant(a, divisor)
            return quotient if op == "/" else remainder
        raise ValueError(f"unsupported reference operation {op!r}")

    def _select_integer(self, expr, env):
        return number(self.value(expr, env), self.dtype(expr).signed)

    def _pattern(self, expr, addr, label):
        pattern = bits(label, len(addr))
        if number(pattern, self.dtype(expr).signed) != label:
            return "0"
        return self.net.equal(addr, pattern)

    def span_offsets(self, expr, env):
        base, start, *rest = expr.args
        t = self.dtype(base)
        left = self._select_integer(start, env)
        if left is None:
            raise ValueError("native reference expected a static select")
        if expr.op == "[]":
            offset = t.offset(left)
            return offset, offset + 1
        size = self.dtype(expr).width
        if expr.op == ":":
            right = self.constant(rest[0])
            high, low = t.offset(left), t.offset(right)
            if high < low:
                raise ValueError("reversed reference part-select direction")
        else:
            right = left + (size - 1 if expr.op == "+:" else 1 - size)
            low, high = sorted((t.offset(left), t.offset(right)))
        return low, high + 1

    def selection(self, expr, env):
        base, start, *_ = expr.args
        signal = self.lookup(base) if base.op == "id" else None
        array = signal is not None and signal.addresses is not None
        addr = self.value(start, env)
        index = number(addr, self.dtype(start).signed)
        if array:
            if expr.op != "[]":
                raise ValueError("only single-word memory reads are supported")
            if index is not None:
                signal.addresses.offset(index)
                return self.read(signal.rows[index], env)
            result = ("x",) * signal.dtype.width
            for label, row in signal.rows.items():
                guard = self._pattern(start, addr, label)
                result = self.net.select(guard, self.read(row, env), result)
            return result
        source = self.value(base, env)
        if index is not None:
            low, high = self.span_offsets(expr, env)
            return source[low:high]
        if expr.op == ":":
            raise ValueError("native reference requires a fixed-width slice")
        size = self.dtype(expr).width
        t = self.dtype(base)
        if (t.width + size) * size > 262144:
            raise ValueError("native indexed part-select exceeds reference budget")
        result = ("x",) * size
        for low in range(min(t.left, t.right) - size + 1, max(t.left, t.right) + 1):
            label = low + size - 1 if expr.op == "-:" else low
            guard = self._pattern(start, addr, label)
            if guard == "0":
                continue
            span = range(low, low + size)
            if t.left < t.right:
                span = reversed(span)
            selected = tuple(source[t.offset(i)] if i in t.indices() else "x" for i in span)
            result = self.net.select(guard, selected, result)
        return result
