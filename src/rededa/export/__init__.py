"""Shared output helpers for MineChip layouts and construction files."""

import json


def dump(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf8")


def xyz(p):
    return " ".join(map(str, p))
