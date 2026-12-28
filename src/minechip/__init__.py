"""MineChip public API. Older RedstoneEDA artifacts remain readable."""

from importlib import import_module

__version__ = "2.1.0"
_EXPORTS = {
    "build": ("rededa", "build"),
    "export_hardware": ("rededa.delivery", "export"),
    "verify_hardware": ("rededa.delivery", "audit"),
    "burn": ("minechip.flash", "burn"),
    "MemorySpec": ("rededa.macrogen", "Spec"),
    "generate_macro": ("rededa.macrogen", "generate"),
    "generate_library": ("rededa.macrogen", "library"),
    "Options": ("rededa.optimize", "Options"),
    "signoff": ("rededa.closure", "certify"),
}
__all__ = list(_EXPORTS)


def __getattr__(name):
    if name not in _EXPORTS:
        raise AttributeError(name)
    module, target = _EXPORTS[name]
    return getattr(import_module(module), target)
