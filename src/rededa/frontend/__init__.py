"""RTL frontends. The optional Slang parser is loaded only on request.

Use rededa.frontend.native for MineChip HDL. The old frontend.elaborate and
frontend.Design symbols still refer to Slang, as they did before packaging.
"""

from importlib import import_module

from ..rtl import trim as trim

__all__ = ["Design", "Frame", "elaborate", "trim"]


def __getattr__(name):
    if name in {"Design", "Frame", "elaborate", "_sources", "_options"}:
        return getattr(import_module(".slang", __name__), name)
    raise AttributeError(name)
