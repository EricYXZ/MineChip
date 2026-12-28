"""Build the two C++17 routing helpers outside the installed package."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile

from minechip.paths import NATIVE

FLAGS = ("-O3", "-std=c++17")


def compiler_command() -> list[str]:
    native = shutil.which("g++") or shutil.which("clang++")
    if native:
        return [native]
    if os.name == "nt" and (wsl := shutil.which("wsl.exe")):
        return [wsl, "-d", "Ubuntu", "--", "g++"]
    raise OSError("Install g++ or clang++ with C++17 support, or Ubuntu g++ via WSL")


def compile_helper(name: str, directory: Path) -> list[str]:
    """Return a command to run with cwd=directory. Publish only complete binaries."""
    if name not in {"channel", "compact"}:
        raise ValueError(f"Unknown routing helper {name!r}")
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    source = (NATIVE / f"{name}.cpp").read_bytes()
    command = compiler_command()
    via_wsl = len(command) > 1
    identity = (platform.system(), platform.machine(), *command, *FLAGS)
    key = hashlib.sha256("\0".join(identity).encode() + b"\0" + source).hexdigest()[:20]
    suffix = ".exe" if os.name == "nt" and not via_wsl else ""
    binary = directory / f"{name}-{key}{suffix}"
    if not binary.is_file():
        # WSL maps cwd itself. Pass no host paths through to its compiler.
        with tempfile.TemporaryDirectory(dir=directory) as staging:
            cpp = Path(staging) / f"{name}.cpp"
            cpp.write_bytes(source)
            result = subprocess.run(
                [*command, *FLAGS, "-o", binary.name, cpp.name],
                cwd=staging,
                capture_output=True,
                timeout=120,
                check=False,
            )
            if result.returncode:
                raise OSError(result.stderr.decode(errors="replace"))
            try:
                os.replace(Path(staging) / binary.name, binary)
            except PermissionError:
                # Another worker may already be using the identical Windows binary.
                if not binary.is_file():
                    raise
    if via_wsl:
        priority = ["nice", "-n", "9"] if name == "compact" else []
        return [*command[:-1], *priority, "./" + binary.name]
    return [str(binary)]
