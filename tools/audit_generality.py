"""Reject design-dependent dispatch in the compiler and packaged front ends."""

from __future__ import annotations

import ast
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
CORE = ("src/rededa", "src/minechip")
CODE = {".py", ".java", ".cpp", ".h", ".hpp", ".ps1", ".js", ".ts", ".html"}
# Regressions that previously occurred in production code. The AST rules
# below independently catch new and renamed examples.
_KNOWN = re.compile(
    r"(?i)(?<!\w)(?:pico_board|picorv32(?:_redstone)?|vex_(?:flash8|rom8|snake|well8)|"
    r"serv_(?:falling(?:_compact)?|well8|counter|compact|beacon|hybrid|wall|top)|"
    r"cpu\.(?:cpuregs|mem_addr|iBus_cmd_rData_pc)|serial_stack|behavioral_cpu|"
    r"digit_history|full_adder|comet_board|bcd_counter|traffic_lights|fib_cpu)(?!\w)"
)
_GRID = re.compile(
    r"[\[(]\s*(?:157\s*,\s*151\s*,\s*28|160\s*,\s*150\s*,\s*28|"
    r"161\s*,\s*151\s*,\s*30|166\s*,\s*159\s*,\s*28)\s*[\])]"
)
_IDENTITY = {
    "top", "top_name", "top_module", "module_name", "module", "instance_name",
    "instance", "signal_name", "signal", "net_name", "port_name", "rtl_name", "design_name",
}
_FILES = {"filename", "file_name", "rtl_file", "source_file", "stem", "basename"}
_PRIMITIVES = {
    "buf", "not", "and", "nand", "or", "nor", "xor", "xnor",
    "minechip_", "rededa_",
    *(f"{prefix}_{kind}" for prefix in ("minechip", "rededa")
      for kind in ("rom", "sram", "sram_1r1w", "sram_2r1w")),
}
_RTL = re.compile(r"(?i)\.(?:svh?|v|vh|asm|s|memh?|hex)$")


# Inline scripts, front-ends and native tools can bypass Python entirely.
# Match identity comparisons in either order, including Java-style calls.
_FOREIGN_KEY = (
    r"(?:\b(?:top(?:_?name|_?module)?|module_?name|instance(?:_?name)?|"
    r"signal(?:_?name)?|net_?name|port_?name|design_?name|rtl_?name|filename|stem)\b"
    r"|\[\s*['\"](?:top|module|instance|signal|filename)['\"]\s*\])"
)
_LITERAL = r"""['"][A-Za-z_$][\w.$/\\-]*['"]"""
_FOREIGN_DISPATCH = re.compile(
    rf"(?:{_FOREIGN_KEY}\s*(?:(?:===?|!==?|-(?:eq|ne|in))\s*{_LITERAL}"
    rf"|\.(?:equals(?:IgnoreCase)?|startsWith|endsWith|includes)\s*\(\s*{_LITERAL})"
    rf"|{_LITERAL}\s*(?:(?:===?|!==?)\s*|\.equals\s*\(\s*){_FOREIGN_KEY})",
    re.I,
)
_FOREIGN_GRID = re.compile(
    r"\b(?:grids?|candidates|frames)\b\s*[:=]\s*[\[{]\s*[\[({]?\s*"
    r"\d+\s*,\s*\d+\s*,\s*\d+\s*[\])}]", re.I
)


def _kind(node):
    """Classify selectors, also through normalized strings and metadata reads."""
    if isinstance(node, ast.Name):
        name = node.id
    elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        name = node.slice.value
        if name == "name" and isinstance(node.value, ast.Name) and node.value.id in {
            "signal", "inst", "instance", "port", "pin", "net", "module",
        }:
            return "identity"
    elif isinstance(node, ast.Attribute):
        name = node.attr
        if name == "name" and isinstance(node.value, ast.Name):
            if node.value.id in {"signal", "inst", "instance", "pin", "port", "net", "module"}:
                return "identity"
        if name in {"name", "filename"}:
            return "filename"
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr in {"lower", "upper", "casefold", "strip", "removeprefix", "removesuffix"}:
            return _kind(node.func.value)
        if node.func.attr != "get" or not node.args or not isinstance(node.args[0], ast.Constant):
            return None
        name = node.args[0].value
    else:
        return None
    if name in _IDENTITY:
        return "identity"
    if name == "filename":
        return "filename"
    if name in _FILES:
        return "file"
    return None


def _strings(node, constants):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.Name):
        return constants.get(node.id, set())
    if isinstance(node, (ast.List, ast.Tuple, ast.Set, ast.Dict)):
        entries = node.keys if isinstance(node, ast.Dict) else node.elts
        return set().union(*(_strings(x, constants) for x in entries))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return {x + y for x in _strings(node.left, constants) for y in _strings(node.right, constants)}
    return set()


