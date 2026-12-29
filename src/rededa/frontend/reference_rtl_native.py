"""Source-only, standard-library reference elaboration for redstone signoff.

The syntax tree is immutable. This interpreter creates its own module scopes,
widths, procedural frames, state cuts and hierarchical alias equations. No
mapping or physical state data can enter this interface.
"""

from __future__ import annotations

import re
from pathlib import Path

from .reference_rtl_bits import Equations, bits, number, resize
from .reference_rtl_parse import (
    Assign,
    Decl,
    Expr,
    Function,
    Generate,
    GenerateFor,
    Instance,
    Process,
    parse_modules,
)
from .reference_rtl_values import Shape, Signal, Values, shape

_PRIMITIVES = {"and", "nand", "or", "nor", "xor", "xnor", "buf", "not"}


def _pairs(items, names):
    if not items:
        return {}
    if not items[0][0]:
        if len(items) > len(names):
            raise ValueError("too many positional arguments")
        return {name: value for name, (_, value) in zip(names, items)}
    args = dict(items)
    unknown = args.keys() - set(names)
    if unknown:
        raise ValueError(f"unknown named connections {sorted(unknown)!r}")
    return args


def _top_overrides(parameters):
    if not parameters:
        return {}
    if isinstance(parameters, str):
        parameters = [parameters]
    if not isinstance(parameters, dict):
        parameters = dict(item.split("=", 1) for item in parameters)
    result = {}
    for name, raw in parameters.items():
        if not re.fullmatch(r"-?[0-9]+", str(raw)):
            raise ValueError(f"expected an integer parameter {name!r}")
        result[name] = Expr("lit", value=str(raw))
    return result


class _Design:
    def __init__(self, modules, shape_only):
        self.modules = modules
        self.shape_only = shape_only
        self.net = Equations()
        self.presets = {}
        self.stack = []
        self.calls = set()
        self.instances = 0
        self.unroll = 0
        self.storage = 0
        self.sequential = False
        self.conditions = []
        self.ports = []
        self.where = ""

    def compile(self, top, parameters):
        if top not in self.modules:
            raise ValueError(f"missing native reference top {top!r}")
        root = _Scope(self, "")
        try:
            root.module(self.modules[top], _top_overrides(parameters), root)
        except ValueError as exc:
            raise ValueError(f"{self.where}: {exc}") from exc
        if self.shape_only:
            return self.ports, self.storage, self.sequential
        if self.presets.keys() - self.net.flops.keys():
            raise ValueError("native reference initialization requires clocked registers")
        module = self.net.encode()
        presets = {
            self.net.labels[pin]: bit
            for pin, bit in self.presets.items()
            if self.net.labels[pin] in module["netnames"]
        }
        if presets:
            module["minechip_initial"] = presets
        return module


