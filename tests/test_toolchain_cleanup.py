"""Exercise the Windows compiler/cache race, also on non-Windows runners."""

from pathlib import Path
from subprocess import CompletedProcess

import pytest

from rededa.synth import toolchain


def _sharing(code=32):
    error = PermissionError("in use")
    error.winerror = code
    return error


@pytest.mark.parametrize("wsl", [False, True])
@pytest.mark.parametrize("status", [0, 1, "timeout"])
def test_scratch_is_never_child_cwd_and_can_be_removed_after_a_lock(
    tmp_path, monkeypatch, wsl, status
):
    root = tmp_path / "有 空格"
    compiler = ["wsl.exe", "--", "g++"] if wsl else ["clang++"]
    monkeypatch.delenv("MINECHIP_PORTABLE_ROUTERS", raising=False)
    monkeypatch.setattr(toolchain, "compiler_command", lambda: compiler)
    removed, pauses, published = [], [], []
    remove = toolchain.shutil.rmtree
    replace = toolchain.os.replace

    def run(argv, **kw):
        assert Path(kw["cwd"]) == root.resolve()
        source, target = argv[-1], argv[-2]
        assert all("\\" not in f and not Path(f).is_absolute() for f in (source, target))
        assert Path(source).parent == Path(target).parent != Path(".")
        assert (root / source).read_bytes() == (toolchain.NATIVE / "compact.cpp").read_bytes()
        (root / target).write_bytes(b"candidate")
        if status == "timeout":
            raise toolchain.subprocess.TimeoutExpired(argv, 120)
        return CompletedProcess(argv, status, stderr=b"broken compile")

    def locked(path):
        removed.append(path)
        if len(removed) < 3:
            raise _sharing(32)
        return remove(path)

    def publish(source, destination):
        published.append(destination)
        if len(published) == 1:
            raise _sharing(33)
        return replace(source, destination)

    with monkeypatch.context() as mp:
        mp.setattr(toolchain.subprocess, "run", run)
        mp.setattr(toolchain.shutil, "rmtree", locked)
        mp.setattr(toolchain.os, "replace", publish)
        mp.setattr(toolchain.time, "sleep", pauses.append)
        if status:
            exc = toolchain.subprocess.TimeoutExpired if status == "timeout" else OSError
            with pytest.raises(exc):
                toolchain.compile_helper("compact", root)
            assert not list(root.iterdir()) and not published
        else:
            first = toolchain.compile_helper("compact", root)
            assert first == toolchain.compile_helper("compact", root)
            assert list(root.iterdir()) == [published[-1]]
            assert published[-1].read_bytes() == b"candidate"
    assert len(set(removed)) == 1 and len(removed) == 3
    assert len(pauses) == (2 if status else 3)


@pytest.mark.parametrize("code", [5, 32])
def test_permanent_lock_or_real_permission_error_propagates(monkeypatch, code):
    attempts = []

    def fail():
        attempts.append(True)
        raise _sharing(code)

    monkeypatch.setattr(toolchain.time, "sleep", lambda _: None)
    with pytest.raises(PermissionError):
        toolchain._retry_sharing(fail)
    assert len(attempts) == (8 if code == 32 else 1)
