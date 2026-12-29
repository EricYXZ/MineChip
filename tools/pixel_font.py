"""Rebuild the bundled OFL UI font for WPF, or for offline pages with --web.

Requires fontTools and Brotli. Both cuts are made from the original WOFF2.
"""

import argparse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src/minechip/web"
APP = ROOT / "desktop/MineChip.Desktop"


def characters(web):
    labels = set(chr(n) for n in range(32, 127))
    files = list(WEB.glob("*.html"))
    if web:
        # Retain Latin-1, arrows, box drawing and symbols used by older reports.
        for lo, hi in ((0xA0, 0x100), (0x2190, 0x21A0), (0x2500, 0x2600)):
            labels.update(map(chr, range(lo, hi)))
        # Historical text retained by the original web cut, even when newer
        # templates no longer use these three characters.
        labels.update("做天聊")
        files.extend(WEB.glob("*.css"))
        # The templates also show labels and diagnostics created by Python.
        for package in ("rededa", "minechip"):
            files.extend((ROOT / "src" / package).rglob("*.py"))
    else:
        for pattern in ("*.cs", "*.xaml", "Views/*.cs", "Services/*.cs"):
            files.extend(APP.glob(pattern))
    for p in sorted(files):
        labels.update(p.read_text(encoding="utf8"))
    return "".join(sorted(labels))


def main(argv=None):
    from fontTools import subset
    from fontTools.ttLib import TTFont

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--web", action="store_true", help="generate MineChipUI.woff2 only")
    parser.add_argument("--check", action="store_true", help="check glyph coverage without writing")
    args = parser.parse_args(argv)
    font = TTFont(WEB / "MineChip.woff2", recalcTimestamp=False)
    where = WEB / "MineChipUI.woff2" if args.web else APP / "Fonts" / "MineChipPixel.ttf"
    labels = characters(args.web)
    if args.check:
        with TTFont(where) as installed:
            available = installed.getBestCmap()
            missing = set(map(ord, labels)).intersection(font.getBestCmap()).difference(available)
            if missing:
                raise SystemExit(f"{where.name} missing " + "".join(map(chr, sorted(missing))))
            print(f"PASS | {where.name} | {len(available)} characters")
        return
    options = subset.Options()
    options.name_IDs = ["*"]
    options.name_languages = ["*"]
    build = subset.Subsetter(options=options)
    build.populate(text=labels)
    build.subset(font)
    name = "MineChip Pixel UI"
    names = {
        1: name,
        2: "Regular",
        3: name + " Regular",
        4: name,
        6: "MineChipPixelUI-Regular",
        16: name,
        17: "Regular",
    }
    table = font["name"]
    for num, replacement in names.items():
        table.removeNames(nameID=num)
        table.setName(replacement, num, 3, 1, 0x409)
    where.parent.mkdir(exist_ok=True)
    font.flavor = "woff2" if args.web else None
    font.save(where)
    print(f"{where.name} | {len(font.getBestCmap())} characters | {where.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
