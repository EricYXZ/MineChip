"""Discover optional demo commands and photo recipes shipped with the application.

Only the read-only package catalog is consulted. RTL projects and exported
worlds cannot register code or override the standard compiler commands.
"""

from functools import cache
import importlib.util
import json

from .paths import ROOT, examples


@cache
def catalog():
    directory = examples(ROOT)
    registry = directory / "commands.json"
    if not registry.is_file():
        return {}
    return json.loads(registry.read_bytes())


def names(kind):
    return tuple(catalog().get(kind, ()))


@cache
def handler(kind, key):
    entry = catalog().get(kind, {}).get(key)
    if entry is None:
        return None
    directory = examples(ROOT).resolve()
    source = (directory / entry["source"]).resolve()
    if not source.is_relative_to(directory) or source.suffix != ".py":
        raise ValueError("invalid installed command source")
    spec = importlib.util.spec_from_file_location(f"_minechip_{kind}_{key}", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, entry["function"])
