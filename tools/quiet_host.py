"""Observe competing work without terminating or reprioritizing user processes."""

from __future__ import annotations

from collections import Counter
from contextlib import AbstractContextManager
from datetime import datetime, timezone
import math
import os
import threading
import time


def _tools(name, command):
    name = name.lower().removesuffix(".exe")
    if name.endswith(("-7za", "-7z", "-7zz")):
        return "archive-job"
    if name in {"java", "javaw", "javac", "pytest", "ruff", "yosys", "cl", "gcc", "g++",
                "7z", "7za", "7zz", "rar", "winrar",
                "clang", "clang++", "cc1plus", "msbuild", "compact", "iverilog", "vvp"}:
        return name
    if name.startswith("python") and any(
        arg.lower() in {"pytest", "minechip", "tools.measure_wallclock", "tools.check_repository"}
        for arg in command[1:]
    ):
        return "python-job"
    if name == "dotnet" and any(arg.lower() in {"build", "publish", "test"} for arg in command):
        return "dotnet"
    return None


def _windows_processes():
    """Take one kernel accounting snapshot, avoiding per-process polling.

    SYSTEM_PROCESS_INFORMATION has a variable-length record at NextEntryOffset.
    Only the fixed prefix through the parent PID is used. Name pointers are
    required to point into this call's own returned buffer.
    """
    import ctypes as ct
    import struct

    query = ct.WinDLL("ntdll").NtQuerySystemInformation
    query.argtypes = [ct.c_uint32, ct.c_void_p, ct.c_uint32, ct.POINTER(ct.c_uint32)]
    query.restype = ct.c_long
    length = ct.c_uint32()
    capacity = 4 * 1024**2
    while True:
        buf = ct.create_string_buffer(capacity)
        rc = query(5, buf, capacity, ct.byref(length))
        if rc == 0:
            break
        if rc & 0xFFFFFFFF != 0xC0000004 or capacity >= 64 * 1024**2:
            raise OSError(f"process accounting failed: {rc}")
        capacity = max(capacity * 2, length.value * 2)
    offset = 0
    while True:
        step, created, user, kernel, size, ptr, pid, parent = struct.unpack_from(
            "<I28xQQQH6xQ8xQQ", buf, offset
        )
        start = ptr - ct.addressof(buf)
        if size and (start < 0 or start + size > length.value):
            raise OSError("invalid process name in accounting record")
        name = buf[start:start + size].decode("utf-16-le", "replace") if size else ""
        yield pid, parent, name, created, (user + kernel) / 10_000_000
        if not step:
            return
        offset += step


def _snapshot():
    import psutil
    import sys
    # Our launcher, compilation of the probe before startup, and the test JVM
    # are part of the measured process tree. Never exempt unrelated JVMs.
    if sys.platform == "win32" and sys.maxsize > 2**32:
        rows = list(_windows_processes())
    else:
        rows = [(p.pid, p.info["ppid"], p.info["name"] or "", p.info["create_time"],
                 p.info["cpu_times"].user + p.info["cpu_times"].system)
                for p in psutil.process_iter(["name", "ppid", "cpu_times", "create_time"])
                if p.info["cpu_times"] is not None]
    own = {os.getpid()}
    while (children := {pid for pid, parent, *_ in rows if parent in own} - own):
        own.update(children)
    tasks = Counter()
    cpu = {}
    for pid, parent, name, created, seconds in rows:
        if pid in own or pid == 0:
            continue
        try:
            argv = psutil.Process(pid).cmdline() if name.lower().startswith(("python", "dotnet")) else []
        except (psutil.Error, OSError):
            argv = []
        # A Windows virtual environment can launch a second interpreter,
        # leaving the original python.exe waiting for this exact command.
        # Exempt only that direct launcher, never another worker or JVM.
        if (sys.platform == "win32" and pid == os.getppid()
                and name.lower() in ("python.exe", "pythonw.exe")
                and argv and argv[1:] == sys.orig_argv[1:]):
            continue
        tool = _tools(name, argv)
        if tool:
            tasks[tool] += 1
        cpu[pid, created] = seconds
    return time.monotonic(), cpu, tasks, int(psutil.virtual_memory().available / 2**20)


def _load(before, after):
    duration = max(0.01, after[0] - before[0])
    busy = [max(0, seconds - before[1].get(pid, seconds)) / duration
            for pid, seconds in after[1].items()]
    return max(busy, default=0), sum(busy)


