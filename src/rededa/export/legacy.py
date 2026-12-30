"""Read historical dust-era reports and render their offline traces."""

import json

def dump(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf8")


def render(out):
    """Regenerate the standalone viewer, embedding only the verified trace."""
    from minechip.paths import WEB
    from ..inspector import _trace
    from ..skin import device

    report, layout = [
        json.loads((out / f"{k}.json").read_text(encoding="utf-8-sig"))
        for k in ("report", "layout")
    ]
    # Older runs counted only the user vectors, before the final return-to-zero.
    # Normalize this one difference and reuse the inspector's trace validation.
    game = dict(report.pop("game", {}))
    if (
        game.get("return_to_zero")
        and type(game.get("vectors_per_run")) is int
        and game["vectors_per_run"] == report.get("vectors")
    ):
        game["vectors_per_run"] += 1
    trace = _trace(out, layout, {"game": game})
    if not trace["lines"]:
        raise ValueError("no validation vectors for the legacy viewer")
    # No absolute game paths or server details belong in a shareable page.
    data = dict(
        report=report,
        layout=layout,
        trace=trace,
        game_status=game.get("status", "NOT_RUN"),
        layers=(out / "exports/layers.html").is_file(),
        source=(out / "input.sv").is_file(),
    )
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    payload = payload.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    page = device((WEB / "viewer.html").read_text(encoding="utf8"))
    (out / "index.html").write_text(page.replace("__CHIP__", payload), encoding="utf8")


def xyz(p):
    return " ".join(map(str, p))
