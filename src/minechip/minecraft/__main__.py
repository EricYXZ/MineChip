"""Set up the macOS client or run the MineChip MCP server over stdio."""

import argparse
import json
import subprocess
import sys


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["setup", "start", "status", "serve"])
    parser.add_argument(
        "--codex", action="store_true", help="register the stdio server after setup"
    )
    args = parser.parse_args(argv)
    if args.codex and args.action != "setup":
        parser.error("--codex requires setup")
    if args.action == "serve" or args.codex:
        try:
            from .server import mcp
        except ImportError as exc:
            parser.error(f"Install minechip[mcp] in this environment ({exc})")
    if args.action == "serve":
        mcp.run(transport="stdio")
        return
    from . import client, launcher

    try:
        if args.action == "setup":
            launcher.setup()
            if args.codex:
                subprocess.run(
                    [
                        "codex",
                        "mcp",
                        "add",
                        "minecraft",
                        "--",
                        sys.executable,
                        "-I",
                        "-m",
                        "minechip.minecraft",
                        "serve",
                    ],
                    check=True,
                )
        else:
            result = client.start() if args.action == "start" else client.request("status")
            print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"MineChip: {exc}\n")


if __name__ == "__main__":
    main()
