"""Offline bridge tests use temporary worlds, fake processes and local socket pairs."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import socket
import sys

import nbtlib
import pytest

from minechip.minecraft import client, launcher


@pytest.mark.parametrize("reply", [{"world": "测试"}, {"error": "paused"}])
def test_wire_request_has_one_reply_and_no_retry(reply, monkeypatch):
    local, remote = socket.socketpair()

    def exchange():
        with remote, remote.makefile("rb") as stream:
            assert json.load(stream) == {"op": "lever", "powered": True}
            remote.sendall(json.dumps(reply, ensure_ascii=False).encode())

    class Peer:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            local.close()

        def connect(self, path):
            assert path == str(client.SOCKET)

        def __getattr__(self, key):
            return getattr(local, key)

    monkeypatch.setattr(socket, "socket", lambda *_: Peer())
    with ThreadPoolExecutor(1) as executor:
        task = executor.submit(exchange)
        if "error" in reply:
            with pytest.raises(RuntimeError, match="paused"):
                client.request("lever", powered=True)
        else:
            assert client.request("lever", powered=True) == reply
        task.result(timeout=2)


def test_layout_translates_pins_and_orders_supports(tmp_path, monkeypatch):
    monkeypatch.setattr(client, "ROOT", tmp_path)
    folder = tmp_path / "build/board"
    folder.mkdir(parents=True)
    layout = dict(
        inputs={"a": [-3, 8, 1]},
        outputs={"y": [0, 8, 1]},
        blocks=[[-3, 8, 1, "lever"], [0, 8, 1, "redstone_lamp"], [-3, 7, 1, "stone"]],
    )
    file = folder / "layout.json"
    file.write_text(json.dumps(layout))
    calls = []

    def send(op, **params):
        calls.append(op)
        return params

    monkeypatch.setattr(client, "request", send)
    result = client.place_layout("board", 1, 60, 7)
    assert result["inputs"]["a"] == [1, 61, 7] and result["outputs"]["y"] == [4, 61, 7]
    assert result["blocks"][0] == dict(x=1, y=60, z=7, state="stone")
    assert result["blocks"][-1]["state"] == "lever"
    with pytest.raises(ValueError, match="outside"):
        client.place_layout("board", 0, 319, 0)
    with pytest.raises(ValueError, match="under build"):
        client.place_layout("../elsewhere", 0, 0, 0)
    for extra in (dict(clock="clk"), dict(blocks=layout["blocks"] * 1400), dict(blocks=[])):
        file.write_text(json.dumps({**layout, **extra}))
        with pytest.raises(ValueError):
            client.place_layout("board", 0, 60, 0)
    assert calls == ["place"]


def test_private_launch_preserves_existing_world_and_options(tmp_path, monkeypatch):
    game = tmp_path / "game with spaces"
    mod = game / "mods/minechip.jar"
    mod.parent.mkdir(parents=True)
    mod.touch()
    monkeypatch.setattr(launcher, "GAME", game)
    monkeypatch.setattr(launcher, "MOD", mod)
    monkeypatch.setattr(
        launcher,
        "environment",
        lambda: ({"java": "java"}, "class path", {"assets": "asset folder", "asset_index": "36"}),
    )
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda args, **kw: (args, kw["cwd"]))
    args, cwd = launcher.launch()
    assert cwd == game and args[args.index("--gameDir") + 1] == game
    assert "-XstartOnFirstThread" in args and args[args.index("-cp") + 1] == "class path"
    world = game / "saves/MineChip/level.dat"
    data = nbtlib.load(world)["Data"]
    assert data["Version"]["Name"] == "26.4.1" and data["DataVersion"] == 5141
    assert data["allowCommands"]
    world.write_bytes(b"existing world")
    options = game / "options.txt"
    options.write_text("existing options")
    launcher.launch()
    assert world.read_bytes() == b"existing world" and options.read_text() == "existing options"
    world.unlink()
    with pytest.raises(RuntimeError, match="overwrite"):
        launcher.launch()


def test_loader_does_not_download_during_startup(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "HOME", tmp_path)
    monkeypatch.setattr(launcher, "urlopen", lambda *a, **kw: pytest.fail("unexpected download"))
    with pytest.raises(ValueError, match="rerun minecraft setup"):
        launcher.environment()


def test_stdio_tools_negotiate_without_starting_minecraft(tmp_path):
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def check():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "minechip.minecraft", "serve"],
            cwd=tmp_path,
            env={"PYTHONPATH": str(launcher.HERE.parents[1])},
        )
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            tools = {t.name: t for t in (await session.list_tools()).tools}
            assert tools.keys() == {
                "minecraft_" + name
                for name in ("status", "start", "command", "get_block", "set_lever", "place_layout")
            }
            assert tools["minecraft_status"].annotations.readOnlyHint
            resp = await session.call_tool("minecraft_get_block", {"x": 0, "y": 320, "z": 0})
            assert resp.isError

    asyncio.run(check())
