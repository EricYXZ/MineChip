"""Native lexer, conditional preprocessor and recursive-descent RTL parser."""

from __future__ import annotations

import os
import re
from pathlib import Path

from .reference_rtl_parse import (
    Assign,
    Block,
    Decl,
    Expr,
    Function,
    Generate,
    GenerateFor,
    Instance,
    Module,
    Process,
    Stmt,
)

_IDENT = re.compile(r"[a-zA-Z_][a-zA-Z0-9_$]*")
_LITERAL = re.compile(
    r"""(?:[0-9][0-9_]*)?'[sS]?(?:[bB][01xXzZ?_]+|[oO][0-7xXzZ?_]+|[dD][0-9xXzZ?_]+|[hH][0-9a-fA-FxXzZ?_]+)"""
    r"""|'[01xXzZ]|[0-9][0-9_]*|"(?:[^"\\\n]|\\.)*""" + '"'
)
_TOKEN = re.compile(
    rf"{_LITERAL.pattern}|\x60{_IDENT.pattern}|\$?{_IDENT.pattern}"
    r"|>>>|<<<|===|!==|==|!=|>=|<=|&&|\|\||\+\:|-\:|<<|>>|\+\+|--|\*\*"
    r"|\+=|-=|\*=|\^=|&=|\|=|~&|~\||~\^|\^~"
    r"|[!#%&()*+,\-./:;<=>?@\[\]^{|}~]"
)
_COMMENTS = re.compile(r'"(?:[^"\\\n]|\\.)*"|//[^\n]*|/\*.*?(?:\*/|\Z)', re.S)
_DIRECTIVE = re.compile(r"\s*\x60([a-zA-Z_]\w*)\b(.*)$")
_PRECEDENCE = {
    "||": 2,
    "&&": 3,
    "|": 4,
    "^": 5,
    "^~": 5,
    "~^": 5,
    "&": 6,
    "==": 7,
    "!=": 7,
    "===": 7,
    "!==": 7,
    "<": 8,
    "<=": 8,
    ">": 8,
    ">=": 8,
    "<<": 9,
    ">>": 9,
    "<<<": 9,
    ">>>": 9,
    "+": 10,
    "-": 10,
    "*": 11,
    "/": 11,
    "%": 11,
    "**": 12,
}
_UNARY = {"+", "-", "!", "~", "&", "~&", "|", "~|", "^", "^~", "~^"}
_DIRECTIONS = {"input", "output", "inout"}
_TYPES = {"reg", "wire", "logic", "integer", "int", "genvar"}
_PROCEDURES = {"initial", "always", "always_ff", "always_comb"}
_PARAMETERS = {"parameter", "localparam"}
_GATES = {"not", "buf", "and", "nand", "or", "nor", "xor", "xnor"}
_KEYWORDS = (
    _DIRECTIONS
    | _TYPES
    | _PROCEDURES
    | _PARAMETERS
    | _GATES
    | {
        "module",
        "endmodule",
        "generate",
        "endgenerate",
        "if",
        "else",
        "for",
        "case",
        "casez",
        "casex",
        "endcase",
        "begin",
        "end",
        "default",
        "function",
        "endfunction",
        "assign",
        "return",
        "negedge",
        "posedge",
        "signed",
        "unsigned",
        "automatic",
    }
)


def _files(paths):
    if isinstance(paths, (str, os.PathLike)):
        return [Path(paths)]
    return [Path(p) for p in paths]


def _strip(match):
    raw = match[0]
    if raw.startswith('"'):
        return raw
    if raw.startswith("/*") and not raw.endswith("*/"):
        raise ValueError("unterminated comment in reference RTL")
    return re.sub(r"[^\n]", " ", raw)


