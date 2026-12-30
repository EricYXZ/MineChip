"""Determine a design root and its source closure from module declarations."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re

from . import reference_rtl_parse as sv


def _references(items):
    for item in items:
        if isinstance(item, sv.Instance):
            yield item.module
        elif isinstance(item, sv.Generate):
            yield from _references(item.yes.items)
            yield from _references(item.no.items)
        elif isinstance(item, sv.GenerateFor):
            yield from _references(item.body.items)


def _index(directory):
    """Index declarations only. Unrelated HDL must never be elaborated or archived."""
    result = defaultdict(list)
    for path in sorted(directory.iterdir()):
        if path.suffix.lower() not in (".sv", ".v") or path.is_symlink() or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            continue
        text = re.sub(r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"', " ", text, flags=re.S)
        for name in set(re.findall(r"\bmodule\s+([A-Za-z_]\w*)\b", text)):
            result[name].append(path)
    return result


def resolve(files, *, top=None, include_dirs=(), defines=()):
    """Follow an unambiguous hierarchy, including dependencies of a lone RTL file.

    An explicit compilation unit list remains closed. A name collision among
    sibling sources is an error, never an implicit file-order preference.
    """
    files = list(map(Path, files))
    modules = sv.parse_modules(files, include_dirs=include_dirs, defines=defines)
    used = {ref for module in modules.values() for ref in _references(module.items)}
    if not top:
        roots = [name for name in modules if name not in used]
        if len(roots) != 1:
            raise ValueError("expected one uninstantiated top module, use --top to select from "
                             + ", ".join(roots))
        top = roots[0]
    if len(files) != 1 or top not in modules:
        return files, top
    pending, seen, index = [top], set(), None
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        if name not in modules:
            if index is None:
                index = _index(files[0].parent)
            matches = index.get(name, ())
            if len(matches) > 1:
                raise ValueError(f"ambiguous module {name}, supply an explicit source list")
            if not matches or matches[0] in files:
                # Library macros are bound by the memory compiler.
                continue
            files.append(matches[0])
            modules = sv.parse_modules(files, include_dirs=include_dirs, defines=defines)
            if name not in modules:
                continue
        pending.extend(reversed(list(_references(modules[name].items))))
    return files, top
