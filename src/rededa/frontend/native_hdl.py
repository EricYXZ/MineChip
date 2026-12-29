"""Compatibility imports for callers using the original native HDL module."""

from ..frontend import native as _native
from ..frontend.native import (
    LIMIT,
    Array,
    Pin,
    Synthesis,
    Word,
    array_at,
    elaborate,
    error,
    is_static,
    literal,
    mapping,
    num,
    unknown,
    width,
)

__all__ = [
    "LIMIT", "Array", "Pin", "Synthesis", "Word", "array_at", "elaborate",
    "error", "is_static", "literal", "mapping", "num", "unknown", "width",
]


def __getattr__(name):
    return getattr(_native, name)