class _Sources:
    """Only explicit roots and quoted relative includes can enter a compilation."""

    def __init__(self, include_dirs, defines):
        self.dirs = _files(include_dirs)
        self.macros = {}
        self.tokens = []
        self.read_bytes = 0
        if isinstance(defines, dict):
            defines = [key if value is None else f"{key}={value}" for key, value in defines.items()]
        if isinstance(defines, str):
            defines = [defines]
        for raw in defines:
            key, sep, value = raw.partition("=")
            if not _IDENT.fullmatch(key):
                raise ValueError(f"invalid user definition {raw!r}")
            self.macros[key] = value if sep else "1"

    def tokenize(self, line, origin, stack=()):
        pos = 0
        while pos < len(line):
            if line[pos].isspace():
                pos += 1
                continue
            m = _TOKEN.match(line, pos)
            where = f"{origin}:{pos + 1}"
            if not m:
                raise ValueError(f"{where}: unsupported HDL token {line[pos : pos + 16]!r}")
            token = m[0]
            if token.startswith("\x60"):
                key = token[1:]
                if key not in self.macros or key in stack or len(stack) >= 32:
                    raise ValueError(f"{where}: undefined or recursive macro {key!r}")
                self.tokenize(self.macros[key], origin, stack + (key,))
            else:
                self.tokens.append((token, where))
                if len(self.tokens) > 300000:
                    raise ValueError("native RTL token budget exceeded")
            pos = m.end()

    def read(self, filename, depth=0):
        path = filename.resolve(strict=True)
        self.read_bytes += path.stat().st_size
        if depth > 32 or self.read_bytes > 8 * 1024**2:
            raise ValueError("native RTL include depth or source budget exceeded")
        data = _COMMENTS.sub(_strip, path.read_text(encoding="utf-8-sig"))
        conditions = []
        active = True
        for i, line in enumerate(data.splitlines(), 1):
            origin = f"{path}:{i}"
            directive = _DIRECTIVE.fullmatch(line)
            if directive:
                command, rest = directive[1], directive[2].strip()
                if command in ("ifdef", "ifndef"):
                    if not _IDENT.fullmatch(rest):
                        raise ValueError(f"{origin}: expected a macro name")
                    enabled = (rest in self.macros) == (command == "ifdef")
                    conditions.append((active, enabled, False))
                    active = active and enabled
                    continue
                if command in ("else", "elsif", "endif"):
                    if not conditions or (rest and command != "elsif"):
                        raise ValueError(f"{origin}: misplaced preprocessor {command}")
                    outer, taken, final = conditions.pop()
                    if command == "endif":
                        active = outer
                        continue
                    if final or (command == "elsif" and not _IDENT.fullmatch(rest)):
                        raise ValueError(f"{origin}: invalid preprocessor branch")
                    enabled = command == "else" or rest in self.macros
                    conditions.append((outer, taken or enabled, command == "else"))
                    active = outer and not taken and enabled
                    continue
                if not active:
                    continue
                if command == "default_nettype" and rest in ("wire", "none"):
                    continue
                if command == "timescale":
                    units = r"(?:1|10|100)\s*(?:s|ms|us|ns|ps|fs)"
                    if not re.fullmatch(rf"{units}\s*/\s*{units}", rest):
                        raise ValueError(f"{origin}: unsupported timescale directive")
                    # No timed expressions are allowed in this RTL subset.
                    continue
                if command == "define":
                    match = re.fullmatch(r"([a-zA-Z_]\w*)(?:\s+(.*))?", rest)
                    if not match or rest.endswith("\\"):
                        raise ValueError(f"{origin}: expected a single-line object-like macro")
                    self.macros[match[1]] = match[2] or ""
                    continue
                if command == "undef" and _IDENT.fullmatch(rest):
                    self.macros.pop(rest, None)
                    continue
                if command == "include":
                    match = re.fullmatch(r'"([^"]+)"', rest)
                    if not match:
                        raise ValueError(f"{origin}: expected a literal relative include")
                    rel = Path(match[1])
                    if rel.is_absolute() or ".." in rel.parts:
                        raise ValueError(f"{origin}: unsafe relative include")
                    for base in (path.parent, *self.dirs):
                        target = (base / rel).resolve()
                        if target.is_relative_to(base.resolve()) and target.is_file():
                            self.read(target, depth + 1)
                            break
                    else:
                        raise ValueError(f"{origin}: include {rel} not found")
                    continue
            if active:
                self.tokenize(line, origin)
        if conditions:
            raise ValueError(f"{path}:{i}: unclosed preprocessor conditional")


