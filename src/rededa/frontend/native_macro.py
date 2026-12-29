"""Native hierarchy partitioning for redstone memories.

Only the surrounding logic is lowered to a DAG. Asynchronous read data are
virtual inputs and all driving signals are virtual outputs. The source-only
reference interpreter never consumes this cut or any allocation decisions.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import re

from .. import macro_rtl as boundary
from .. import native_hdl as hdl
from .. import reference_rtl_parse as sv
from .logic import ONE, as_int
from .native_hdl import is_static as _static
from .rtl import trim


def _connections(items, names, where):
    """Check the exact pin/parameter ABI before interpreting any arguments."""
    result = {}
    for i, (name, expr) in enumerate(items):
        if not name:
            if i >= len(names):
                hdl.error(where, "excess memory connections")
            name = names[i]
        if name not in names or name in result:
            hdl.error(where, f"unknown or duplicated memory connection {name!r}")
        result[name] = expr
    return result


def _buses(pins):
    groups = {}
    for name, key in pins.items():
        groups.setdefault(name.split("[", 1)[0], []).append(key)
    return groups


def _instance(cls, path, spec, words=()):
    def names(local):
        return {pin: f"{path}.{pin}" for pin in local}

    return cls(
        path,
        spec.module,
        spec.kind,
        spec.depth,
        spec.width,
        names(spec.inputs),
        names(spec.outputs),
        words=words,
    )


def _overrides(module, parameters):
    if not parameters:
        return {}
    if isinstance(parameters, str):
        parameters = [parameters]
    if not isinstance(parameters, dict):
        parameters = dict(pair.split("=", 1) for pair in parameters)
    permitted = {p.name for p in module.parameters if p.kind == "parameter"}
    values = {}
    for name, raw in parameters.items():
        if name not in permitted or not re.fullmatch(r"-?[0-9]+", str(raw)):
            hdl.error(module, f"invalid or unknown top parameter {name!r}")
        value = int(raw)
        # Do not silently turn a wide firmware override into a 32-bit image.
        n = max(32, (value if value >= 0 else ~value).bit_length() + 1)
        values[name] = hdl.num(value, hdl.width(n, module))
    return values


@dataclass(frozen=True, slots=True)
class _WireArray:
    low: int
    high: int


class _Cut(hdl.Synthesis):
    def __init__(self, modules, top, specs):
        super().__init__(modules, top, "auto", "priority", 4096)
        self.specs = specs
        self.macros = []
        self.macro_paths = set()
        self.storage = 0

    def int(self, e, scope):
        if not _static(e, scope):
            hdl.error(e, "compile-time integer required")
        return super().int(e, scope)

    def items(self, items, scope, path):
        for obj in items:
            if isinstance(obj, sv.Process) and (
                obj.event == "negedge" or (obj.kind == "always_ff" and obj.event != "posedge")
            ):
                hdl.error(obj, "a macro assembly requires positive-edge sensitivity")
        return super().items(items, scope, path)

    def declare(self, d, scope, path, override=None):
        if (
            d.kind in ("parameter", "localparam")
            and override is None
            and d.init is not None
            and not _static(d.init, scope)
        ):
            hdl.error(d, "parameter must be a compile-time constant")
        if d.kind != "wire" or not d.unpacked:
            return super().declare(d, scope, path, override)
        if d.direction or d.init:
            hdl.error(d, "expected an internal array of wires")
        low, high = sorted(self.int(expr, scope) for expr in d.unpacked)
        n, first, delta = self.dimensions(d, scope)
        if (high - low + 1) * n > hdl.LIMIT:
            hdl.error(d, "unpacked wire array exceeds the bit budget")
        # A generated read bus consists entirely of ordinary combinational
        # aliases. It has no state and must never consume an SRAM port.
        scope[d.name] = _WireArray(low, high)
        for index in range(low, high + 1):
            key = f"{d.name}[{index}]"
            base = path + key
            names = tuple(base if n == 1 else f"{base}[{first + i * delta}]" for i in range(n))
            word = hdl.Word(tuple(self.ref(k) for k in names), d.signed, first, delta)
            scope[key] = hdl.Pin(names, word)
            self.net_bits.update(names)

    def _wire(self, expr, scope):
        if expr.op not in ("[]", "+:", "-:", ":"):
            return expr
        base = expr.args[0]
        if base.op != "id":
            inner = self._wire(base, scope)
            if inner is not base:
                return replace(expr, args=(inner, *expr.args[1:]))
            return expr
        bus = scope.get(base.value)
        if not isinstance(bus, _WireArray):
            return expr
        if expr.op != "[]":
            hdl.error(expr, "a wire array needs one static row index")
        row = self.int(expr.args[1], scope)
        if not bus.low <= row <= bus.high:
            hdl.error(expr, "wire array row out of range")
        return sv.Expr("id", value=f"{base.value}[{row}]", where=expr.where)

    def pin(self, scope, e):
        pin = super().pin(scope, e)
        if isinstance(pin, _WireArray):
            hdl.error(e, "expected one row of a wire array")
        return pin

    def natural(self, e, env):
        return super().natural(self._wire(e, env), env)

    def read(self, e, scope, live, context=0, sign=None):
        return super().read(self._wire(e, scope), scope, live, context, sign)

    def destinations(self, e, scope):
        return super().destinations(self._wire(e, scope), scope)

    def boundary(self, macro):
        if not macro.path or macro.path in self.macro_paths:
            raise ValueError(f"duplicate or empty macro path {macro.path}")
        if macro.kind != "rom":
            self.storage += macro.depth * macro.width
            if self.storage > hdl.LIMIT:
                raise ValueError("macro assembly exceeds the native reference storage budget")
        self.macro_paths.add(macro.path)
        self.macros.append(macro)
        data = []
        for pin in macro.outputs.values():
            if pin in self.inputs:
                raise ValueError(f"overlapping virtual input {pin}")
            self.inputs[pin] = self.ref(pin)
            data.append(self.inputs[pin])
        return tuple(data)

    def describe(self, obj, scope, path):
        module = obj.module
        spec = self.specs[module]
        words = ()
        if module in boundary._GENERIC:
            names = ["DEPTH", "WIDTH"]
            if spec.kind == "rom":
                names.append("INIT")
            params = _connections(obj.parameters, names, obj)
            if any(v is None for v in params.values()):
                hdl.error(obj, "memory parameters require explicit values")
            depth = self.int(params["DEPTH"], scope) if "DEPTH" in params else spec.depth
            width = self.int(params["WIDTH"], scope) if "WIDTH" in params else spec.width
            spec = boundary._Spec(module, spec.kind, depth, width)
            if spec.kind == "rom":
                init = 0
                if "INIT" in params:
                    try:
                        image = self.read(params["INIT"], scope, {}, depth * width)
                        init = as_int(image.wide(depth * width))
                    except ValueError as exc:
                        raise ValueError(
                            f"{path}.INIT needs known bits without X/Z: {exc}"
                        ) from exc
                    if init is None:
                        hdl.error(obj, "ROM INIT must be a known integer without X/Z")
                mask = (1 << width) - 1
                words = tuple((init >> (row * width)) & mask for row in range(depth))
        elif obj.parameters:
            hdl.error(obj, "a fixed memory master does not take parameters")
        return _instance(boundary.MacroInstance, path, spec, words)

    def instance(self, obj, parent, path):
        if any(arg is not None and not _static(arg, parent) for _, arg in obj.parameters):
            hdl.error(obj, "instance parameters must be compile-time constants")
        if obj.module not in self.specs:
            return super().instance(obj, parent, path)
        if obj.module in self.modules:
            hdl.error(obj, "memory instance conflicts with a source module declaration")
        macro = self.describe(obj, parent, path + obj.name)
        self.boundary(macro)
        inputs, outputs = _buses(macro.inputs), _buses(macro.outputs)
        names = [*inputs, *outputs]
        if macro.kind != "rom":
            names.insert(0, "clk")
        conns = _connections(obj.ports, names, obj)
        for port in names:
            expr = conns.get(port)
            if expr is None:
                if port in outputs:
                    continue
                hdl.error(obj, f"unconnected input {macro.path}.{port}")
            if port == "clk":
                if expr.op != "id" or self.natural(expr, parent)[0] != 1:
                    hdl.error(obj, "macro clock must be a scalar primary input or alias")
                self.clocks.add(self.read(expr, parent, {}).bits[0])
            elif port in inputs:
                bus = inputs[port]
                value = self.read(expr, parent, {}, len(bus))
                self.outputs.update(zip(bus, value.wide(len(bus)), strict=True))
            else:
                dest = self.destinations(expr, parent)
                if len(dest) != len(set(dest)):
                    hdl.error(expr, "multiple drivers in macro output binding")
                value = hdl.Word(tuple(self.inputs[key] for key in outputs[port]))
                self.drive(obj, dict(zip(dest, value.wide(len(dest)), strict=True)))

    def top_clock(self, external):
        clocks = set()
        for source in self.clocks:
            seen = set()
            while source > ONE and source not in seen:
                seen.add(source)
                op, args = self.raw.nodes[source]
                if op != "REF":
                    break
                name = args[0]
                if name in external:
                    clocks.add(name)
                    source = None
                    break
                source = self.drv.get(name, 0)
            if source is not None:
                raise ValueError("macro clock must be a scalar top-level primary input")
        if len(clocks) > 1:
            raise ValueError("multiple clock domains in memory assembly")
        clock = next(iter(clocks), None)
        if clock and not any(
            kind == "In" and pins == [clock] for kind, pins in self.ports.values()
        ):
            raise ValueError("macro clock must be a scalar top-level primary input")
        return clock

    def finish(self, allow_registers):
        if self.pending and not allow_registers:
            raise ValueError("flip-flops outside macros are not supported")
        external = [k for kind, pins in self.ports.values() if kind == "In" for k in pins]
        visible = [k for kind, pins in self.ports.values() if kind == "Out" for k in pins]
        clock = self.top_clock(external)
        for macro in self.macros:
            if macro.kind != "rom":
                macro.clock = clock
        # Leave the scalar clock visible while resolving all data paths.
        # This also covers an assembly with only memory and no peripheral FFs.
        self.clocks.clear()
        graph = self.link()
        if clock is not None:
            if clock not in graph.unused_inputs:
                raise ValueError(f"clock used as data: {clock}")
            del graph.inputs[clock]
            graph = trim(graph)
        return boundary._finish_boundary(self.top, external, visible, self.macros, graph, clock)


def sources(files, top, parameters, include_dirs, defines):
    """Parse each ordered set of roots once, even if port selection retries."""
    modules = sv.parse_modules(files, include_dirs=include_dirs, defines=defines)
    if top not in modules:
        raise ValueError(f"unknown top module {top!r}")
    return modules, _overrides(modules[top], parameters)


def explicit(
    paths, top, macros, *, parameters=None, include_dirs=(), defines=(), allow_registers=False
):
    specs = boundary._catalog(macros)
    if not isinstance(top, str) or not boundary._MODULE.fullmatch(top) or top in specs:
        raise ValueError("expected a wrapper module as the top")
    modules, values = sources(paths, top, parameters, include_dirs, defines)
    cut = _Cut(modules, top, specs)
    cut.module(modules[top], values, "")
    return cut.finish(allow_registers)


def infer(files, top, **options):
    from .native_macro_infer import infer as partition

    return partition(files, top, **options)
