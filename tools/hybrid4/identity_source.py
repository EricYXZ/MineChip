"""Rename an RTL closure without editing formal labels owned by external cells.

An instance's expressions are local even when its formal port labels belong
to a library. Use the parser's instance origins, never a list of special
module, parameter or signal names. Preserve the exact spelling of comments,
literals and newline sequences. Expand shorthand only when the two sides
must receive different spellings.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from rededa.frontend import reference_rtl_parse as sv
from rededa.frontend.reference_rtl_syntax import _COMMENTS, _strip, _TOKEN
from tools.weave3_identity import declared, rename, TOKEN
from tools.weave3_micro.meter import require


def _items(items):
    for item in items:
        if isinstance(item, sv.GenerateFor):
            yield item
            yield from _items(item.body.items)
        elif isinstance(item, sv.Generate):
            yield from _items(item.yes.items)
            yield from _items(item.no.items)
        elif isinstance(item, sv.Instance):
            yield item


def scope(files):
    modules = sv.parse_modules(files)
    names = set(declared(tuple(modules.values())))
    external = defaultdict(list)
    for module in modules.values():
        for item in _items(module.items):
            if isinstance(item, sv.GenerateFor):
                # The parser represents an inline genvar as an assignment.
                if item.start.lhs.op == "id":
                    names.add(item.start.lhs.value)
            elif item.module not in modules:
                path, line, col = item.where.rsplit(":", 2)
                external[Path(path)].append((int(line), int(col), item))
    require(set(external) <= {p.resolve() for p in files}, "instance outside the source closure")
    return names, external


def _labels(text, instances):
    if not instances:
        return {}
    stripped = _COMMENTS.sub(_strip, text)
    lines = stripped.splitlines(keepends=True)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))
    protected = {}
    for line, col, instance in instances:
        pos = starts[line - 1] + col - 1 + int(line == 1 and text.startswith("\ufeff"))
        words = _TOKEN.finditer(stripped, pos)
        initial = next(words)
        require(initial.start() == pos and initial[0] == instance.module,
                "external instance must resolve to its literal declaration")
        protected[pos] = False
        labels = []
        for word in words:
            if word[0] == ";":
                break
            if word[0] != ".":
                continue
            name = next(words)
            labels.append(name[0])
            protected[name.start()] = next(words)[0] != "("
        else:
            raise ValueError("unterminated library instance")
        require(labels == [k for k, _ in (*instance.parameters, *instance.ports) if k],
                "selected labels differ from parsed library interface")
    return protected


def transform(path, mapping, inverse, instances):
    raw = path.read_bytes()
    if not instances:
        result = rename(raw, mapping)
        require(rename(result, inverse) == raw, "renaming is not reversible")
        return result
    before = raw.decode("utf8")
    labels = _labels(before, instances)
    expanded = {}

    def translate(token):
        name = token[0]
        if token.start() not in labels:
            return mapping.get(name, name)
        if labels[token.start()] and name in mapping:
            expanded[token.start()] = f"{name}({name})"
            return f"{name}({mapping[name]})"
        return name

    result = TOKEN.sub(translate, before).encode("utf8")
    expected = TOKEN.sub(lambda m: expanded.get(m.start(), m[0]), before).encode("utf8")
    require(rename(result, inverse) == expected, "library renaming is not reversible")
    return result
