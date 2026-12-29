"""MineChip's small, source-preserving SystemVerilog syntax tree.

This module parses syntax only. In particular it does not compute the bit
width of an expression, choose a generate branch, resolve a port or select
an arithmetic structure. Synthesis and the reference interpreter elaborate
these nodes independently. No external parser, simulator or executable is used.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class Expr:
    op: str
    args: tuple[Expr, ...] = ()
    value: str = ""
    where: str = field(default="", compare=False)


Span = tuple[Expr, Expr]
Connections = tuple[tuple[str, Expr | None], ...]


@dataclass(frozen=True, slots=True)
class Decl:
    name: str
    kind: str
    direction: str = ""
    packed: Span | None = None
    unpacked: Span | None = None
    signed: bool = False
    init: Expr | None = None
    where: str = field(default="", compare=False)


@dataclass(frozen=True, slots=True)
class Stmt:
    kind: str
    lhs: Expr | None = None
    rhs: Expr | None = None
    expr: Expr | None = None
    body: tuple[Stmt, ...] = ()
    other: tuple[Stmt, ...] = ()
    cases: tuple[tuple[tuple[Expr, ...], tuple[Stmt, ...]], ...] = ()
    start: Stmt | None = None
    step: Stmt | None = None
    where: str = field(default="", compare=False)


@dataclass(frozen=True, slots=True)
class Assign:
    lhs: Expr
    rhs: Expr
    where: str = field(default="", compare=False)


@dataclass(frozen=True, slots=True)
class Process:
    kind: str
    event: str
    clock: Expr | None
    body: tuple[Stmt, ...]
    where: str = field(default="", compare=False)
    sensitivity: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Instance:
    module: str
    name: str
    parameters: Connections
    ports: Connections
    where: str = field(default="", compare=False)


@dataclass(frozen=True, slots=True)
class Block:
    name: str
    items: tuple[Item, ...]


@dataclass(frozen=True, slots=True)
class Generate:
    condition: Expr
    yes: Block
    no: Block
    where: str = field(default="", compare=False)


@dataclass(frozen=True, slots=True)
class GenerateFor:
    start: Stmt
    condition: Expr
    step: Stmt
    body: Block
    where: str = field(default="", compare=False)


@dataclass(frozen=True, slots=True)
class Function:
    result: Decl
    arguments: tuple[Decl, ...]
    body: tuple[Stmt, ...]
    where: str = field(default="", compare=False)


Item = Decl | Assign | Process | Instance | Generate | GenerateFor | Function


@dataclass(frozen=True, slots=True)
class Module:
    name: str
    parameters: tuple[Decl, ...]
    ports: tuple[Decl, ...]
    items: tuple[Item, ...]
    where: str = field(default="", compare=False)


def parse_modules(paths, *, include_dirs=(), defines=()) -> dict[str, Module]:
    """Parse source units in order. All widths and hierarchy remain symbolic."""
    from .reference_rtl_syntax import read_modules

    return read_modules(paths, include_dirs, defines)