class _Scope(Values):
    def __init__(self, design, path, outer=None):
        self.design = design
        self.net = design.net
        self.path = path
        self.symbols = {} if outer is None else dict(outer.symbols)
        self.functions = {} if outer is None else dict(outer.functions)
        self.kinds = {} if outer is None else dict(outer.kinds)
        self.local = set()
        self.types = {}

    def define(self, name, signal, kind):
        if name in self.local:
            raise ValueError(f"multiple declarations of {self.path}{name}")
        self.local.add(name)
        self.symbols[name] = signal
        self.kinds[name] = kind

    def module(self, module, overrides, parent):
        design = self.design
        design.where = module.where
        design.instances += 1
        if module.name in design.stack or len(design.stack) >= 64 or design.instances > 4096:
            raise ValueError(f"recursive or over-budget instance {module.name}")
        design.stack.append(module.name)
        permitted = {p.name for p in module.parameters if p.kind == "parameter"}
        if overrides.keys() - permitted:
            raise ValueError(
                f"unknown parameter for {module.name}: {sorted(overrides.keys() - permitted)}"
            )
        for param in module.parameters:
            if param.name in overrides:
                self.parameter(param, parent, overrides[param.name])
            else:
                self.parameter(param, self, param.init)
        for port in module.ports:
            design.where = port.where
            if port.direction not in ("input", "output") or port.unpacked:
                raise ValueError(f"unsupported native port {port.name}")
            signal = self.declare(port)
            self.kinds[port.name] = "input" if port.direction == "input" else port.kind
            if port.init and not design.shape_only:
                self.preset(Expr("id", value=port.name), port.init)
            if not self.path:
                t = signal.dtype
                design.ports.append((port.direction, t.width))
                self.net.ports[port.name] = dict(
                    direction=port.direction,
                    offset=min(t.left, t.right),
                    upto=int(t.left < t.right),
                    bits=list(signal.pins),
                )
                if port.direction == "input":
                    self.net.inputs.update(signal.pins)
        self.items(module.items)
        design.stack.pop()

    def parameter(self, decl, source, expr):
        if expr is None:
            raise ValueError(f"missing native parameter value for {decl.name}")
        source.check_constant(expr)
        t = self.span(decl.packed, decl.signed) if decl.packed else source.dtype(expr)
        if decl.signed and not t.signed:
            t = Shape(t.left, t.right, True)
        value = source.value(expr, {}, t.width)
        if number(value) is None:
            raise ValueError(f"parameter {decl.name} is not constant")
        self.define(decl.name, Signal(t, value, True), decl.kind)

    def pins(self, name, dtype):
        if self.design.shape_only:
            return ("x",)
        if dtype.width == 1:
            return (self.net.wire(self.path + name),)
        return tuple(self.net.wire(f"{self.path}{name}[{j}]") for j in dtype.indices())

    def declare(self, decl):
        t = self.span(decl.packed, decl.signed)
        if decl.unpacked:
            addresses = self.span(decl.unpacked)
            self.design.storage += t.width * addresses.width
            rows = {}
            if not self.design.shape_only:
                if self.design.storage > 65536:
                    raise ValueError("native RTL memory bit budget exceeded")
                rows = {j: self.pins(f"{decl.name}[{j}]", t) for j in addresses.indices()}
            signal = Signal(t, (), addresses=addresses, rows=rows)
        else:
            signal = Signal(t, self.pins(decl.name, t))
        self.define(decl.name, signal, decl.kind)
        return signal

    def drive(self, pins, value, clock=None):
        for dest, bit in zip(pins, value, strict=True):
            self.net.drive(dest, bit, clock)

    def items(self, items):
        for item in items:
            self.design.where = item.where
            if isinstance(item, Decl):
                if item.kind in ("parameter", "localparam"):
                    self.parameter(item, self, item.init)
                elif item.kind != "genvar":
                    self.declare(item)
            elif isinstance(item, Function):
                if item.result.name in self.local:
                    raise ValueError("native function name is already in use")
                self.local.add(item.result.name)
                self.functions[item.result.name] = item
        block_index = 0
        for item in items:
            self.design.where = item.where
            if isinstance(item, (Generate, GenerateFor)):
                block_index += 1
                if isinstance(item, Generate):
                    body = item.yes if self.constant(item.condition) else item.no
                    if (
                        not body.name
                        and len(body.items) == 1
                        and isinstance(body.items[0], Generate)
                    ):
                        # An else-if chain has one generate scope. An implicit
                        # branch around another if must not rename named states.
                        self.items(body.items)
                    elif body.items:
                        label = body.name or f"genblk{block_index}"
                        _Scope(self.design, self.path + label + ".", self).items(body.items)
                else:
                    for scope, i in self.iterate(item.start, item.condition, item.step):
                        label = item.body.name or f"genblk{block_index}"
                        scope.path = f"{self.path}{label}[{i}]."
                        scope.items(item.body.items)
                continue
            if isinstance(item, Instance):
                self.instance(item)
            elif isinstance(item, Process):
                if self.design.shape_only:
                    self.design.sequential |= item.event in ("posedge", "negedge")
                else:
                    self.process(item)
            elif isinstance(item, Assign) and not self.design.shape_only:
                dest = self.targets(item.lhs)
                self.drive(dest, self.value(item.rhs, {}, len(dest)))
            elif (
                isinstance(item, Decl)
                and item.init
                and item.kind not in ("parameter", "localparam")
            ):
                if item.unpacked:
                    raise ValueError("unpacked array initialization is unsupported")
                if not self.design.shape_only:
                    if item.kind == "wire":
                        dest = self.symbols[item.name].pins
                        self.drive(dest, self.value(item.init, {}, len(dest)))
                    else:
                        self.preset(Expr("id", value=item.name), item.init)

    def instance(self, item):
        if item.module in _PRIMITIVES:
            if not self.design.shape_only:
                self.primitive(item)
            return
        if item.module not in self.design.modules:
            raise ValueError(f"missing RTL definition for {item.module}")
        if item.name in self.local:
            raise ValueError(f"repeated module or signal {item.name}")
        self.local.add(item.name)
        module = self.design.modules[item.module]
        params = _pairs(
            item.parameters, [p.name for p in module.parameters if p.kind == "parameter"]
        )
        ports = _pairs(item.ports, [port.name for port in module.ports])
        child = _Scope(self.design, self.path + item.name + ".")
        child.module(module, params, self)
        if self.design.shape_only:
            return
        for port in module.ports:
            expr = ports.get(port.name)
            if expr is None:
                continue
            self.design.where = expr.where
            signal = child.symbols[port.name]
            if port.direction == "input":
                self.drive(signal.pins, self.value(expr, {}, signal.dtype.width))
            else:
                output = self.targets(expr)
                self.drive(output, resize(signal.pins, len(output), signal.dtype.signed))

    def primitive(self, item):
        if item.parameters or any(name or expr is None for name, expr in item.ports):
            raise ValueError("primitive gates require plain positional connections")
        args = [expr for _, expr in item.ports]
        kind = item.module
        if len(args) < 2 or (kind in ("buf", "not") and len(args) != 2):
            raise ValueError(f"invalid primitive gate {kind}")
        dest = self.targets(args[0])
        if len(dest) != 1 or any(self.dtype(x).width != 1 for x in args[1:]):
            raise ValueError("native primitive gates require scalar connections")
        operands = [self.value(x, {})[0] for x in args[1:]]
        if kind in ("buf", "not"):
            result = operands[0]
        else:
            op = {"and": "AND", "nand": "AND", "or": "OR", "nor": "OR", "xor": "XOR", "xnor": "XOR"}
            result = self.net.fold(op[kind], operands)
        if kind in ("not", "nor", "nand", "xnor"):
            result = self.net.inv(result)
        self.drive(dest, (result,))

    def targets(self, expr, procedural=False):
        if expr.op == "id":
            signal = self.lookup(expr)
            kind = self.kinds[expr.value]
            if signal.constant or kind == "input" or signal.addresses is not None:
                raise ValueError(f"invalid assignment to {expr.value!r}")
            if procedural and kind == "wire":
                raise ValueError("procedural assignments need a variable")
            return signal.pins
        if expr.op == "concat":
            pins = tuple(
                k for field in reversed(expr.args) for k in self.targets(field, procedural)
            )
            if len(pins) != len(set(pins)):
                raise ValueError("multiple writes in one assignment")
            return pins
        if expr.op in ("[]", ":", "+:", "-:"):
            base, index, *_ = expr.args
            if base.op == "id" and self.lookup(base).addresses is not None:
                if expr.op != "[]":
                    raise ValueError("an array write needs a memory address")
                if procedural and self.kinds[base.value] == "wire":
                    raise ValueError("a wire array cannot be a procedural target")
                row = self.constant(index)
                signal = self.lookup(base)
                signal.addresses.offset(row)
                return signal.rows[row]
            low, high = self.span_offsets(expr, {})
            return self.targets(base, procedural)[low:high]
        raise ValueError("unsupported native assignment target")

    def iterate(self, start, condition, step):
        index = self.constant(start.rhs)
        for iteration in range(4097):
            scope = _Scope(self.design, self.path, self)
            scope.define(start.lhs.value, Signal(shape(32, True), bits(index, 32), True), "genvar")
            if not scope.constant(condition):
                break
            self.design.unroll += 1
            if iteration >= 4096 or self.design.unroll > 65536:
                raise ValueError("native reference static loop budget exceeded")
            yield scope, index
            index = scope.constant(step.rhs)

    def process(self, block):
        if block.kind == "initial":
            self.initial(block.body)
            return
        if block.event == "posedge":
            if block.clock.op != "id" or self.dtype(block.clock).width != 1:
                raise ValueError("native reference requires a scalar clock name")
            (clock,) = self.value(block.clock, {})
        elif block.event in ("*", "explicit") and block.kind != "always_ff":
            clock = None
        else:
            raise ValueError("native reference requires a single positive edge clock")
        writes = self.execute(block.body, {}, clock is not None)
        if block.sensitivity:
            self.sensitivity(block, writes)
        for dest, value in writes.items():
            if value is None:
                raise ValueError(f"reference latch on {self.net.labels[dest]}")
            self.net.drive(dest, value, clock)

    def sensitivity(self, block, writes):
        """Check the actual procedural input cone at declared signal boundaries."""
        permitted = set()
        for name in block.sensitivity:
            symbol = self.symbols.get(name)
            if symbol is None or symbol.constant or symbol.addresses is not None:
                raise ValueError(f"invalid reference sensitivity signal {name}")
            permitted.update(symbol.pins)
        visited = set()
        pending = list(writes.values())
        while pending:
            pin = pending.pop()
            if not isinstance(pin, int) or pin in visited:
                continue
            visited.add(pin)
            if pin in self.net.labels:
                if pin not in permitted:
                    raise ValueError(f"missing sensitivity to {self.net.labels[pin]}")
            else:
                pending.extend(self.net.gates[pin][1])

    def select_frames(self, test, yes, no, edge):
        result = {}
        for key in sorted(yes.keys() | no.keys()):
            prev = key if edge else None
            a, b = yes.get(key, prev), no.get(key, prev)
            result[key] = None if a is None or b is None else self.net.choose(test, a, b)
        return result

    def case(self, stmt, writes, edge):
        env = {} if edge else writes
        fields = [stmt.expr]
        if stmt.kind == "case":
            fields.extend(label for labels, _ in stmt.cases for label in labels)
        width = max(self.dtype(x).width for x in fields)
        signed = all(self.dtype(x).signed for x in fields)
        key = self.value(stmt.expr, env, width, signed)
        rest = None
        seen = set()
        branches = []
        for labels, body in stmt.cases:
            if not labels:
                rest = body
                continue
            tests = []
            for label in labels:
                if stmt.kind == "casez":
                    pattern = label.value.lower().replace("_", "")
                    prefix, delim, digits = pattern.partition("'b")
                    if (
                        label.op != "lit"
                        or not delim
                        or not prefix.isdecimal()
                        or int(prefix) != width
                        or len(digits) != width
                        or not set(digits) <= set("01z?")
                    ):
                        raise ValueError("casez needs sized binary masks of selector width")
                    pins = [k for k, ch in enumerate(reversed(digits)) if ch in "01"]
                    expected = tuple(digits[width - 1 - k] for k in pins)
                    tests.append(self.net.equal(tuple(key[k] for k in pins), expected))
                    continue
                data = self.value(label, env, width, signed)
                tests.append(self.net.equal(key, data))
                # A sign-extended selector repeats its MSB. Count those
                # positions as one variable and exclude inconsistent labels.
                assigned = {"0": "0", "1": "1"}
                if number(data) is not None and all(
                    assigned.setdefault(x, y) == y for x, y in zip(key, data, strict=True)
                ):
                    seen.add(data)
            branches.append((self.net.fold("OR", tests), body))
        free = len(set(key) - {"0", "1"})
        if rest is None and free <= 16 and len(seen) == 1 << free:
            rest = branches[-1][1]
        with self.when(*((test, False) for test, _ in branches)):
            result = self.execute(rest or (), writes.copy(), edge)
            for test, body in reversed(branches):
                self.design.conditions.pop()
                if test == "0":
                    continue
                with self.when((test, True)):
                    chosen = self.execute(body, writes.copy(), edge)
                result = chosen if test == "1" else self.select_frames(test, chosen, result, edge)
        return result

    def dynamic_write(self, stmt, writes):
        base, addr = stmt.lhs.args
        if base.op != "id":
            raise ValueError("unsupported indexed write destination")
        signal = self.lookup(base)
        if self.kinds[base.value] in ("wire", "input") or signal.constant:
            raise ValueError("indexed write requires a variable")
        index = self.value(addr, {})
        value = self.value(stmt.rhs, {}, self.dtype(stmt.lhs).width)
        if signal.addresses is not None:
            rows = signal.rows.items()
        else:
            rows = (
                (label, (k,)) for label, k in zip(signal.dtype.indices(), signal.pins, strict=True)
            )
        for label, pins in rows:
            select = self._pattern(addr, index, label)
            for k, bit in zip(pins, value, strict=True):
                writes[k] = self.net.choose(select, bit, writes.get(k, k))

    def execute(self, statements, writes, edge):
        for stmt in statements:
            self.design.where = stmt.where
            env = {} if edge else writes
            if stmt.kind in ("=", "<="):
                if edge != (stmt.kind == "<="):
                    raise ValueError(
                        "expected nonblocking clocked writes and blocking combinational writes"
                    )
                if stmt.lhs.op == "[]" and self._select_integer(stmt.lhs.args[1], env) is None:
                    if not edge:
                        raise ValueError("dynamic combinational assignment is unsupported")
                    self.dynamic_write(stmt, writes)
                else:
                    pins = self.targets(stmt.lhs, procedural=True)
                    value = self.value(stmt.rhs, env, len(pins))
                    writes.update(zip(pins, value, strict=True))
            elif stmt.kind == "if":
                test = self.truth(stmt.expr, env)
                if test in ("0", "1"):
                    branch = stmt.body if test == "1" else stmt.other
                    writes = self.execute(branch, writes, edge)
                else:
                    with self.when((test, True)):
                        yes = self.execute(stmt.body, writes.copy(), edge)
                    with self.when((test, False)):
                        no = self.execute(stmt.other, writes.copy(), edge)
                    writes = self.select_frames(test, yes, no, edge)
            elif stmt.kind in ("case", "casez"):
                writes = self.case(stmt, writes, edge)
            elif stmt.kind == "for":
                for scope, _ in self.iterate(stmt.start, stmt.expr, stmt.step):
                    writes = scope.execute(stmt.body, writes, edge)
            else:
                raise ValueError(f"unsupported native procedural statement {stmt.kind}")
        return writes

    def function(self, expr, env):
        if expr.value not in self.functions or expr.value in self.design.calls:
            raise ValueError(f"unsupported or recursive function call {expr.value}")
        func = self.functions[expr.value]
        if len(expr.args) != len(func.arguments) or any(
            a.direction != "input" for a in func.arguments
        ):
            raise ValueError("native functions require matching input arguments")
        self.design.calls.add(expr.value)
        try:
            scope = _Scope(self.design, f"{self.path}{expr.value}.", self)
            for arg, actual in zip(func.arguments, expr.args, strict=True):
                t = self.span(arg.packed, arg.signed)
                scope.define(arg.name, Signal(t, self.value(actual, env, t.width), True), "input")
            result = self.dtype(expr)
            if len(func.body) == 1 and func.body[0].kind == "return":
                return scope.value(func.body[0].expr, env, result.width)

            def has_return(statements):
                return any(
                    s.kind == "return" or has_return(s.body) or has_return(s.other)
                    for s in statements
                )

            if has_return(func.body):
                # Construct the fall-through value backwards. A return at
                # the head of a branch overrides later statements for that arm.
                def outcome(statements, fallback=None):
                    value = fallback
                    for line in reversed(statements):
                        if line.kind == "return":
                            value = scope.value(line.expr, env, result.width)
                        elif line.kind == "if":
                            cond = scope.truth(line.expr, env)
                            if cond in ("0", "1"):
                                value = outcome(line.body if cond == "1" else line.other, value)
                            else:
                                with scope.when((cond, True)):
                                    yes = outcome(line.body, value)
                                with scope.when((cond, False)):
                                    no = outcome(line.other, value)
                                value = (
                                    None
                                    if yes is None or no is None
                                    else self.net.select(cond, yes, no)
                                )
                        else:
                            raise ValueError("return functions cannot have side effects")
                    return value

                data = outcome(func.body)
                if data is None:
                    raise ValueError("incomplete return paths in reference function")
                return data
            dest = scope.pins(expr.value, result)
            scope.define(expr.value, Signal(result, dest), "reg")
            values = scope.execute(func.body, env.copy(), False)
            if any(k not in dest and env.get(k) != v for k, v in values.items()):
                raise ValueError("native function modifies external state")
            if any(values.get(k) is None for k in dest):
                raise ValueError("incomplete assignment of native function result")
            return tuple(values[k] for k in dest)
        finally:
            self.design.calls.remove(expr.value)

    def preset(self, lhs, rhs):
        def check_variable(expr):
            if expr.op == "concat":
                for field in expr.args:
                    check_variable(field)
            elif expr.op in ("[]", ":", "+:", "-:"):
                check_variable(expr.args[0])
            elif (
                expr.op != "id"
                or self.kinds.get(expr.value) not in ("reg", "logic")
                or self.lookup(expr).addresses is not None
            ):
                raise ValueError("native preset requires a packed register variable")

        check_variable(lhs)
        self.check_constant(rhs)
        dest = self.targets(lhs, procedural=True)
        values = self.value(rhs, {}, len(dest))
        for pin, bit in zip(dest, values, strict=True):
            if bit not in ("0", "1") or pin in self.design.presets:
                raise ValueError("invalid or duplicate initial register value")
            self.design.presets[pin] = int(bit)

    def initial(self, statements):
        for stmt in statements:
            if stmt.kind == "if":
                self.initial(stmt.body if self.constant(stmt.expr) else stmt.other)
                continue
            if stmt.kind == "=":
                self.preset(stmt.lhs, stmt.rhs)
                continue
            if stmt.kind != "call" or stmt.expr.value not in ("$readmemh", "$readmemb"):
                raise ValueError("active initial statements are unsupported")
            if len(stmt.expr.args) != 2:
                raise ValueError("readmem requires a file and a memory name")
            file, dest = stmt.expr.args
            if file.op != "lit" or not re.fullmatch(r'"[\w./ -]+"', file.value):
                raise ValueError("readmem needs a literal relative file")
            name = Path(file.value[1:-1])
            base = Path(file.where.rsplit(":", 2)[0]).resolve().parent
            path = (base / name).resolve()
            if (
                name.is_absolute()
                or ".." in name.parts
                or not path.is_relative_to(base)
                or path.suffix.lower() not in {".hex", ".mem", ".memh", ".memb"}
                or not path.is_file()
                or path.stat().st_size > 4 * 1024**2
            ):
                raise ValueError("unsafe, missing or oversized readmem image")
            memory = self.lookup(dest)
            span = memory.addresses
            if not span or span.left < 0 or span.left > span.right:
                raise ValueError("native readmem requires an ascending memory address range")
            text = re.sub(
                r"/\*.*?\*/|//[^\n]*", " ", path.read_text(encoding="utf-8-sig"), flags=re.S
            )
            radix = 16 if stmt.expr.value == "$readmemh" else 2
            address = span.left
            seen = set()
            for token in text.split():
                if re.fullmatch(r"@[0-9a-fA-F]+", token):
                    address = int(token[1:], 16)
                    continue
                if not re.fullmatch(r"[0-9a-fA-F][0-9a-fA-F_]*", token):
                    raise ValueError("invalid native readmem digit")
                data = int(token, radix)
                if (
                    address in seen
                    or address not in memory.rows
                    or data.bit_length() > memory.dtype.width
                ):
                    raise ValueError("invalid, duplicate or overflowing memory word")
                self.drive(memory.rows[address], bits(data, memory.dtype.width))
                seen.add(address)
                address += 1
            if len(seen) != span.width:
                raise ValueError("incomplete memory image")


def compile_module(paths, top, *, parameters=None, include_dirs=(), defines=()):
    """Return a gate-level source reference without Slang or external tools."""
    modules = parse_modules(paths, include_dirs=include_dirs, defines=defines)
    return _Design(modules, False).compile(top, parameters)


def rom_shape(paths, top, *, parameters=None, include_dirs=(), defines=()):
    """Return port widths, declared storage bits and a sequential flag for ROM guards."""
    modules = parse_modules(paths, include_dirs=include_dirs, defines=defines)
    return _Design(modules, True).compile(top, parameters)