def _triple(node):
    return (isinstance(node, (ast.List, ast.Tuple)) and len(node.elts) == 3
            and all(isinstance(v, ast.Constant) and type(v.value) is int and v.value > 0
                    for v in node.elts))


def scan(name, source):
    """Return line-numbered findings, without importing or executing audited code."""
    issues = set()
    for i, line in enumerate(source.splitlines(), 1):
        for regex, reason in ((_KNOWN, "known design identifier"), (_GRID, "fixed grid")):
            if regex.search(line):
                issues.add((i, reason))
        if not name.endswith(".py"):
            if _FOREIGN_DISPATCH.search(line):
                issues.add((i, "literal identity dispatch"))
            if _FOREIGN_GRID.search(line):
                issues.add((i, "fixed grid"))
    if name.endswith(".py"):
        tree = ast.parse(source, filename=name)
        constants = {}
        selector_aliases = {}
        for block in ast.walk(tree):
            # Follow the bound name in a loop or comprehension over design
            # terminals, even when it is just called 'k' or 'name'.
            if not isinstance(block, (ast.For, ast.comprehension)):
                continue
            collection = block.iter
            if isinstance(collection, ast.Call) and isinstance(collection.func, ast.Attribute):
                if collection.func.attr not in {"keys", "items"}:
                    continue
                collection = collection.func.value
            if (not isinstance(collection, ast.Attribute)
                    or collection.attr not in {"inputs", "outputs", "signals", "state_bits",
                                              "instances", "modules", "nets", "ports"}):
                continue
            target = block.target
            if isinstance(target, (ast.Tuple, ast.List)) and target.elts:
                target = target.elts[0]
            if not isinstance(target, ast.Name):
                continue
            regions = block.body if isinstance(block, ast.For) else block.ifs
            for region in regions:
                for use in ast.walk(region):
                    if isinstance(use, ast.Name) and use.id == target.id:
                        selector_aliases[use] = "identity"
        for item in ast.walk(tree):
            if isinstance(item, (ast.Assign, ast.AnnAssign)):
                targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        if values := _strings(item.value, constants):
                            constants.setdefault(target.id, set()).update(values)
                        if "grid" in target.id.lower() and _triple(item.value):
                            issues.add((item.lineno, "fixed grid"))
                if (isinstance(item.value, (ast.List, ast.Tuple, ast.Set))
                        and len(item.value.elts) > 1 and all(map(_triple, item.value.elts))
                        and any(re.search("grid|candidate|frame", ast.unparse(t), re.I) for t in targets)):
                    issues.add((item.lineno, "fixed grid table"))

        def check(key, value, line):
            kind = selector_aliases.get(key) or _kind(key)
            if not kind:
                return
            values = _strings(value, constants) - {""}
            if key in selector_aliases:
                # Reserved by the strength-language parser before elaboration.
                values.discard("__mc_")
            if ((isinstance(key, ast.Attribute) and key.attr == "module")
                    or (isinstance(key, ast.Name) and key.id == "module")):
                # Verilog gate primitives and the public PDK are part of the
                # input language. No user module belongs to this vocabulary.
                values -= _PRIMITIVES
            if values and (kind != "filename" or any(map(_RTL.search, values))):
                issues.add((line, f"literal {kind} dispatch"))

        for item in ast.walk(tree):
            if isinstance(item, ast.Compare):
                left = item.left
                for op, right in zip(item.ops, item.comparators, strict=True):
                    if isinstance(op, (ast.Eq, ast.NotEq, ast.In, ast.NotIn)):
                        check(left, right, item.lineno)
                        check(right, left, item.lineno)
                    left = right
            elif isinstance(item, ast.Call) and isinstance(item.func, ast.Attribute) and item.args:
                if item.func.attr in {"startswith", "endswith"}:
                    check(item.func.value, item.args[0], item.lineno)
                elif item.func.attr == "get":
                    check(item.args[0], item.func.value, item.lineno)
            elif isinstance(item, ast.Subscript):
                check(item.slice, item.value, item.lineno)
            elif isinstance(item, ast.Match):
                for case in item.cases:
                    for part in ast.walk(case.pattern):
                        if isinstance(part, ast.MatchValue):
                            check(item.subject, part.value, part.lineno)
    return [f"{name}:{line}: {reason}" for line, reason in sorted(issues)]


def audit(root=ROOT):
    files = sorted(p for folder in CORE for p in (root / folder).rglob("*")
                   if p.is_file() and p.suffix.lower() in CODE)
    if not files or not all((root / folder).is_dir() for folder in CORE):
        raise ValueError("compiler source tree is missing")
    findings = []
    for p in files:
        findings.extend(scan(p.relative_to(root).as_posix(), p.read_text(encoding="utf-8-sig")))
    if findings:
        raise ValueError("\n".join(findings))
    return len(files)


if __name__ == "__main__":
    print(f"PASS | {audit()} compiler and interface files checked")
