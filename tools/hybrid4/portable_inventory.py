"""Read-only integrity check for the extracted handoff. Standard library only.

The independently distributed ZIP digest is still the trust anchor. This
checks each listed file after extraction, including the construction kits,
reports, player, source and evidence. Never follow a replacement directory.
"""

from __future__ import annotations

import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import stat


def _need(ok, message):
    if not ok:
        raise ValueError(message)


def _unique(pairs):
    result = {}
    for key, item in pairs:
        _need(key not in result, "duplicate inventory key")
        result[key] = item
    return result


def _plain(root, name):
    parts = PurePosixPath(name).parts
    _need(parts and not PureWindowsPath(name).anchor and "\\" not in name and ":" not in name
          and name == "/".join(parts) and all(
              x != ".." and not x.endswith((".", " ")) and
              not re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9]", x.split(".")[0].upper())
              for x in parts), "invalid inventory path")
    path = root
    for i, part in enumerate(parts):
        path /= part
        info = path.lstat()
        ordinary = stat.S_ISREG if i + 1 == len(parts) else stat.S_ISDIR
        _need(ordinary(info.st_mode) and
              not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
              f"redirected or unexpected file type: {name}")
    return path


def check(root, *, expected=None):
    root = Path(root).resolve(strict=True)
    content = _plain(root, "inventory.json").read_bytes()
    stamp = sha256(content).hexdigest()
    _need(expected is None or expected == stamp, "different inventory SHA-256")
    data = json.loads(content, object_pairs_hook=_unique)
    _need(data["format"] == "minechip/portable-set-1" and data["gates"]["commit"]
          and data["files"] and data["products"], "incomplete handoff")
    entries = data["files"]
    comparisons = [k for k in entries if re.fullmatch(r"source/docs/weave4-[a-z0-9_-]+-comparison\.md", k)]
    _need(len(comparisons) == 1 and {"index.html", "acceptance.json", "acceptance.csv",
          "replay/catalog.json", "replay/replay.cmd", "replay/check.cmd"} <= entries.keys(),
          "missing or ambiguous release documents or player")
    total = 0
    for key, entry in entries.items():
        name = entry["name"]
        _need(key == name.casefold() and key != "inventory.json" and
              type(entry["bytes"]) is int and entry["bytes"] >= 0 and
              re.fullmatch("[0-9a-f]{64}", entry["sha256"]), "invalid inventory record")
        file = _plain(root, name)
        _need(file.stat().st_size == entry["bytes"], f"wrong length: {name}")
        with file.open("rb") as stream:
            _need(file_digest(stream, "sha256").hexdigest() == entry["sha256"],
                  f"changed file: {name}")
        total += entry["bytes"]
    for product in data["products"]:
        key = ("products/" + product["name"]).casefold()
        _need(entries[key]["sha256"] == product["sha256"], "wrong product binding")
    return dict(files=len(entries), bytes=total, inventory=stamp, commit=data["gates"]["commit"])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--inventory-sha256", help="digest from the external delivery receipt")
    opts = p.parse_args(argv)
    print("Checking all listed files in this extracted delivery...", flush=True)
    try:
        result = check(Path(__file__).parent, expected=opts.inventory_sha256)
    except (OSError, KeyError, TypeError, AttributeError, ValueError) as error:
        p.exit(1, f"FAILED | {error}\n")
    print("PASS |", result["files"], "files |", result["bytes"], "bytes")
    print("Commit", result["commit"])
    print("Inventory SHA-256", result["inventory"])
    print("Use replay\\Replay.cmd to recompute the original decisions.")


if __name__ == "__main__":
    main()
