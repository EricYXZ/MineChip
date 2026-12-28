"""Package data is read-only. Keep generated files in the user's workspace."""

from __future__ import annotations

import os
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
SOURCE = PACKAGE.parent
PDK = PACKAGE / "pdk"
WEB = PACKAGE / "web"
LAB = PACKAGE / "lab"
NATIVE = SOURCE / "rededa" / "native"
PROCESS = PDK / "weave26.json"


def checkout():
    """An editable installation or unpacked kit owns a local build tree."""
    if SOURCE.name == "src" and (SOURCE.parent / "pyproject.toml").is_file():
        return SOURCE.parent
    return None


def workspace():
    """For an installed wheel, use the caller's directory unless overridden."""
    value = os.getenv("MINECHIP_WORKSPACE")
    if value:
        return Path(value).expanduser().resolve()
    return checkout() or Path.cwd().resolve()


ROOT = workspace()


def examples(root):
    """Read checkout templates or the HDL files embedded in a wheel."""
    if root != ROOT:
        return root / "examples"
    source = checkout()
    if source is not None:
        return source / "examples"
    return PACKAGE / "templates"


def desktop_mode():
    """Native clients render directly from physical data and need no HTML artifacts."""
    return os.getenv("MINECHIP_DESKTOP") == "1"


def web_assets(root):
    """Allow isolated test/packaging roots to supply their own application assets."""
    if root != ROOT:
        return root / "src/minechip/web"
    return WEB
