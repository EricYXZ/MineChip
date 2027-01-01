"""A sampler-isolated CLI neither changes the exposure nor relaxes clean_record."""

from copy import deepcopy
import subprocess
import sys

import pytest

from tools.hybrid4 import monitored_cli as cli
from tools.quiet_host import clean_record


class _Watch:
    def __init__(self):
        self.inside = False
        self.record = {"samples": [], "interval_s": 3, "valid": False}

    def __enter__(self):
        self.inside = True
        self.record.update(start_utc="2027-01-01T00:00:00+00:00", preflight=[.03, .19, 4096])

    def __exit__(self, kind, value, tb):
        self.inside = False
        self.record.update(samples=[[.02, .3, 3500, {}] for _ in range(10)],
                           valid=kind is None, end_utc="2027-01-01T00:00:33+00:00")


@pytest.mark.parametrize("action", ["release", "flash"])
def test_cli_is_inside_preflight_and_trace_without_local_paths(tmp_path, monkeypatch, action):
    board, source, target = tmp_path / "signed die", tmp_path / "image.S", tmp_path / "out"
    seen, host = [], _Watch()

    def child(cmd, **kwargs):
        assert host.inside and kwargs == {"check": True, "cwd": cli.ROOT}
        assert cmd[:6] == [sys.executable, "-X", "utf8", "-u", "-m", "minechip"]
        seen.append(cmd[6:])

    monkeypatch.setattr(cli.subprocess, "run", child)
    if action == "release":
        cli.release(host, board)
        assert seen == [["release", str(board.resolve()), "--no-install", "--runs", "2"]]
    else:
        cli.flash(host, board, source, target, 40)
        assert seen == [["flash", str(board.resolve()), str(source.resolve()), "--out",
                         str(target.resolve()), "--world", "--check", "40"]]
    assert not host.inside and clean_record(host.record)
    assert host.record["command"][:3] == ["minechip", action, "PROJECT"]
    assert str(tmp_path) not in str(host.record)
    with pytest.raises(ValueError, match="independent quiet host"):
        cli.release(host, board)
    bad = deepcopy(host.record)
    bad["samples"][2][-1] = {"java": 1}
    assert not clean_record(bad)


@pytest.mark.parametrize("end,n", [("00:21:09.876702", 401), ("00:24:03.079042", 451)])
def test_observed_publication_drift_remains_invalid(end, n):
    record = dict(interval_s=3, valid=True, preflight=[.03, .19, 4096],
                  samples=[[.02, .3, 3500, {}] for _ in range(n)],
                  start_utc="2027-01-01T00:00:00+00:00", end_utc=f"2027-01-01T{end}+00:00")
    assert not clean_record(record)


def test_failed_or_shortened_command_is_not_a_noisy_success(tmp_path, monkeypatch):
    host = _Watch()

    def stop(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "release")

    monkeypatch.setattr(cli.subprocess, "run", stop)
    with pytest.raises(ValueError, match="incomplete blind"):
        cli.flash(host, tmp_path, tmp_path / "input.S", tmp_path / "out", 39)
    with pytest.raises(subprocess.CalledProcessError):
        cli.release(host, tmp_path)
    assert host.record["samples"] and not clean_record(host.record)
