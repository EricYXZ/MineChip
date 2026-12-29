"""Regenerate the WPF UI subset of the bundled OFL typeface (fontTools + Brotli)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src/minechip/web"
APP = ROOT / "desktop/MineChip.Desktop"


def main():
    from fontTools import subset
    from fontTools.ttLib import TTFont

    labels = set(chr(n) for n in range(32, 127))
    for pattern in ("*.cs", "*.xaml", "Views/*.cs", "Services/*.cs"):
        for p in sorted(APP.glob(pattern)):
            labels.update(p.read_text(encoding="utf8"))
    for p in sorted(WEB.glob("*.html")):
        labels.update(p.read_text(encoding="utf8"))
    font = TTFont(WEB / "MineChip.woff2", recalcTimestamp=False)
    options = subset.Options()
    options.name_IDs = ["*"]
    options.name_languages = ["*"]
    build = subset.Subsetter(options=options)
    build.populate(text="".join(sorted(labels)))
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
    where = APP / "Fonts" / "MineChipPixel.ttf"
    where.parent.mkdir(exist_ok=True)
    font.flavor = None
    font.save(where)
    print(f"{where.name} | {len(font.getBestCmap())} characters | {where.stat().st_size:,} bytes")


if __name__ == "__main__":
    main()
