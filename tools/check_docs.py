"""Check current user guides against the shipping engine and target profiles."""

from __future__ import annotations

import re
from pathlib import Path

from rededa.export.profiles import PROFILES

ROOT = Path(__file__).resolve().parents[1]
CURRENT = ("cells", "memory-pdk", "verify", "redstone-algorithms")
OUTDATED = re.compile(
    r"默认(?:直接)?(?:需要|使用|依赖|用)[^。\n]{0,36}(?:Yosys|Z3|z3-solver)"
    r"|生成时需要[^。\n]{0,50}Yosys|所有夹具都经过独立 Yosys|都需要本机可调用的 Yosys"
)


def check(root=ROOT):
    issues = []
    for name in CURRENT:
        path = root / "docs" / (name + ".md")
        text = path.read_text(encoding="utf-8-sig")
        if "redproof-native" not in text:
            issues.append(f"{path.name} does not identify the native proof engine")
        for number, line in enumerate(text.splitlines(), 1):
            if OUTDATED.search(line):
                issues.append(f"{path.name}:{number} outdated default toolchain description")
    guide = (root / "docs/implementation.md").read_text(encoding="utf-8-sig")
    for p in PROFILES.values():
        pack = f"{p.pack_format}.0" if p.pack_format >= 82 else str(p.pack_format)
        columns = (
            p.java,
            str(p.data_version),
            pack,
            "\x60" + "/".join(p.palette) + "\x60",
            "有" if p.copper_bulbs else "无",
            "有" if p.strict else "无",
        )
        if "| " + " | ".join(columns) + " |" not in guide:
            issues.append(f"implementation.md has a missing or stale row for Java {p.java}")
    return issues


def main():
    issues = check()
    if issues:
        raise SystemExit("\n".join(issues))
    print(f"PASS | {len(CURRENT)} native engine guides | {len(PROFILES)} target profiles")


if __name__ == "__main__":
    main()
