"""Shared, entirely inline pixel UI for all MineChip chip and library views."""

from __future__ import annotations
import base64
from functools import lru_cache

from minechip.paths import WEB as HERE


@lru_cache(maxsize=1)
def resources():
    icons = [
        (HERE / name).read_text(encoding="utf8").strip()
        for name in ("minechip-mark.svg", "minechip-wordmark.svg")
    ]
    mark = '<span class="mc-logo" role="img" aria-label="MineChip">' + "".join(icons) + "</span>"
    return {
        "__MC_BRAND__": mark,
        "__MC_SKIN__": (HERE / "minechip-view.css").read_text(encoding="utf8"),
        "__MC_ICON__": "data:image/svg+xml;base64," + base64.b64encode(icons[0].encode()).decode(),
        "__FONT__": base64.b64encode((HERE / "MineChipUI.woff2").read_bytes()).decode(),
        "__LICENSE__": (HERE / "MineChip-LICENSE.txt")
        .read_text(encoding="utf8")
        .replace("--", "–"),
    }


def matches_saved_view(actual: bytes, expected: bytes) -> bool:
    """Accept a frozen pixel catalogue generated with an earlier bundled typeface.

    No page markup, code, data or arbitrary substitute font may differ. Legacy
    libraries keep both their original manifest and the original signed page.
    """
    if actual == expected:
        return True
    import hashlib

    prefix = b"data:font/woff2;base64,"
    current = resources()["__FONT__"].encode("ascii")
    start = expected.find(prefix + current)
    if start < 0 or actual[: start + len(prefix)] != expected[: start + len(prefix)]:
        return False
    start += len(prefix)
    end = actual.find(b")", start)
    if end < start or end - start > 128 * 1024:
        return False
    try:
        saved = base64.b64decode(actual[start:end], validate=True)
    except ValueError:
        return False
    if hashlib.sha256(saved).hexdigest() not in {
        "88251074e40166e7a97d479035e2ff4e5d8ed15facbb6cc6add0155bc0020cef",
        "df85241b06f09a54c95ec41564bdc6077fa104d79f5e941e002f1d3a7e4d2da0",
        "6104910619226b25089e79ae5ce719cae1dd71443554a6b6c4edd9b3e7edde6f",
        "ae942c3c8e8d32bd9c0c7a413d3418a1389aa389fa23d1158a1852d5b9455406",
    }:
        return False
    return (
        base64.b64encode(saved) == actual[start:end]
        and actual[end:] == expected[start + len(current) :]
    )


def inline(template):
    """Expand trusted local templates before inserting any design-derived text."""
    for label, text in resources().items():
        template = template.replace(label, text)
    return template


@lru_cache(maxsize=2)
def _texture(bricks):
    """Small, repeating stone faces drawn locally. No external resource requests."""
    from random import Random

    rng = Random(2604)
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48" width="144" height="144" shape-rendering="crispEdges">'
    ]
    for n in range(280):
        color = "white" if n % 2 else "black"
        parts.append(
            f'<rect x="{rng.randrange(48)}" y="{rng.randrange(48)}" width="{rng.randint(1, 3)}" height="{rng.randint(1, 2)}" fill="{color}" opacity=".035"/>'
        )
    if bricks:
        for y in range(0, 48, 8):
            offset = 8 if y % 16 else 0
            for x in range(-offset, 48, 16):
                parts.append(f'<path d="M{x} {y}h16v1h-15v6h-1Z" fill="white" opacity=".07"/>')
                parts.append(f'<path d="M{x} {y + 7}h15v-7h1v8h-16Z" fill="black" opacity=".23"/>')
    svg = "".join(parts) + "</svg>"
    return "url(data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode() + ")"


def device(template):
    """Use the same bundled pixel type, identity and recessed controls as the inspector."""
    theme = (HERE / "device.css").read_text(encoding="utf8")
    pattern = ":root{--slatePattern:" + _texture(True) + ";--facePattern:" + _texture(False) + "}"
    return inline(template.replace("__DEVICE_THEME__", pattern + theme))
