"""Recognize aligned reads from packed constant SystemVerilog images.

This pass only intercepts reads inside the existing Slang elaboration. The
original source and parameter settings remain the sole reference for proof.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import pyslang as sl
from pyslang import ast as A

from .. import macro_rtl
from .logic import ZERO, as_int, const, resize
from ..pnr.macrogen import Spec


@dataclass
class InferredROM(macro_rtl.MacroInstance):
    """A read-only image has no architectural state or local clock."""

    inferred: bool = field(default=True, init=False)


def _constant(expr):
    v = expr.constant.value if expr.constant is not None else None
    if isinstance(expr, A.NamedValueExpression) and isinstance(
        expr.symbol, A.ParameterSymbol
    ):
        v = expr.symbol.value.value
    return int(v) if isinstance(v, sl.SVInt) and not v.hasUnknown else None


def _image(expr):
    if not isinstance(expr, (A.RangeSelectExpression, A.ElementSelectExpression)):
        return None
    base = expr.value
    if not (
        isinstance(base, A.NamedValueExpression)
        and isinstance(base.symbol, A.ParameterSymbol)
        and base.type.isIntegral
        and base.type.fixedRange.right == 0
        and base.type.fixedRange.left == base.type.bitWidth - 1
    ):
        return None
    if isinstance(expr, A.ElementSelectExpression):
        if expr.type.bitWidth != 1:
            return None
        offset = expr.selector
    elif expr.selectionKind.name == "IndexedUp":
        offset = expr.left
    else:
        return None
    if offset.constant is not None:
        return None
    width = expr.type.bitWidth
    if not width or base.type.bitWidth % width:
        return None
    depth = base.type.bitWidth // width
    if depth < 2 or depth > 4096 or width > 512 or base.type.bitWidth > 65536:
        return None

    # Require exact byte/word addressing. A context-sized multiplication can
    # wrap at its own result width, even for an otherwise valid logical row.
    if width == 1:
        index = offset
    elif isinstance(offset, A.BinaryExpression) and offset.op.name == "Multiply":
        if _constant(offset.right) == width:
            index = offset.left
        elif _constant(offset.left) == width:
            index = offset.right
        else:
            return None
    elif (
        isinstance(offset, A.BinaryExpression)
        and offset.op.name in ("LogicalShiftLeft", "ArithmeticShiftLeft")
        and width & (width - 1) == 0
        and _constant(offset.right) == width.bit_length() - 1
    ):
        index = offset.left
    else:
        return None
    if (depth - 1) * width >= (1 << (offset.type.bitWidth - int(offset.type.isSigned))):
        return None
    return base.symbol, depth, width, index


def _case_image(stmt):
    """Recognize only plain, dense, side-effect-free constant case tables."""
    if stmt.condition.name != "Normal" or len(stmt.items) < 2:
        return None
    select = stmt.expr
    # Unsized case labels extend a narrow selector to 32 bits. Strip only
    # known zero extension, never an explicit cast, truncation or sign change.
    while (
        isinstance(select, A.ConversionExpression)
        and select.conversionKind.name in ("Propagated", "Implicit")
        and not select.operand.type.isSigned
        and select.type.bitWidth >= select.operand.type.bitWidth
    ):
        select = select.operand
    if (
        not isinstance(select, A.NamedValueExpression)
        or select.type.isSigned
        or isinstance(select.type.canonicalType, A.EnumType)
    ):
        return None
    aw = select.type.bitWidth
    if not 1 <= aw <= 12:
        return None
    depth = 1 << aw
    target = None
    table = {}
    default = None
    branches = [(item.stmt, item.expressions) for item in stmt.items]
    if stmt.defaultCase is not None:
        branches.append((stmt.defaultCase, ()))
    for branch, labels in branches:
        if not isinstance(branch, A.ExpressionStatement):
            return None
        op = branch.expr
        if not (
            isinstance(op, A.AssignmentExpression)
            and not op.isNonBlocking
            and not op.isCompound
            and not op.timingControl
            and isinstance(op.left, A.NamedValueExpression)
            and isinstance(op.left.symbol, A.VariableSymbol)
            and op.left.type.isIntegral
            and not isinstance(op.left.type.canonicalType, A.EnumType)
        ):
            return None
        if target is None:
            target = op.left.symbol
            width = op.left.type.bitWidth
            if not 1 <= width <= 512 or depth * width > 65536:
                return None
        elif target != op.left.symbol:
            return None
        value = _constant(op.right)
        if value is None or op.right.type.bitWidth != width:
            return None
        value &= (1 << width) - 1
        if not labels:
            default = value
        for label in labels:
            row = _constant(label)
            if row is None or not 0 <= row < depth or row in table:
                return None
            table[row] = value
    if set(table) != set(range(len(table))):
        return None
    if default is None and len(table) != depth:
        return None
    if len(table) * 2 < depth:
        return None
    words = tuple(table.get(row, default) for row in range(depth))
    return select, target, width, words


def has_candidate(root):
    """Avoid lowering an unrelated controller when no arrays are present."""
    found = False

    def visit(expr):
        nonlocal found
        if not found and _image(expr) is not None:
            found = True

    def case(stmt):
        nonlocal found
        if not found and _case_image(stmt) is not None:
            found = True

    root.body.visit(
        lookup_table={
            A.ExpressionKind.RangeSelect: visit,
            A.ExpressionKind.ElementSelect: visit,
            A.StatementKind.Case: case,
        }
    )
    return found


class Images:
    """Build a physical read port once per distinct table and address bus."""

    def __init__(self, skip_cases=()):
        self.ports = {}
        self.words = {}
        self.cases = {}
        self.skip_cases = skip_cases

    def read(self, design, expr, frame):
        candidate = _image(expr)
        if candidate is None:
            return None
        symbol, depth, width, index = candidate
        value = symbol.value.value
        if not isinstance(value, sl.SVInt) or value.hasUnknown:
            raise ValueError("constant memory must contain only known bits")
        address = design.expr(index, frame)
        if index.type.isSigned:
            design.require_false(address[-1], expr, "ROM row may be negative")
        while len(address) > 1 and address[-1] == ZERO:
            address = address[:-1]
        # This obligation is recorded at every reference, even when the
        # resulting physical read port is shared under different controls.
        if (1 << len(address)) > depth:
            valid = design.logic.less(address, const(depth, len(address)))
            design.require_false(-valid, expr, "ROM row may leave the packed table")
        aw = (depth - 1).bit_length()
        address = resize(address, aw)
        image = (symbol, width)
        if image not in self.words:
            mask = (1 << width) - 1
            data = int(value)
            words = tuple((data >> (i * width)) & mask for i in range(depth))
            Spec("rom", depth, width, words=words)
            self.words[image] = words
        words = self.words[image]
        literal = as_int(address)
        if literal is not None:
            return const(words[literal] if literal < depth else 0, width)
        return self._port(design, expr, symbol, width, words, address)

    def case(self, design, stmt, frame):
        if frame.clocked or design.call_stack:
            return False
        match = _case_image(stmt)
        if match is None:
            return False
        select, target, width, words = match
        if target.hierarchicalPath in self.skip_cases:
            return False
        address = design.expr(select, frame)
        if as_int(address) is not None:
            return False
        data = self._port(design, stmt, target, width, words, address, suffix="_table")
        frame.live.update(zip(design.keys(target), data, strict=True))
        return True

    def _port(self, design, expr, symbol, width, words, address, suffix=""):
        key = (symbol, width, words, address)
        if key in self.ports:
            return self.ports[key]
        depth = len(words)
        path = symbol.hierarchicalPath.removeprefix(design.top + ".") + suffix
        if not re.fullmatch(
            r"[a-zA-Z_][a-zA-Z_0-9$]*(?:\[\d+\]|\.[a-zA-Z_][a-zA-Z_0-9$]*)*", path
        ):
            raise ValueError("ambiguous packed image path")
        stem = path
        count = 0
        while path in design.macro_paths:
            count += 1
            path = f"{stem}_read{count}"
        spec = macro_rtl._Spec("rededa_rom", "rom", depth, width)
        inst = InferredROM(
            path,
            spec.module,
            spec.kind,
            depth,
            width,
            {pin: f"{path}.{pin}" for pin in spec.inputs},
            {pin: f"{path}.{pin}" for pin in spec.outputs},
            words=words,
        )
        design.macro_paths.add(path)
        design.macros.insert(len(self.ports), inst)
        if suffix:
            self.cases[path] = symbol.hierarchicalPath
        for pin, lit in zip(inst.inputs.values(), address, strict=True):
            binding = (symbol, pin)
            design.drive((binding,), (lit,), expr)
            design.output_keys[binding] = pin
        outputs = []
        for pin in inst.outputs.values():
            binding = (symbol, pin)
            design.input_keys[binding] = pin
            outputs.append(design.ref(binding))
        self.ports[key] = tuple(outputs)
        return self.ports[key]

    def state_tables(self, design):
        """Do not turn a controller's ordinary next-state case into a ROM.

        Detect the real dependency after alias resolution and register cuts.
        A static output table indexed by a state is safe to keep if its data
        never feeds any register in its own address cone. Explicit packed
        images remain intentional ROMs in either case.
        """
        if not self.cases:
            return set()
        graph = design.graph
        transition = {
            graph.inputs[q]: graph.outputs[d] for q, d in design.registers.values()
        }

        def leaves(roots):
            inputs, seen, todo = set(), set(), list(roots)
            while todo:
                node = abs(todo.pop())
                if node in seen:
                    continue
                seen.add(node)
                op, args = graph.nodes[node]
                if op == "IN":
                    inputs.add(node)
                elif op != "TRUE":
                    todo.extend(args)
            return inputs

        skipped = set()
        for inst in design.instances:
            if inst.path not in self.cases:
                continue
            address = leaves(graph.outputs[k] for k in inst.addr)
            updates = leaves(transition[v] for v in address if v in transition)
            if any(graph.inputs[k] in updates for k in inst.outputs.values()):
                skipped.add(self.cases[inst.path])
        return skipped