class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens + [("", tokens[-1][1] if tokens else "end of source")]
        self.i = 0

    @property
    def token(self):
        return self.tokens[self.i][0]

    @property
    def where(self):
        return self.tokens[self.i][1]

    def error(self, message):
        raise ValueError(f"{self.where}: {message}, got {self.token!r}")

    def pop(self):
        token = self.token
        if not token:
            self.error("unexpected end of HDL")
        self.i += 1
        return token

    def take(self, token):
        if self.token == token:
            self.i += 1
            return True
        return False

    def need(self, token):
        if not self.take(token):
            self.error(f"expected {token!r}")

    def name(self):
        if not _IDENT.fullmatch(self.token) or self.token in _KEYWORDS:
            self.error("expected an identifier")
        return self.pop()

    def comma_list(self, parse, end=")"):
        items = []
        if self.take(end):
            return ()
        while True:
            items.append(parse())
            if self.take(end):
                return tuple(items)
            self.need(",")

    def concat(self, where):
        first = self.expr()
        if self.take("{"):
            parts = self.comma_list(self.expr, "}")
            if not parts:
                self.error("empty replication")
            self.need("}")
            return Expr("repeat", (first, Expr("concat", parts, where=where)), where=where)
        parts = [first]
        while self.take(","):
            parts.append(self.expr())
        self.need("}")
        return Expr("concat", tuple(parts), where=where)

    def expr(self, minimum=0):
        where = self.where
        token = self.pop()
        if token == "(":
            left = self.expr()
            self.need(")")
        elif token in _UNARY:
            left = Expr(token, (self.expr(13),), where=where)
        elif token == "{":
            left = self.concat(where)
        elif _LITERAL.fullmatch(token):
            left = Expr("lit", value=token, where=where)
        elif token.startswith("$") or (_IDENT.fullmatch(token) and token not in _KEYWORDS):
            if self.take("("):
                left = Expr("call", self.comma_list(self.expr), token, where)
            else:
                left = Expr("id", value=token, where=where)
        else:
            raise ValueError(f"{where}: expected expression, got {token!r}")
        while self.take("["):
            index = self.expr()
            if self.token in (":", "+:", "-:"):
                op = self.pop()
                left = Expr(op, (left, index, self.expr()), where=where)
            else:
                left = Expr("[]", (left, index), where=where)
            self.need("]")
        while _PRECEDENCE.get(self.token, -1) >= minimum:
            op = self.pop()
            right = self.expr(_PRECEDENCE[op] + (op != "**"))
            left = Expr(op, (left, right), where=where)
        if minimum <= 1 and self.take("?"):
            yes = self.expr()
            self.need(":")
            left = Expr("?:", (left, yes, self.expr(1)), where=where)
        return left

    def parenthesized(self):
        self.need("(")
        expr = self.expr()
        self.need(")")
        return expr

    def span(self):
        if not self.take("["):
            return None
        left = self.expr()
        self.need(":")
        right = self.expr()
        self.need("]")
        return left, right

    def declaration_type(self, role):
        direction = ""
        if role == "port":
            if self.token not in _DIRECTIONS:
                self.error("expected an ANSI port direction")
            direction = self.pop()
        param = self.pop() if self.token in _PARAMETERS else ""
        kind = self.pop() if self.token in _TYPES else "wire"
        signed = kind in ("integer", "int")
        if self.token in ("signed", "unsigned"):
            signed = self.pop() == "signed"
        packed = self.span()
        if kind in ("integer", "int"):
            if packed:
                self.error("an integer cannot have a packed width")
            packed = (Expr("lit", value="31"), Expr("lit", value="0"))
        return param or kind, direction, packed, signed

    def declarations(self, role, end):
        result = []
        spec = None
        while True:
            if spec is None or self.token in _DIRECTIONS | _PARAMETERS:
                spec = self.declaration_type(role)
            kind, direction, packed, signed = spec
            where = self.where
            name = self.name()
            unpacked = self.span()
            init = self.expr() if self.take("=") else None
            if kind in _PARAMETERS and init is None:
                self.error(f"parameter {name} needs a default")
            if role == "parameter" and kind not in _PARAMETERS:
                self.error("expected parameter keyword")
            result.append(Decl(name, kind, direction, packed, unpacked, signed, init, where))
            if self.take(end):
                return tuple(result)
            self.need(",")

    def connection(self):
        if self.token in (",", ")"):
            return "", None
        if self.take("."):
            name = self.name()
            if not self.take("("):
                return name, Expr("id", value=name, where=self.where)
            if self.take(")"):
                return name, None
            expr = self.expr()
            self.need(")")
            return name, expr
        return "", self.expr()

    def connections(self):
        self.need("(")
        values = self.comma_list(self.connection)
        names = [name for name, _ in values if name]
        if names and (len(names) != len(values) or len(set(names)) != len(names)):
            self.error("repeated or mixed named/positional connections")
        return values

    def instance(self):
        where = self.where
        module = self.pop() if self.token in _GATES else self.name()
        params = self.connections() if self.take("#") else ()
        name = "" if module in _GATES and self.token == "(" else self.name()
        ports = self.connections()
        self.need(";")
        return Instance(module, name, params, ports, where)

    def assignment(self, step=False):
        where = self.where
        prefix = self.pop() if step and self.token in ("++", "--") else None
        lhs = self.expr(14)
        if lhs.op not in ("id", "[]", ":", "+:", "-:", "concat"):
            self.error("invalid assignment destination")
        if prefix or (step and self.token in ("++", "--")):
            update = prefix or self.pop()
            rhs = Expr(update[0], (lhs, Expr("lit", value="1")), where=where)
            return Stmt("=", lhs, rhs, where=where)
        if self.token not in ("=", "<=", "+=", "-=", "*=", "|=", "&=", "^="):
            self.error("expected a procedural assignment")
        op = self.pop()
        rhs = self.expr()
        if op not in ("=", "<="):
            rhs = Expr(op[0], (lhs, rhs), where=where)
            op = "="
        return Stmt(op, lhs, rhs, where=where)

    def for_header(self):
        self.need("(")
        if self.token in ("genvar", "integer", "int"):
            self.pop()
        start = self.assignment()
        self.need(";")
        condition = self.expr()
        self.need(";")
        step = self.assignment(step=True)
        self.need(")")
        if start.kind != "=" or step.kind != "=" or start.lhs.op != "id" or step.lhs != start.lhs:
            self.error("expected a single static loop counter")
        return start, condition, step

    def statements(self, end):
        result = []
        while not self.take(end):
            result.extend(self.statement())
        return tuple(result)

    def statement(self):
        where = self.where
        if self.take(";"):
            return ()
        if self.take("begin"):
            label = self.name() if self.take(":") else ""
            body = self.statements("end")
            if self.take(":") and self.name() != label:
                self.error("mismatched statement block label")
            return body
        if self.take("if"):
            test = self.parenthesized()
            yes = self.statement()
            no = self.statement() if self.take("else") else ()
            return (Stmt("if", expr=test, body=yes, other=no, where=where),)
        if self.token in ("case", "casez", "casex"):
            kind = self.pop()
            selector = self.parenthesized()
            cases, default_seen = [], False
            while not self.take("endcase"):
                if self.take("default"):
                    if default_seen:
                        self.error("duplicate case default")
                    default_seen = True
                    self.take(":")
                    labels = ()
                else:
                    labels = self.comma_list(self.expr, ":")
                    if not labels:
                        self.error("expected a case label")
                cases.append((labels, self.statement()))
            return (Stmt(kind, expr=selector, cases=tuple(cases), where=where),)
        if self.take("for"):
            start, test, step = self.for_header()
            return (
                Stmt("for", expr=test, body=self.statement(), start=start, step=step, where=where),
            )
        if self.take("return"):
            st = Stmt("return", expr=self.expr(), where=where)
        elif self.token.startswith("$"):
            st = Stmt("call", expr=self.expr(), where=where)
        else:
            st = self.assignment()
        self.need(";")
        return (st,)

    def procedure(self):
        where = self.where
        kind = self.pop()
        event = "*" if kind == "always_comb" else ""
        clock = None
        sensitivity = ()
        if kind in ("always", "always_ff"):
            self.need("@")
            wrapped = self.take("(")
            if self.take("*"):
                event = "*"
            elif self.token in ("posedge", "negedge"):
                event = self.pop()
                clock = self.expr()
            elif wrapped and kind == "always":
                event = "explicit"
                names = [self.name()]
                while self.take("or") or self.take(","):
                    names.append(self.name())
                if len(set(names)) != len(names):
                    self.error("duplicate sensitivity list member")
                sensitivity = tuple(names)
            else:
                self.error("expected wildcard or a single clock edge")
            if wrapped:
                if self.token != ")":
                    self.error("unsupported edge or sensitivity list in event control")
                self.need(")")
        return Process(kind, event, clock, self.statement(), where, sensitivity)

    def block(self):
        if not self.take("begin"):
            return Block("", self.items_once())
        label = self.name() if self.take(":") else ""
        body = self.items_until("end")
        if self.take(":") and self.name() != label:
            self.error("mismatched generate block label")
        return Block(label, body)

    def items_once(self):
        where = self.where
        if self.token == "always_latch":
            self.error("expected always, always_ff or always_comb, no latches")
        if self.take("generate"):
            return self.items_until("endgenerate")
        if self.take("if"):
            test = self.parenthesized()
            yes = self.block()
            no = self.block() if self.take("else") else Block("", ())
            return (Generate(test, yes, no, where),)
        if self.take("for"):
            start, condition, step = self.for_header()
            return (GenerateFor(start, condition, step, self.block(), where),)
        if self.take("function"):
            self.take("automatic")
            kind, _, packed, signed = self.declaration_type("result")
            result = Decl(self.name(), kind, packed=packed, signed=signed, where=where)
            self.need("(")
            args = self.declarations("port", ")")
            self.need(";")
            return (Function(result, args, self.statements("endfunction"), where),)
        if self.token in _TYPES | _PARAMETERS:
            return self.declarations("body", ";")
        if self.take("assign"):
            target = self.expr(14)
            self.need("=")
            value = self.expr()
            self.need(";")
            return (Assign(target, value, where),)
        if self.token in _PROCEDURES:
            return (self.procedure(),)
        return (self.instance(),)

    def items_until(self, end):
        items = []
        while not self.take(end):
            items.extend(self.items_once())
        return tuple(items)

    def module(self):
        where = self.where
        self.need("module")
        name = self.name()
        parameters = ports = ()
        if self.take("#"):
            self.need("(")
            parameters = self.declarations("parameter", ")")
        if self.take("(") and not self.take(")"):
            ports = self.declarations("port", ")")
        self.need(";")
        items = self.items_until("endmodule")
        if self.take(":") and self.name() != name:
            self.error("mismatched endmodule label")
        return Module(name, parameters, ports, items, where)


def read_modules(paths, include_dirs, defines):
    units = _Sources(include_dirs, defines)
    for path in _files(paths):
        units.read(path)
    parser = _Parser(units.tokens)
    result = {}
    while parser.token:
        module = parser.module()
        if module.name in result:
            raise ValueError(f"{module.where}: duplicate module {module.name!r}")
        result[module.name] = module
    if not result:
        raise ValueError("no modules in native RTL sources")
    return result
