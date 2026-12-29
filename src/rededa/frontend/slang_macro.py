"""Optional Slang adapter for explicit memory boundaries."""

from __future__ import annotations

import pyslang as sl
from pyslang import ast as A

from .. import frontend
from .macro_rtl import (
    MacroInstance,
    _bus,
    _catalog,
    _Spec,
    _GENERIC,
    _MODULE,
    _finish_boundary,
)


class _Cut(frontend.Design):
    """Reuse the native expression and port linker without elaborating macro internals."""

    def __init__(self, root, manager, specs):
        super().__init__(root, manager, "auto", 4096)
        self.case_style = "priority"
        self.external = list(self.input_keys.values())
        self.visible = list(self.output_keys.values())
        self.specs = specs
        self.macros = []
        self.macro_paths = set()

    def instance(self, instance):
        module = instance.definition.name
        if module not in self.specs:
            return super().instance(instance)
        spec = self.specs[module]
        words = ()
        if module in _GENERIC:
            actual = {}
            for p in instance.body.parameters:
                if p.name in ("DEPTH", "WIDTH", "INIT"):
                    n = p.value.value
                    if not isinstance(n, sl.SVInt) or n.hasUnknown:
                        self.fail(
                            instance,
                            f"{instance.hierarchicalPath}.{p.name} must be a known integer without X/Z",
                        )
                    actual[p.name] = int(n)
            spec = _Spec(module, _GENERIC[module], actual["DEPTH"], actual["WIDTH"])
            if spec.kind == "rom":
                mask = (1 << spec.width) - 1
                words = tuple(
                    (actual["INIT"] >> (row * spec.width)) & mask for row in range(spec.depth)
                )
        path = instance.hierarchicalPath.removeprefix(self.top + ".")
        if not path or path in self.macro_paths:
            self.fail(instance, "empty or duplicated macro instance path")
        self.macro_paths.add(path)

        def names(local):
            return {pin: f"{path}.{pin}" for pin in local}

        macro = MacroInstance(
            path,
            module,
            spec.kind,
            spec.depth,
            spec.width,
            names(spec.inputs),
            names(spec.outputs),
            words=words,
        )
        self.macros.append(macro)
        for conn in instance.portConnections:
            p, expr = conn.port, conn.expression
            keys = self.keys(p.internalSymbol)
            pins = _bus(p.name, len(keys))
            if p.direction.name == "In":
                if expr is None or isinstance(expr, A.EmptyArgumentExpression):
                    self.fail(instance, f"unconnected input {path}.{p.name}")
                if p.name == "clk":
                    self.events.append(self.ref(keys[0]))
                else:
                    self.output_keys.update(
                        (k, macro.inputs[pin]) for k, pin in zip(keys, pins, strict=True)
                    )
            else:
                self.input_keys.update(
                    (k, macro.outputs[pin]) for k, pin in zip(keys, pins, strict=True)
                )
        # Slang supplies the same conversion, concatenation and net-alias
        # semantics as an ordinary module. The synthetic body has no drivers.
        super().instance(instance)

    def finish(self, allow_registers):
        if not allow_registers and (
            self.next or len(self.events) != sum(i.kind != "rom" for i in self.macros)
        ):
            raise ValueError("flip-flops outside macros are not supported")
        clock = self.clock_name()
        if clock and clock not in self.external:
            raise ValueError("macro clock must be a scalar top-level primary input")
        for inst in self.macros:
            if inst.kind != "rom":
                inst.clock = clock
        # Keep the top clock visible to the existing linker for one step so
        # any use as data is detected, including through aliases and submodules.
        self.events.clear()
        graph = super().link()
        if clock:
            if clock not in graph.unused_inputs:
                raise ValueError(f"clock used as data: {clock}")
            del graph.inputs[clock]
            graph = frontend.trim(graph)
        return _finish_boundary(self.top, self.external, self.visible, self.macros, graph, clock)


def split(
    paths,
    top,
    macros,
    *,
    parameters=None,
    include_dirs=(),
    defines=(),
    allow_registers=False,
):
    """Elaborate the user modules and partition logic at typed memory pins.

    Supply wrapper sources only. Black-box declarations are generated here.
    Each rededa_sram or rededa_rom may independently override DEPTH and
    WIDTH. ROM INIT is sliced into rows, starting with row 0 in the low bits.
    With allow_registers, every ordinary positive-edge register is cut at a
    virtual Q input and D output. All state shares the same primary clock.
    """
    specs = _catalog(macros)
    if not isinstance(top, str) or not _MODULE.fullmatch(top) or top in specs:
        raise ValueError("expected a wrapper module as the top")
    files = frontend._sources(paths)
    if not files:
        raise ValueError("empty top source list")
    opts = A.CompilationOptions()
    opts.topModules = {top}
    # An untimed generated declaration must also coexist with user modules
    # that declare a timescale. The normal front end still rejects RTL delays.
    opts.defaultTimeScale = sl.TimeScale.fromString("1ns/1ps")
    opts.paramOverrides = frontend._options(parameters)
    manager = sl.SourceManager()
    for folder in frontend._sources(include_dirs):
        manager.addUserDirectories(folder)
    pp = sl.parsing.PreprocessorOptions()
    pp.predefines = frontend._options(defines)
    options = sl.Bag([opts, pp])
    compilation = A.Compilation(options)
    text = "\n".join(spec.declaration() for spec in specs.values())
    compilation.addSyntaxTree(
        sl.syntax.SyntaxTree.fromText(text, manager, name="rededa_macro_boxes.sv", options=options)
    )
    compilation.addSyntaxTree(sl.syntax.SyntaxTree.fromFiles(files, manager, options))
    roots = compilation.getRoot().topInstances
    diagnostics = compilation.getAllDiagnostics()
    if compilation.hasIssuedErrors or any(d.isError() for d in diagnostics) or len(roots) != 1:
        raise ValueError(
            sl.DiagnosticEngine.reportAll(compilation.sourceManager, diagnostics)
            or "top module not found"
        )
    design = _Cut(roots[0], manager, specs)
    design.walk(roots[0].body)
    return design.finish(allow_registers)
