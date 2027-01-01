"""Codex MCP tools for a local Minecraft Java single-player world."""

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field
from typing import Annotated

from . import client

mcp = FastMCP("MineChip")
READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
Xz = Annotated[int, Field(strict=True, ge=-29999984, le=29999983)]
Y = Annotated[int, Field(strict=True, ge=-64, le=319)]


@mcp.tool(annotations=READ)
def minecraft_status() -> dict:
    """Read the current private single-player world, position, view, game mode and pause state."""
    return client.request("status")


@mcp.tool()
def minecraft_start() -> dict:
    """Start the isolated macOS MineChip creative world, or return the already connected world."""
    return client.start()


@mcp.tool(annotations=READ)
def minecraft_get_block(x: Xz, y: Y, z: Xz) -> dict:
    """Read a loaded block's state (including lit/powered) and neighboring redstone signal."""
    return client.request("read", x=x, y=y, z=z)


@mcp.tool()
def minecraft_set_lever(x: Xz, y: Y, z: Xz, powered: bool) -> dict:
    """Set a lever on or off and propagate redstone updates. Allow time for the circuit to settle."""
    return client.request("lever", x=x, y=y, z=z, powered=powered)


@mcp.tool()
def minecraft_command(command: str) -> dict:
    """Run one player command. Supports setblock, fill, tp, teleport, time, weather, gamemode,
    give and effect. No NBT. Check coordinates before overwriting blocks. Commands must be enabled.
    """
    return client.request("command", command=command.strip().removeprefix("/"))


@mcp.tool()
def minecraft_place_layout(project: str, x: Xz, y: Y, z: Xz) -> dict:
    """Place a compiled combinational MineChip project from build/<project>/layout.json.
    Anchor the minimum corner at x,y,z. Requires 1..4096 blocks in loaded air. Returns pin positions.
    """
    return client.place_layout(project, x, y, z)
