"""Shared, entirely inline pixel UI for all MineChip chip and library views."""
from __future__ import annotations
import base64
from functools import lru_cache

from minechip.paths import WEB as HERE


@lru_cache(maxsize=1)
def resources():
    icons = [(HERE/name).read_text(encoding="utf8").strip() for name in
             ("minechip-mark.svg","minechip-wordmark.svg")]
    mark='<span class="mc-logo" role="img" aria-label="MineChip">'+''.join(icons)+'</span>'
    return {
        "__MC_BRAND__":mark,
        "__MC_SKIN__":(HERE/"minechip-view.css").read_text(encoding="utf8"),
        "__MC_ICON__":"data:image/svg+xml;base64,"+base64.b64encode(icons[0].encode()).decode(),
        "__FONT__":base64.b64encode((HERE/"MineChipUI.woff2").read_bytes()).decode(),
        "__LICENSE__":(HERE/"MineChip-LICENSE.txt").read_text(encoding="utf8").replace("--","–")
    }


def inline(template):
    """Expand trusted local templates before inserting any design-derived text."""
    for label,text in resources().items():
        template=template.replace(label,text)
    return template