def clean_record(record):
    """Replay the external-load policy from a complete standard take."""
    if not isinstance(record, dict) or record.get("valid") is not True or "error" in record:
        return False
    samples = record.get("samples")
    if (record.get("interval_s") != 3 or not isinstance(samples, list) or not samples
            or not isinstance(record.get("preflight"), list) or len(record["preflight"]) != 3):
        return False
    try:
        start, end = (datetime.fromisoformat(record[k]) for k in ("start_utc", "end_utc"))
    except (KeyError, TypeError, ValueError):
        return False
    if (start.tzinfo is None or end.tzinfo is None or end <= start
            or (end - start).total_seconds() < len(samples) * record["interval_s"] - 0.1
            or (end - start).total_seconds() > (len(samples) + 2) * record["interval_s"] * 1.05):
        return False

    def valid(peak, total, free):
        return (all(type(v) in (int, float) and math.isfinite(v) for v in (peak, total))
                and 0 <= peak <= total and type(free) is int and free >= 0)

    peak, total, free = record["preflight"]
    if not valid(peak, total, free) or peak >= 0.8 or total >= 4 or free < 2304:
        return False
    busy = False
    for sample in samples:
        if not isinstance(sample, list) or len(sample) != 4:
            return False
        peak, total, free, jobs = sample
        if not valid(peak, total, free) or jobs != {}:
            return False
        was_busy, busy = busy, peak >= 0.8 or total >= 4
        if was_busy and busy:
            return False
    return True


class QuietHost(AbstractContextManager):
    """Capture an idle preflight and a small, timestamped competing-load log.

    A run is invalidated by any concurrent compile, regression or other JVM.
    Two consecutive intervals with a busy outside process (>=0.8 cores) or
    >=4 aggregate cores also invalidate the take. The sampler does no I/O
    in the timing loop. No process names or command lines are exported.
    """

    def __init__(self, *, timeout=3600, interval=3, free_mib=2304, idle_intervals=2):
        self.timeout, self.interval = timeout, interval
        self.free_mib, self.idle_intervals = free_mib, idle_intervals
        self.stop = threading.Event()
        self.record = {"samples": [], "valid": False, "interval_s": interval}

    def __enter__(self):
        deadline = time.monotonic() + self.timeout
        prev = _snapshot()
        idle = 0
        reported = False
        while True:
            time.sleep(self.interval)
            now = _snapshot()
            peak, total = _load(prev, now)
            if (not prev[2] and not now[2] and peak < 0.8 and total < 4
                    and now[3] >= self.free_mib):
                idle += 1
                if idle >= self.idle_intervals:
                    break
            else:
                idle = 0
                if not reported:
                    print(f"Waiting for an idle host: {dict(now[2])}, {peak:.2f}/{total:.2f} "
                          f"external cores, {now[3]} MiB available", flush=True)
                    reported = True
            if now[0] >= deadline:
                raise RuntimeError(f"host not idle: {dict(now[2])}, {peak:.2f}/{total:.2f} "
                                   f"external cores, {now[3]} MiB available")
            prev = now
        self.record.update(start_utc=datetime.now(timezone.utc).isoformat(), valid=True,
                           preflight=[round(peak, 3), round(total, 3), now[3]])
        self.worker = threading.Thread(target=self._watch, args=(now,), daemon=True)
        self.worker.start()
        return self.record

    def _watch(self, prev):
        busy = 0
        try:
            while not self.stop.wait(self.interval):
                now = _snapshot()
                peak, total = _load(prev, now)
                busy = busy + 1 if peak >= 0.8 or total >= 4 else 0
                self.record["samples"].append(
                    [round(peak, 3), round(total, 3), now[3], dict(now[2])]
                )
                if now[2] or busy >= 2:
                    self.record["valid"] = False
                prev = now
        except Exception as exc:
            self.record.update(valid=False, error=type(exc).__name__)

    def __exit__(self, *exc):
        self.stop.set()
        self.worker.join()
        if not self.record["samples"] or exc[0] is not None:
            self.record["valid"] = False
        self.record["end_utc"] = datetime.now(timezone.utc).isoformat()
        return False


def main(argv=None):
    """Run a single publication or blind flash and save its external-load trace."""
    import argparse
    import json
    from pathlib import Path
    import subprocess
    import sys

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("action", choices=("release", "flash"))
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    command = ["minechip", args.action, *args.arguments]
    host = QuietHost()
    with args.output.open("x", encoding="utf8") as stream:
        try:
            with host:
                rc = subprocess.run([sys.executable, "-X", "utf8", "-u", "-m", *command]).returncode
        finally:
            host.record["command"] = command
            json.dump(host.record, stream, indent=2)
            stream.write("\n")
    if rc:
        parser.exit(rc, "MineChip command failed\n")
    if not clean_record(host.record):
        parser.exit(1, "Competing load or incomplete host record\n")
    print(f"PASS | idle host | {len(host.record['samples'])} samples")


if __name__ == "__main__":
    main()
