"""Generate a fresh, offline 26.4 flat test world from declarative test settings."""

import json
import math
import sys
import time
from pathlib import Path

import nbtlib as n


def layout_metadata(path):
    """Avoid materializing a several-hundred-thousand-element block list.

    The compiler's pretty printer writes 'blocks' as the last top-level
    property. A compact or externally generated JSON falls back to json.load.
    """
    with path.open(encoding="utf-8-sig") as f:
        prefix = []
        for line in f:
            if line.rstrip() == '  "blocks": [':
                data = json.loads("".join(prefix).rstrip().rstrip(",") + "}")
                if "top" in data and "spawn" in data and "low" in data:
                    # Some showcase writers append camera metadata after the
                    # block array. Retain those properties without parsing the
                    # array into millions of Python objects.
                    for end in f:
                        if end.rstrip() == "  ],":
                            return json.loads("".join(prefix) + f.read())
                        if end.rstrip() == "  ]":
                            return data
                break
            prefix.append(line)
        f.seek(0)
        return json.load(f)


DATA_VERSION = 5136
TEMPLATE = Path(__file__).with_name("flat.snbt")


def create(dest: Path, build: Path):
    """Create blank Java metadata. Chunks are placed by the probe at runtime."""
    create_flat(dest, layout_metadata(build / "layout.json"))


def create_flat(dest: Path, settings: dict, *, version="26.4", data_version=DATA_VERSION):
    """Write metadata for a new flat world, never replace an existing save."""
    spawn = list(settings["spawn"])
    if "low" in settings:
        low = settings["low"]
        bottom = int(low["y"] if isinstance(low, dict) else low[1])
    else:
        bottom = min((row[1] for row in settings.get("blocks", [])), default=59)
    if bottom < -64 or bottom > 319:
        raise ValueError(f"layout starts outside Java {version} build height at Y={bottom}")
    # Any low storage or routing deck needs the same one-block air halo
    # inspected by Anvil. The normal Y=58 gallery floor remains unchanged.
    surface = min(58, max(-64, bottom - 2))
    if surface < 58 and spawn[1] == 59:
        spawn[1] = surface + 1
    title = settings.get("world_name", "MineChip  ·  " + settings["top"] + f"  |  Java {version}")
    yaw, pitch = float(settings.get("yaw", 90)), float(settings.get("pitch", 0))
    if not math.isfinite(yaw) or not -90 <= pitch <= 90:
        raise ValueError("invalid spawn yaw or pitch")
    level = n.Compound(
        {
            "DataVersion": n.Int(data_version),
            "Version": n.Compound(
                {
                    "Snapshot": n.Byte(0),
                    "Series": n.String("main"),
                    "Id": n.Int(data_version),
                    "Name": n.String(version),
                }
            ),
            "version": n.Int(19133),
            "version_history": n.List[n.Int]([data_version]),
            "difficulty_settings": n.Compound(
                {
                    "difficulty": n.String("peaceful"),
                    "hardcore": n.Byte(0),
                    "locked": n.Byte(0),
                }
            ),
            "GameType": n.Int(1),
            "initialized": n.Byte(1),
            "allowCommands": n.Byte(1),
            "LevelName": n.String(title),
            "LastPlayed": n.Long(int(time.time() * 1000)),
            "Time": n.Long(0),
            "spawn": n.Compound(
                {
                    "pos": n.IntArray(spawn),
                    "dimension": n.String("minecraft:overworld"),
                    "yaw": n.Float(yaw),
                    "pitch": n.Float(pitch),
                }
            ),
        }
    )
    template = n.parse_nbt(TEMPLATE.read_text(encoding="utf8"))
    generation = template["world_gen_settings"]
    overworld = generation["dimensions"]["minecraft:overworld"]
    layers = overworld["generator"]["settings"]["layers"]
    if surface == -64:
        del layers[1]
    else:
        layers[1]["height"] = n.Int(surface + 64)
    outputs = {
        "game_rules": template["game_rules"],
        "world_gen_settings": generation,
        "world_clocks": n.Compound(
            {
                "minecraft:overworld": n.Compound({"total_ticks": n.Long(3000)}),
                "minecraft:the_end": n.Compound({"total_ticks": n.Long(0)}),
            }
        ),
        "weather": n.Compound(
            {
                "rain_time": n.Int(120000),
                "raining": n.Byte(0),
                "thunder_time": n.Int(120000),
                "thundering": n.Byte(0),
                "clear_weather_time": n.Int(0),
            }
        ),
    }
    dest.mkdir(parents=True, exist_ok=False)
    data = dest / "data/minecraft"
    data.mkdir(parents=True)
    for name, values in outputs.items():
        n.File({"data": values, "DataVersion": n.Int(data_version)}, gzipped=True).save(
            data / (name + ".dat")
        )
    n.File({"Data": level}, gzipped=True).save(dest / "level.dat")


if __name__ == "__main__":
    create(Path(sys.argv[1]), Path(sys.argv[2]))
