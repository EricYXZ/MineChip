"""Small local client. A lost response never causes a write to be retried."""

import json
from pathlib import Path
import socket
import time

from minechip.paths import ROOT
from rededa.export.emission import placement_key
from . import launcher

SOCKET = Path.home() / ".minechip/bridge.sock"


class Disconnected(RuntimeError):
    pass


def request(op, **params):
    payload = json.dumps(dict(op=op, **params), separators=(",", ":")).encode()
    if len(payload) > 1024 * 1024:
        raise ValueError("Request exceeds 1 MiB")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.settimeout(10)
        try:
            peer.connect(str(SOCKET))
        except (FileNotFoundError, ConnectionRefusedError) as exc:
            raise Disconnected("Minecraft bridge offline. Call minecraft_start first.") from exc
        peer.sendall(payload)
        peer.shutdown(socket.SHUT_WR)
        with peer.makefile("rb") as stream:
            reply = json.loads(stream.read(65537))
    if "error" in reply:
        raise RuntimeError(reply["error"])
    return reply


def start():
    """Serialize startup across Codex sessions and wait for a playable world."""
    import fcntl

    launcher.HOME.mkdir(parents=True, exist_ok=True)
    with (launcher.HOME / "launch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            return request("status")
        except Disconnected:
            proc = launcher.launch()
        deadline = time.monotonic() + 75
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.5)
            try:
                return request("status")
            except RuntimeError:
                continue
        raise RuntimeError(f"Minecraft did not become ready. See {launcher.GAME / 'startup.log'}")


def place_layout(project, x, y, z):
    """Place a combinational layout using the compiler's support-before-device order."""
    root = (ROOT / "build").resolve()
    path = (root / project / "layout.json").resolve()
    if not path.is_relative_to(root) or path.name != "layout.json":
        raise ValueError("Choose a MineChip project under build/")
    if path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("Large layout. Use the structure export instead.")
    data = json.loads(path.read_bytes())
    if (
        data.get("clock")
        or data.get("registers")
        or data.get("initial_state")
        or data.get("memories")
    ):
        raise ValueError("Clocked or preset circuits require the staged lab workflow")
    rows = data["blocks"]
    if not 1 <= len(rows) <= 4096:
        raise ValueError("Layout must have 1..4096 blocks")
    if any(len(row) < 4 or any(type(v) is not int for v in row[:3]) for row in rows):
        raise ValueError("Invalid layout coordinates")
    low = [min(row[i] for row in rows) for i in range(3)]
    delta = [x - low[0], y - low[1], z - low[2]]

    def translate(pos):
        x, y, z = (v + d for v, d in zip(pos, delta, strict=True))
        if not (-29999984 <= x < 29999984 and -64 <= y < 320 and -29999984 <= z < 29999984):
            raise ValueError("Layout extends outside the world")
        return [x, y, z]

    blocks = []
    for row in sorted(rows, key=lambda row: placement_key(row[:3], row[3])):
        a, b, c = translate(row[:3])
        blocks.append(dict(x=a, y=b, z=c, state=row[3]))
    pins = {key: {k: translate(v) for k, v in data[key].items()} for key in ("inputs", "outputs")}
    return {**request("place", blocks=blocks), **pins}
