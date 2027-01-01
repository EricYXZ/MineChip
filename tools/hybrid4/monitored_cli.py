"""Run only the requested public operation in a child of the quiet sampler.

During a large publication the compiler can spend seconds inside a single
native call. Keeping the standard QuietHost in its own interpreter avoids
making external observations wait behind that work. The in-process load
policy, process ancestry and replay test in tools.quiet_host stay intact.
"""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

from minechip.paths import ROOT
from tools.weave3_micro.meter import require


def _execute(watcher, command, public):
    require(not watcher.record.get("start_utc") and not watcher.record.get("samples"),
            "use an independent quiet host for each child")
    watcher.record["command"] = ["minechip", *public]
    watcher.record["isolation"] = "public-cli-child-1"
    with watcher:
        subprocess.run([sys.executable, "-X", "utf8", "-u", "-m", "minechip", *command],
                       check=True, cwd=ROOT)


def release(watcher, project):
    flags = ["--no-install", "--runs", "2"]
    _execute(watcher, ["release", str(Path(project).resolve()), *flags],
             ["release", "PROJECT", *flags])


def flash(watcher, project, source, target, edges):
    require(type(edges) is int and edges == 40, "incomplete blind exposure")
    flags = ["--world", "--check", str(edges)]
    _execute(watcher, ["flash", str(Path(project).resolve()), str(Path(source).resolve()),
                       "--out", str(Path(target).resolve()), *flags],
             ["flash", "PROJECT", Path(source).name, "--out", "BURN", *flags])
