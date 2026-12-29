"""Build the two C++17 routing helpers outside the installed package."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import time

from minechip.paths import NATIVE

FLAGS = ("-O3", "-std=c++17")


def _retry_sharing(operation, *args):
    """Retry a short-lived Windows file or byte-range lock, never a real access denial."""
    for delay in (0.01, 0.02, 0.04, 0.08, 0.16, 0.32, 0.64):
        try:
            return operation(*args)
        except OSError as exc:
            if getattr(exc, "winerror", None) not in (32, 33):
                raise
            time.sleep(delay)
    return operation(*args)


def compiler_command() -> list[str]:
    native = shutil.which("g++") or shutil.which("clang++")
    if native:
        return [native]
    if os.name == "nt" and (wsl := shutil.which("wsl.exe")):
        return [wsl, "-d", "Ubuntu", "--", "g++"]
    raise OSError("Install g++ or clang++ with C++17 support, or Ubuntu g++ via WSL")


def bundled_helper(name: str) -> Path | None:
    """Check a desktop router against both its C++ source and its packaged digest."""
    if name not in {"channel", "compact"}:
        raise ValueError("unknown native routing helper")
    root = os.environ.get("MINECHIP_PORTABLE_ROUTERS")
    if not root:
        return None
    folder = Path(root)
    if not folder.is_absolute() or os.name != "nt" or platform.machine().lower() not in {"amd64", "x86_64"}:
        raise ValueError("desktop routers require an absolute Windows x64 installation")
    path = folder / (name + ".exe")
    manifest = json.loads((folder / "routers.json").read_bytes())
    expected = manifest.get(name)
    if (manifest.get("format") != "minechip/native-win-x64-1"
            or path.is_symlink() or not path.is_file() or path.stat().st_size > 16*1024**2
            or expected != {
                "source": hashlib.sha256((NATIVE / (name + ".cpp")).read_bytes()).hexdigest(),
                "binary": hashlib.sha256(path.read_bytes()).hexdigest(),
            }):
        raise ValueError(f"desktop routing helper and source do not match: {name}")
    return path


def compile_helper(name: str, directory: Path) -> list[str]:
    """Return a command to run with cwd=directory. Publish only complete binaries."""
    if name not in {"channel", "compact"}:
        raise ValueError(f"Unknown routing helper {name!r}")
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    if bundled := bundled_helper(name):
        return [str(bundled)]
    source = (NATIVE / f"{name}.cpp").read_bytes()
    command = compiler_command()
    via_wsl = len(command) > 1
    identity = (platform.system(), platform.machine(), *command, *FLAGS)
    key = hashlib.sha256("\0".join(identity).encode() + b"\0" + source).hexdigest()[:20]
    suffix = ".exe" if os.name == "nt" and not via_wsl else ""
    binary = directory / f"{name}-{key}{suffix}"
    if not binary.is_file():
        # WSL / conhost can retain the child cwd after run() returns. Keep
        # cwd on the persistent cache, never on the directory to be removed.
        # Only relative, forward-slash paths cross the Windows/WSL boundary.
        staging = Path(tempfile.mkdtemp(prefix="router-", dir=directory))
        try:
            cpp = staging / f"{name}.cpp"
            pending = staging / binary.name
            cpp.write_bytes(source)
            result = subprocess.run(
                [*command, *FLAGS, "-o", pending.relative_to(directory).as_posix(),
                 cpp.relative_to(directory).as_posix()],
                cwd=directory,
                capture_output=True,
                timeout=120,
                check=False,
            )
            if result.returncode:
                raise OSError(result.stderr.decode(errors="replace"))
            try:
                _retry_sharing(os.replace, pending, binary)
            except PermissionError:
                # Another worker may already be using the identical Windows binary.
                if not binary.is_file():
                    raise
        finally:
            # A scanner may still have the source file open. Only this
            # invocation owns this staging leaf. Leave other builds alone.
            if staging.resolve().parent != directory or staging.is_symlink():
                raise OSError("native staging directory escaped its cache")
            _retry_sharing(shutil.rmtree, staging)
    if via_wsl:
        priority = ["nice", "-n", "9"] if name == "compact" else []
        return [*command[:-1], *priority, "./" + binary.name]
    return [str(binary)]
