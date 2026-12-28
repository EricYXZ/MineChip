"""Match a standalone example to its actual sealed single-file compilation unit."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


def signed_example(folder: Path, original: Path, reason: str) -> bytes:
    """Only Studio's exact line-ending conversion is allowed at the editor boundary.

    The signed file and proof input always have to be byte-for-byte identical.
    Return the *compiled* bytes so the proof digest is never normalized.
    """
    submitted = (folder / "input.sv").read_bytes()
    gold = folder / "formal/rtl/gold.sv"
    if submitted != gold.read_bytes():
        raise ValueError(reason)
    reference = original.read_bytes()
    path = folder / "recipe.json"
    # Older measurement-only bundles have no recipe. They can qualify
    # only through the original byte-for-byte rule, never normalization.
    recipe = json.loads(path.read_bytes()) if path.is_file() else {}
    if recipe.get("files") != ["source.sv"]:
        if submitted != reference or (folder / "source.sv").exists():
            raise ValueError(reason)
        return submitted
    manifest = json.loads((gold.parent / "manifest.json").read_bytes())
    units = manifest.get("units")
    if (
        submitted not in (reference, reference.replace(b"\r\n", b"\n"))
        or (folder / "source.sv").read_bytes() != submitted
        or manifest.get("roots") != ["gold.sv"]
        or not isinstance(units, list)
        or len(units) != 1
        or units[0].get("id") != "gold.sv"
        or units[0].get("name") != "source.sv"
        or units[0].get("bytes") != len(submitted)
        or units[0].get("sha256") != hashlib.sha256(submitted).hexdigest()
    ):
        raise ValueError(reason)
    return submitted
