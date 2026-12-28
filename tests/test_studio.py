"""Only an offline child and a temporary loopback server are used here.

Every release path is exercised with a fake runner. No Java copy is opened.
"""

from __future__ import annotations

import json
import hashlib
import os
import shutil
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import HTTPConnection
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from rededa import studio

RTL = "module demo(input a,output y); assign y = ~a; endmodule\n"
PAYLOAD = {"top": "demo", "source": RTL}
RELEASE = {"install": False, "runs": 1}


def write(path, obj):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(obj), encoding="utf8")


def artifacts(folder, qualified=False):
    folder.mkdir(exist_ok=True, parents=True)
    write(
        folder / "report.json",
        {
            "top": "demo",
            "formal": {"status": "PROVED"},
            "game": {"status": "PASS" if qualified else "NOT_RUN"},
            "blocks": 45,
            "size": [3, 5, 3],
            "delay_rt": 2,
            "area": 9,
            "volume": 45,
            "vectors": 2,
            "registers": 0,
        },
    )
    write(folder / "layout.json", {"outputs": {"y": [4, 70, 8]}})
    write(folder / "lab.json", {"timeoutSeconds": 30})
    write(folder / "formal/equivalence.json", {"status": "PROVED"})
    write(folder / "physical.json", {})
    (folder / "input.sv").write_text(RTL)
    (folder / "test.txt").write_text("test 0 1\n")
    (folder / "place.mcfunction").write_text("# fixture only\n")
    (folder / "index.html").write_text("<h1>demo viewer</h1>")
    write(folder/"closure.json",dict(format="rededa/closure-1",top="demo",
          status="CLOSED" if qualified else "LAYOUT_PROVED",
          game="PASS" if qualified else "NOT_RUN",
          archive_sha256=hashlib.sha256(b"fixture archive").hexdigest() if qualified else None))
    if qualified:
        (folder / "demo.zip").write_bytes(b"fixture archive")
        (folder / "overview.png").write_bytes(b"fixture image")


class Fake:
    def __init__(self):
        self.calls = []
        self.start = threading.Event()
        self.finish = threading.Event()
        self.finish.set()
        self.code = 0

    def __call__(self, directory, args, log, cancel):
        self.calls.append((directory, args))
        log.write_text("start\n", encoding="utf8")
        self.start.set()
        assert self.finish.wait(6)
        if not self.code:
            artifacts(directory, "--offline" not in args)
        with log.open("a", encoding="utf8") as f:
            f.write("complete\n" if not self.code else "compile failed\n")
        return self.code


@pytest.fixture
def work(tmp_path):
    assets = tmp_path / "src/minechip/web"
    assets.mkdir(parents=True)
    (assets / "studio.html").write_text(
        '<meta name="studio-token" content="__STUDIO_TOKEN__">'
    )
    (assets / "Geist.woff2").write_bytes(b"test font")
    (assets / "Geist-LICENSE.txt").write_text("license")
    for relative in studio.TEMPLATES:
        src = studio.ROOT / "examples" / (relative + ".sv")
        dest = tmp_path / "examples" / (relative + ".sv")
        dest.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(src, dest)
    w = studio.Workspace(tmp_path, runner=Fake())
    artifacts(w.v2 / "demo", qualified=True)
    yield w
    w.runner.finish.set()
    w.close()


@contextmanager
def service(work):
    with studio.StudioServer(work) as instance:
        thread = threading.Thread(
            target=instance.serve_forever, kwargs={"poll_interval": 0.03}
        )
        thread.start()
        try:
            yield instance
        finally:
            instance.shutdown()
            thread.join(3)


def call(s, path, method="GET", data=None, headers=None):
    body = data
    if data is not None and not isinstance(data, (bytes, str)):
        body = json.dumps(data).encode()
    fields = {}
    if method == "POST":
        fields.update(
            {
                "Origin": s.origin,
                "Content-Type": "application/json",
                "X-Studio-Token": s.token,
            }
        )
    for key, value in (headers or {}).items():
        if value is None:
            fields.pop(key, None)
        else:
            fields[key] = value
    c = HTTPConnection("127.0.0.1", s.server_port, timeout=4)
    try:
        c.request(method, path, body, fields)
        r = c.getresponse()
        payload = r.read()
        if r.getheader("Content-Type", "").startswith("application/json"):
            payload = json.loads(payload)
        return r.status, payload, dict(r.getheaders())
    finally:
        c.close()


def wait(work, job):
    work.worker.join(20)
    assert not work.worker.is_alive()
    return work.job(job["id"])


def test_only_loopback_and_injected_session(work):
    with service(work) as s:
        assert s.server_address[0] == "127.0.0.1" and s.server_port > 0
        code, payload, h = call(s, "/")
        assert (
            code == 200
            and s.token.encode() in payload
            and b"__STUDIO_TOKEN__" not in payload
        )
        assert "no-store" in h["Cache-Control"]
        assert h["X-Frame-Options"] == "DENY"
        assert "frame-src 'self'" in h["Content-Security-Policy"]
        assert "Access-Control-Allow-Origin" not in h
        assert call(s, "/Geist.woff2")[1] == b"test font"
        assert call(s, "/Geist-LICENSE.txt")[1] == b"license"
        assert call(s, "/api/compile", "OPTIONS")[0] == 405
        assert call(s, "/api/compile", "PUT")[0] == 405
        assert call(s, "/api/templates", headers={"Host": "example.invalid"})[0] == 403
        assert (
            call(s, "/api/projects", headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
        )
        assert call(s, "/api/projects", headers={"Origin": "null"})[0] == 403


@pytest.mark.parametrize(
    "headers,expected",
    [
        ({"Host": "127.0.0.1:9"}, 403),
        ({"Origin": None}, 403),
        ({"Origin": "http://localhost:1"}, 403),
        ({"Origin": "null"}, 403),
        ({"X-Studio-Token": None}, 403),
        ({"X-Studio-Token": "wrong"}, 403),
        ({"Sec-Fetch-Site": "same-site"}, 403),
        ({"Sec-Fetch-Site": "cross-site"}, 403),
        ({"Content-Type": "text/plain"}, 415),
        ({"Content-Length": "9999999"}, 413),
        ({"Content-Length": "invalid"}, 411),
        ({"Transfer-Encoding": "identity"}, 400),
    ],
)
def test_origin_required_on_both_writes(work, headers, expected):
    with service(work) as s:
        for path, data in [
            ("/api/compile", PAYLOAD),
            ("/api/projects/v2_demo/release", RELEASE),
        ]:
            code, payload, _ = call(s, path, "POST", data, headers)
            assert code == expected and payload["error"]
        assert not work.runner.calls and not list(work.studio.iterdir())


def test_rejection_body_race_without_existing_build(work):
    """Exercise Windows' split header/body scheduling on both POST routes."""
    bad_headers = [
        ({"Sec-Fetch-Site": "cross-site"}, 403),
        ({"Content-Length": "invalid"}, 411),
        ({"Transfer-Encoding": "identity"}, 400),
        ({"Content-Length": "9999999"}, 413),
    ]
    with service(work) as server:

        def request(i):
            headers, expected = bad_headers[i % 4]
            if i % 8 < 4:
                path, data = "/api/compile", PAYLOAD
            else:
                path, data = "/api/projects/v2_demo/release", RELEASE
            code, body, response = call(server, path, "POST", data, headers)
            assert code == expected and body["error"]
            assert response["Connection"] == "close"

        with ThreadPoolExecutor(max_workers=3) as clients:
            list(clients.map(request, range(96)))
    assert not work.runner.calls and not list(work.studio.iterdir())


def test_invalid_headers_do_not_wait_for_body(work):
    with (
        service(work) as server,
        socket.create_connection(server.server_address, timeout=2) as client,
    ):
        client.sendall(
            (
                f"POST /api/compile HTTP/1.1\r\nHost: {server.host}\r\nOrigin: {server.origin}\r\n"
                f"X-Studio-Token: {server.token}\r\nContent-Type: application/json\r\n"
                "Content-Length: invalid\r\n\r\n"
            ).encode()
        )
        response = b""
        while chunk := client.recv(8192):
            response += chunk
        head, body = response.split(b"\r\n\r\n", 1)
        assert b" 411 " in head and json.loads(body)["error"]
    assert not work.runner.calls


@pytest.mark.parametrize("stop_by_bytes", [True, False])
def test_reject_drain_has_both_absolute_deadline_and_byte_limit(
    monkeypatch, stop_by_bytes
):
    events = []
    handler = studio.Handler.__new__(studio.Handler)
    handler._json = lambda body, code: events.append(("sent", code))
    handler.wfile = BytesIO()
    times = iter([10.0, 10.01, 10.25])
    monkeypatch.setattr(
        studio,
        "time",
        SimpleNamespace(monotonic=lambda: 10 if stop_by_bytes else next(times)),
    )

    class ResidualBody:
        total = 0

        def shutdown(self, side):
            events.append(("shutdown", side))

        def settimeout(self, n):
            assert 0 < n <= studio.REJECT_DRAIN_SECONDS + 1e-8

        def recv(self, n):
            assert events == [("sent", 403), ("shutdown", socket.SHUT_WR)]
            self.total += n
            assert self.total <= studio.MAX_BODY
            return b"x" * n

    handler.connection = ResidualBody()
    handler._reject(403, "unauthorized")
    assert handler.close_connection
    assert handler.connection.total == (studio.MAX_BODY if stop_by_bytes else 16384)


def test_pad_map_prefers_passed_audit_and_never_exports_unrelated_fields(work):
    folder = work.v2 / "demo"
    terminal = {
        "name": "a",
        "kind": "input",
        "facing": "west",
        "contact": [-1, 69, 1],
        "socket": [0, 69, 1],
    }
    lamp = {
        "name": "y",
        "kind": "output",
        "facing": "east",
        "contact": [10, 72, 0],
        "socket": [9, 72, 0],
    }
    write(
        folder / "layout.json",
        {
            "cells": ["x" * 3_000_000],
            "spawn": [-4, 62, 3],
            "pads": [{**terminal, "other": "ignore", "nc": True}, lamp],
            "blocks": [],
        },
    )
    result = {
        "spawn": [-4, 62, 3],
        "pads": [{**terminal, "nc": False}, {**lamp, "nc": False}],
    }
    with service(work) as s:
        path = "/api/projects/v2_demo/pads"
        assert call(s, path)[1] == result
        write(folder / "pin-map.json", {"status": "PASS", "nc": ["a", "y"]})
        assert call(s, path)[1]["pads"][0]["nc"] is True
        write(folder / "pin-audit.json", {"status": "PASS", "nc": []})
        assert call(s, path)[1] == result
        write(folder / "pin-audit.json", {"status": "FAIL", "nc": ["a"]})
        assert call(s, path)[1] == result
        write(folder / "pin-audit.json", {"status": "PASS", "nc": ["a"]})
        assert call(s, path)[1]["pads"] == [
            {**terminal, "nc": True},
            {**lamp, "nc": False},
        ]
        assert call(s, "/api/projects/invalid/pads")[0] == 404
        assert call(s, path, "POST", {})[0] == 404
    assert not work.runner.calls


def test_malformed_or_missing_pads_return_empty_data(work):
    folder = work.v2 / "demo"
    assert work.pads("v2_demo") == {"pads": [], "spawn": []}
    write(
        folder / "layout.json",
        {"spawn": "bad", "pads": [None, {}, {"kind": "unknown"}]},
    )
    assert work.pads("v2_demo") == {"pads": [], "spawn": []}


def test_template_and_read_only_project_routes(work):
    with service(work) as s:
        templates = call(s, "/api/templates")[1]["templates"]
        assert [t["top"] for t in templates] == [Path(f).name for f in studio.TEMPLATES]
        for t in templates:
            studio.validate({k: v for k, v in t.items() if k != "id"})
        assert templates[-1]["options"]["macro"] == "rom"
        assert templates[-2]["options"]["macro"] == "sram"
        listing = call(s, "/api/projects")[1]
        assert listing["active"] is None and len(listing["projects"]) == 1
        project = listing["projects"][0]
        assert project["status"] == "verified" and not project["canRelease"]
        base = "/api/projects/" + project["id"]
        detail = call(s, base)[1]
        assert detail["project"] == project and detail["source"] == RTL
        assert detail["report"]["formal"]["status"] == "PROVED"
        code, html, h = call(s, project["viewerUrl"])
        assert code == 200 and html == b"<h1>demo viewer</h1>"
        assert "sandbox allow-scripts" in h["Content-Security-Policy"]
        assert "allow-same-origin" not in h["Content-Security-Policy"]
        assert call(s, project["photoUrl"])[1] == b"fixture image"
        code, zipdata, h = call(s, project["zipUrl"])
        assert code == 200 and zipdata == b"fixture archive"
        assert "attachment" in h["Content-Disposition"]
        assert call(s, base + "/release", "POST", RELEASE)[0] == 403
        assert not work.runner.calls


def test_live_job_and_explicit_release_and_history(work):
    work.runner.finish.clear()
    with service(work) as s:
        code, body, _ = call(s, "/api/compile", "POST", PAYLOAD)
        assert code == 202 and body["job"]["status"] == "running"
        job = body["job"]
        assert work.runner.start.wait(2)
        state = call(s, "/api/jobs/" + job["id"])[1]["job"]
        assert state["log"] == "start\n"
        assert call(s, "/api/projects")[1]["active"] == state
        assert call(s, "/api/compile", "POST", PAYLOAD)[0] == 409
        assert len(work.runner.calls) == 1
        directory, args = work.runner.calls[0]
        assert directory.parent == work.studio and directory.name == job["projectId"]
        assert args[:6] == ["source.sv", "--top", "demo", "--out", ".", "--offline"]
        assert (directory / "source.sv").read_text() == RTL
        work.runner.finish.set()
        done = wait(work, job)
        assert done["status"] == "succeeded" and done["finished"] >= done["started"]
        project = "/api/projects/" + job["projectId"]
        info = call(s, project)[1]
        assert info["project"]["canRelease"] and info["project"]["status"] == "ready"
        assert info["job"]["log"] == "start\ncomplete\n"
        assert call(s, project + "/zip")[0] == 404
        code, msg, _ = call(s, project + "/release", "POST", RELEASE)
        assert code == 202 and wait(work, msg["job"])["status"] == "succeeded"
        assert work.runner.calls[-1] == (
            directory,
            ["release", ".", "--runs", "1", "--no-install"],
        )
        assert call(s, project + "/release", "POST", RELEASE)[0] == 403
        assert call(s, project)[1]["project"]["status"] == "verified"
        assert call(s, project + "/zip")[0] == 200
        again = studio.Workspace(work.root, runner=Fake())
        assert not again.project(job["projectId"])["canRelease"]
        assert again.project(job["projectId"])["status"] == "verified"
        again.close()


@pytest.mark.parametrize(
    "invalid",
    [
        {"path": "example.sv"},
        {"extra": "--no-install"},
        {"top": "../sample"},
        {"top": "--help"},
        {"top": "NUL"},
        {"source": "module other; endmodule"},
        {"source": "\x60include x.sv\n" + RTL},
        {"source": "\x60define TEST 1\n" + RTL},
        {"source": RTL + "$readmemh(1);"},
        {"source": RTL + "$readmemb(1);"},
        {"source": RTL + "$display(1);"},
        {"source": RTL + "$system(1);"},
        {"source": RTL + "$fopen(1);"},
        {"source": RTL + 'import "DPI-C" function int f();'},
        {"source": "initial begin end\n" + RTL},
        {"source": "extern function int f();\n" + RTL},
        {"source": RTL + "\0"},
        {"source": RTL + ("\u4e2d" * 24000)},
        {"options": {"cycles": True}},
        {"options": {"cycles": 513}},
        {"options": {"banksPerTier": 0}},
        {"options": {"banksPerTier": True}},
        {"options": {"banksPerTier": 257}},
        {"options": {"autoEdges": 0}},
        {"options": {"autoEdges": 1025}},
        {"options": {"command": "anything"}},
        {"options": {"macro": "rom", "clockSource": "ring"}},
        {"options": {"display": 1}},
        {"options": {"macro": "bad"}},
        {"options": {"effort": "quick"}},
        {"options": {"objective": "--offline"}},
        {"options": {"clockSource": "file"}},
        {"options": {"returnPath": "invalid"}},
        {"options": {"source": "abc"}},
        {"options": None},
    ],
)
def test_only_whitelisted_single_file_input(work, invalid):
    with pytest.raises(studio.RequestError):
        work.compile({**PAYLOAD, **invalid})
    assert not work.runner.calls and not list(work.studio.iterdir())


def test_fixed_controls_and_pure_constant_functions():
    top, source, opt = studio.validate(
        {
            "top": "demo",
            "source": "module demo; localparam X = $clog2(8); endmodule",
            "options": {
                "macro": "logic",
                "clockSource": "external",
                "objective": "quiet",
                "effort": "fast",
                "display": False,
                "autoEdges": 12,
                "cycles": 32,
            },
        }
    )
    assert "$clog2" in source
    assert studio.project_args(top, opt) == [
        "source.sv",
        "--top",
        "demo",
        "--out",
        ".",
        "--offline",
        "--frontend",
        "native",
        "--macro",
        "logic",
        "--objective",
        "quiet",
        "--effort",
        "fast",
        "--clock-source",
        "external",
        "--auto-edges",
        "12",
        "--cycles",
        "32",
        "--bare",
    ]


def test_invalid_json_route_and_outside_files(work):
    with service(work) as s:
        for path in (
            "/api/projects/../viewer",
            "/api/projects/v2_demo/%2e%2e",
            "/api/projects/v2_demo/layout.json",
            "/api/projects/v2_demo/zip/extra",
            "/api/projects/v2_demo%5c..%5c/zip",
            "/api/jobs/invalid",
            "/build/studio",
            "/studio.html",
            "/api/projects/absent",
            "/other",
        ):
            assert call(s, path)[0] == 404
        assert call(s, "/api/compile", "POST", b"{")[0] == 400
        assert call(s, "/api/compile", "POST", b"\xff")[0] == 400
        duplicate = b'{"top":"other","top":"demo","source":"module demo; endmodule"}'
        assert call(s, "/api/compile", "POST", duplicate)[0] == 400
        assert (
            call(
                s,
                "/api/compile",
                "POST",
                {
                    "source": "module demo; endmodule",
                    "top": "demo",
                    "args": ["release"],
                },
            )[0]
            == 400
        )
        assert call(s, "/api/compile", "POST", b"x" * (studio.MAX_BODY + 1))[0] == 413
        assert call(s, "/api/unpack", "POST", {})[0] == 404


def test_reject_hardlink_redirect(work):
    folder = work.v2 / "demo"
    outside = work.root / "private.txt"
    outside.write_text("private")
    for name in ("input.sv", "index.html", "demo.zip", "overview.png"):
        (folder / name).unlink()
        os.link(outside, folder / name)
    with service(work) as s:
        base = "/api/projects/v2_demo"
        assert call(s, base)[1]["source"] == ""
        for suffix in ["/viewer", "/photo", "/zip"]:
            assert call(s, base + suffix)[0] == 404


def test_reject_directory_redirect(work):
    original = work.v2 / "demo"
    redirected = work.v2 / "redirect"
    try:
        redirected.symlink_to(original, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            pytest.skip("symlinks unavailable")
        # Windows can restrict symlink creation even for a local directory.
        # A real junction exercises the same boundary without elevation.
        import _winapi

        _winapi.CreateJunction(str(original), str(redirected))
    with pytest.raises(studio.RequestError):
        work.locate("v2_redirect")
    assert len(work.listing()["projects"]) == 1


def test_evidence_exchange_rejects_release(work):
    pid = wait(work, work.compile(PAYLOAD))["projectId"]
    p = work.locate(pid)
    assert work.project(pid)["canRelease"]
    (p / "place.mcfunction").write_text("# different commands\n")
    with pytest.raises(studio.RequestError, match="编译产物"):
        work.release(pid, RELEASE)
    assert len(work.runner.calls) == 1


def test_session_reset_no_authority_for_old_build(work):
    pid = wait(work, work.compile(PAYLOAD))["projectId"]
    fresh = studio.Workspace(work.root, runner=Fake())
    assert (
        fresh.project(pid)["status"] == "ready" and not fresh.project(pid)["canRelease"]
    )
    with pytest.raises(studio.RequestError, match="本次会话"):
        fresh.release(pid, RELEASE)
    assert not fresh.runner.calls
    fresh.close()


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"runs": 1},
        {"install": True},
        {"runs": 3, "install": True},
        {"runs": True, "install": True},
        {"runs": 2, "install": 1},
        {**RELEASE, "destination": "here"},
    ],
)
def test_release_switches_are_explicit(work, body):
    job = wait(work, work.compile(PAYLOAD))
    with pytest.raises(studio.RequestError):
        work.release(job["projectId"], body)
    assert len(work.runner.calls) == 1


def test_fake_install_runs_only_by_explicit_request(work):
    job = wait(work, work.compile(PAYLOAD))
    second = wait(work, work.release(job["projectId"], {"install": True, "runs": 2}))
    assert second["status"] == "succeeded"
    assert work.runner.calls[-1][1] == ["release", ".", "--runs", "2"]


def test_failed_job_does_not_hold_slot_or_allow_release(work):
    work.runner.code = 1
    failed = wait(work, work.compile(PAYLOAD))
    assert (
        failed["status"] == "failed"
        and failed["error"]
        and failed["log"].endswith("compile failed\n")
    )
    assert not work.project(failed["projectId"])["canRelease"]
    assert work.project(failed["projectId"])["status"] == "failed"
    work.runner.code = 0
    passed = wait(work, work.compile(PAYLOAD))
    assert failed["projectId"] != passed["projectId"]
    assert passed["status"] == "succeeded"


def test_return_code_alone_is_not_a_proof(work):
    def incomplete(directory, args, log, cancel):
        artifacts(directory)
        write(directory / "formal/equivalence.json", {"status": "UNKNOWN"})
        return 0

    runner = work.runner
    try:
        work.runner = incomplete
        failed = wait(work, work.compile(PAYLOAD))
        assert (
            failed["status"] == "failed"
            and not work.project(failed["projectId"])["canRelease"]
        )
    finally:
        work.runner = runner


def test_trace_stream_priority_filter_and_no_unverified_samples(work):
    p = work.v2 / "demo"
    write(p / "layout.json", {"outputs": {"b": [1, 0, 0], "a": [2, 0, 0]}})
    write(p / "netlist.json", {"outputs": ["a", "b"]})
    (p / "run-trace.csv").write_text(
        "edge,sample_gt,observed,status\n0,573,10,PASS\n1,600,00,FAIL\n2,625,11,PASS\n"
    )
    (p / "reloaded.csv").write_text(
        "tick,observed,expected,status\n10,01,01,PASS\n15,00,11,PASS\n17,00,00,FAIL\n"
    )
    with service(work) as s:
        url = "/api/projects/v2_demo/trace"
        data = call(s, url)[1]
        assert data == {
            "kind": "clock",
            "total": 2,
            "outputs": ["b", "a"],
            "points": [
                {"index": 0, "tick": 573, "bits": "10"},
                {"index": 1, "tick": 625, "bits": "11"},
            ],
        }
        write(p / "osc-status.json", {"status": "FAIL"})
        assert call(s, url)[1] == {
            "kind": "manual",
            "total": 1,
            "outputs": ["b", "a"],
            "points": [{"index": 0, "tick": 10, "bits": "01"}],
        }
        report = studio.read_json(p / "report.json")
        report["game"]["status"] = "NOT_RUN"
        write(p / "report.json", report)
        assert call(s, url)[1] == {
            "kind": "none",
            "total": 0,
            "outputs": ["b", "a"],
            "points": [],
        }


@pytest.mark.parametrize("width,limit", [(1, 4096), (512, 2048)])
def test_limited_trace_payload(work, width, limit):
    p = work.v2 / "demo"
    write(p / "layout.json", {"outputs": {f"y[{i}]": [i, 0, 1] for i in range(width)}})
    (p / "reloaded.csv").write_text(
        "tick,observed,status\n" + ("2," + "1" * width + ",PASS\n") * 4500
    )
    result = work.trace("v2_demo")
    assert result["total"] == 4500 and len(result["points"]) == limit
    assert sum(len(k["bits"]) for k in result["points"]) <= 1048576


@pytest.mark.skipif(shutil.which("yosys") is None, reason="requires Yosys")
def test_real_offline_compiler_in_temporary_directory_only(tmp_path):
    pytest.importorskip("z3")
    w = studio.Workspace(tmp_path)
    try:
        source = studio.read_text(studio.ROOT / "examples" / "full_adder.sv")
        job = wait(
            w,
            w.compile(
                {"top": "full_adder", "source": source, "options": {"effort": "fast"}}
            ),
        )
        assert job["status"] == "succeeded", job["log"]
        detail = w.project(job["projectId"], detail=True)
        assert (
            detail["project"]["game"] == "NOT_RUN"
            and detail["project"]["formal"] == "PROVED"
        )
        assert detail["project"]["hasViewer"] and detail["project"]["canRelease"]
        assert not detail["project"]["hasZip"] and not (tmp_path / "build/lab").exists()
    finally:
        w.close()
def test_archive_requires_matching_receipt_and_bytes(work):
    project=work.v2/"demo"
    root="/api/projects/v2_demo"
    with service(work) as server:
        code,d,_=call(server,root+"/archive")
        assert code==200 and d["sha256"]==hashlib.sha256(b"fixture archive").hexdigest()
        (project/"demo.zip").write_bytes(b"changed after publication")
        assert call(server,root+"/archive")[0]==409
        assert call(server,root+"/zip")[0]==409
        (project/"closure.json").unlink()
        assert call(server,root)[1]["project"]["status"]=="failed"
        assert call(server,root+"/zip")[0]==404
        assert call(server,root+"/archive")[0]==404


def test_full_build_and_macro_return_path(work):
    settings={"mapper":"select","banksPerTier":2,"returnPath":"wall","autoEdges":186}
    with service(work) as server:
        code,job,_=call(server,"/api/build","POST",{**PAYLOAD,"options":settings})
        assert code==202
        assert wait(work,job["job"])["status"]=="succeeded"
        _,args=work.runner.calls[-1]
        assert "--offline" not in args
        for flag,val in [("mapper","select"),("banks-per-tier","2"),("return-path","wall"),("auto-edges","186")]:
            assert args[1+args.index("--"+flag)]==val
        project=work.project(job["job"]["projectId"])
        assert project["hasZip"] and project["closure"]=="CLOSED"


def test_book_routes_only_allow_public_files(work):
    root=work.root/"build/pdk/cells"
    (root/"DFF").mkdir(parents=True)
    (root/"index.html").write_text("book")
    (root/"DFF/input.sv").write_text("module example(); endmodule")
    (root/"DFF/other.sv").write_text("private scratch file")
    with service(work) as server:
        assert call(server,"/cells/index.html")[1]==b"book"
        assert call(server,"/cells/DFF/input.sv")[0]==200
        assert call(server,"/cells/DFF/other.sv")[0]==404
        assert call(server,"/cells/../index.html")[0]==404
@pytest.mark.parametrize("view", ["overview", "hinge", "wall_rows", "return_cell"])
def test_signed_gallery_detects_swapped_or_wrong_archive_image(work, view):
    folder = work.v2 / "demo"
    filename = view + ".png"
    photo = folder / filename
    data = b"fixture image"
    photo.write_bytes(data)
    record = dict(
        status=dict(status="PASS", total_views=1,
                    saved=[dict(file="screenshots/" + filename, bytes=len(data))]),
        archive_sha256=hashlib.sha256(b"fixture archive").hexdigest(),
        images={filename: hashlib.sha256(data).hexdigest()})
    write(folder / "photo-capture.json", record)
    path = "/api/projects/v2_demo/" + ("photo" if view == "overview" else "photos/" + view)
    with service(work) as s:
        assert call(s, path)[1] == data
        photo.write_bytes(data[::-1])
        assert call(s, path)[0] == 409
        photo.write_bytes(data)
        record["archive_sha256"] = "1" * 64
        write(folder / "photo-capture.json", record)
        assert call(s, path)[0] in (404, 409)
        assert not call(s, "/api/projects/v2_demo")[1]["photos"]
@pytest.mark.parametrize("installed", [False, True])
def test_catalog_uses_zip_world_and_checks_captured_images(work, installed):
    import zipfile
    from rededa import catalog

    folder = work.v2 / "demo"
    world = "MineChip-demo"
    (work.assets / "studio.html").write_text("const staticData=null;")
    (work.assets / "MineChip.woff2").write_bytes(b"font")
    with zipfile.ZipFile(folder / "demo.zip", "w") as z:
        z.writestr(world + "/level.dat", b"fixture")
    digest = hashlib.sha256((folder / "demo.zip").read_bytes()).hexdigest()
    seal = studio.read_json(folder / "closure.json")
    seal.update(archive_sha256=digest, timing={"clock_model": "combinational"},
                pads={"nc": []}, loads=1)
    write(folder / "closure.json", seal)
    report = studio.read_json(folder / "report.json")
    report["materials"] = {}
    report["game"].update(vectors_per_run=1, runs=["reloaded"],
                          save=("C:/private/saves/" + world) if installed else None)
    write(folder / "report.json", report)
    write(folder / "layout.json", dict(outputs={"y":[4,70,8]}, pads=[
        dict(name="y", contact=[4,70,8], socket=[4,70,8], kind="output", facing="east")]))
    (folder / "reloaded.csv").write_text("tick,observed,expected,status\n1,1,1,PASS\n")
    data = (folder / "overview.png").read_bytes()
    record = dict(status=dict(status="PASS", total_views=1,
                    saved=[dict(file="screenshots/overview.png", bytes=len(data))]),
                  archive_sha256=digest, images={"overview.png": hashlib.sha256(data).hexdigest()})
    write(folder / "photo-capture.json", record)
    info = catalog.package(work.root)
    assert info[0]["world"] == world
    assert info[0]["photos"] == 1 and "private" not in (work.root / "index.html").read_text(encoding="utf-8")
    (folder / "overview.png").write_bytes(data[::-1])
    with pytest.raises(ValueError,match="photo differs"):
        catalog.package(work.root)
    (folder / "overview.png").write_bytes(data)
    report["game"]["save"] = "OtherWorld"
    write(folder / "report.json", report)
    with pytest.raises(ValueError,match="names disagree"):
        catalog.package(work.root)
def test_complete_template_collection_has_a_distinct_read_only_namespace(work,monkeypatch):
    monkeypatch.setattr(studio,"TEMPLATES",("demo",))
    with service(work) as server:
        assert not call(server,"/api/projects")[1]["hasTemplateLibrary"]
        assert call(server,"/api/template-projects")[0]==404
        assert call(server,"/templates")[0]==404
        folder=work.stock/"demo"
        artifacts(folder,qualified=True)
        published=studio.read_json(folder/"closure.json")
        manifest=dict(format="minechip/studio-suite-1",count=1,projects=[published])
        write(work.stock/"templates.json",manifest)
        assert call(server,"/templates")[0]==200
        primary=call(server,"/api/projects")[1]
        assert primary["hasTemplateLibrary"]
        assert [p["id"] for p in primary["projects"]]==["v2_demo"]
        current=call(server,"/api/template-projects")[1]
        assert [p["id"] for p in current["projects"]]==["tpl_demo"]
        assert current["projects"][0]["collection"]=="templates"
        assert call(server,"/api/projects/tpl_demo/zip")[1]==b"fixture archive"
        assert call(server,"/api/projects/tpl_demo/release","POST",RELEASE)[0]==403
        assert call(server,"/api/projects/tpl_unknown")[0]==404
        assert not work.runner.calls
        write(folder/"closure.json",dict(published,archive_sha256="1"*64))
        assert call(server,"/api/projects/tpl_demo")[0]==409
        assert call(server,"/api/template-projects")[0]==409
        assert call(server,"/api/projects/v2_demo")[0]==200


@pytest.mark.parametrize("bad",[None,[],["bug"],[{}],[{"top":"other","archive_sha256":"0"*64,"status":"CLOSED"}]])
def test_incomplete_template_library_is_hidden(work,monkeypatch,bad):
    monkeypatch.setattr(studio,"TEMPLATES",("demo",))
    write(work.stock/"templates.json",dict(format="minechip/studio-suite-1",count=1,projects=bad))
    assert not work.published_templates()
    assert not work.listing()["hasTemplateLibrary"]
    with pytest.raises(studio.RequestError):
        work.locate("tpl_demo")
@pytest.mark.parametrize("bad",[-1,1.25,True,False,2**53,"1",[]])
def test_wall_budget_never_coerces_unsupported_numbers(bad):
    with pytest.raises(studio.RequestError):
        studio.options({"wallBudget":bad,"returnPath":"critical"})


def test_wall_budget_roundtrip(work):
    with pytest.raises(studio.RequestError):
        studio.options({"wallBudget":0,"returnPath":"auto"})
    with service(work) as server:
        for cap in (None,0,2):
            settings={"returnPath":"critical","wallBudget":cap}
            status,body,_=call(server,"/api/compile","POST",{**PAYLOAD,"options":settings})
            assert status==202
            state=wait(work,body["job"])
            assert state["status"]=="succeeded"
            project=work.project(state["projectId"],detail=True)
            assert project["options"]["wallBudget"]==cap
            args=work.runner.calls[-1][1]
            assert args[args.index("--return-path")+1]=="critical"
            if cap is None:
                assert "--wall-budget" not in args
            else:
                assert args[args.index("--wall-budget")+1]==str(cap)
def test_trace_pairs_actual_inputs_and_run_controls_in_physical_order(work):
    folder = work.v2 / "demo"
    write(folder / "layout.json", {
        "inputs": {"reset": [6, 0, 9], "en": [1, 1, 2], "clk": [2, 1, 0]},
        "outputs": {"b": [1, 0, 0], "a": [2, 0, 0]},
    })
    (folder / "run-trace.csv").write_text(
        "segment,sample_gt,run,inputs,observed,status\n"
        "run,50,1,010,10,PASS\n"
        "run,54,0,010,00,FAIL\n"
        "resume,86,0,010,11,PASS\n"
    )
    result = work.trace("v2_demo")
    assert result["inputs"] == ["reset", "en", "clk"]
    assert result["outputs"] == ["b", "a"]
    assert result["points"] == [
        dict(index=0, tick=50, bits="10", drive="010", run="1", sample=1, phase="run"),
        dict(index=1, tick=86, bits="11", drive="010", run="0", sample=3, phase="resume"),
    ]


@pytest.mark.parametrize("bad_drive", ["X", "01", "", "2"])
def test_trace_never_pairs_bad_inputs_or_fills_them_with_zero(work, bad_drive):
    folder = work.v2 / "demo"
    write(folder / "layout.json", {"inputs": {"a": [0, 0, 0]}, "outputs": {"y": [4, 0, 1]}})
    (folder / "reloaded.csv").write_text(
        "tick,inputs,expected,observed,status\n10,1,0,0,PASS\n"
        + f"14,{bad_drive},1,1,PASS\n"
    )
    result = work.trace("v2_demo")
    assert "inputs" not in result
    assert all("drive" not in row for row in result["points"])
    assert [row["bits"] for row in result["points"]] == ["0", "1"]


def test_trace_includes_short_manual_drives_but_bounds_total_bit_count(work):
    folder = work.v2 / "demo"
    write(folder / "layout.json", {
        "inputs": {f"a[{i}]": [0, 0, i] for i in range(256)},
        "outputs": {"y": [4, 0, 1]},
    })
    header = "tick,inputs,expected,observed,status\n"
    line = "10," + "1" * 256 + ",0,0,PASS\n"
    (folder / "reloaded.csv").write_text(header + line)
    snap = work.trace("v2_demo")["points"][0]
    assert snap["drive"] == "1" * 256 and "run" not in snap and "phase" not in snap
    (folder / "reloaded.csv").write_text(header + line * 4096)
    limited = work.trace("v2_demo")
    assert len(limited["points"]) == 4096 and "inputs" not in limited
    assert all("drive" not in row for row in limited["points"])
def test_optional_manual_route_does_not_substitute_clock_or_simulated_data(work):
    folder = work.v2 / "demo"
    write(folder / "layout.json", {"inputs": {"a": [0, 0, 0]}, "outputs": {"y": [4, 0, 1]}})
    (folder / "run-trace.csv").write_text(
        "sample_gt,inputs,observed,status\n12,1,0,PASS\n"
    )
    with service(work) as server:
        base = "/api/projects/v2_demo"
        assert call(server, base + "/manual")[1]["kind"] == "none"
        assert not call(server, base)[1]["project"]["hasManualTrace"]
        (folder / "reloaded.csv").write_text(
            "tick,inputs,observed,status\n20,0,1,PASS\n"
        )
        assert call(server, base)[1]["project"]["hasManualTrace"]
        assert call(server, base + "/trace")[1]["points"][0]["drive"] == "1"
        manual = call(server, base + "/manual")[1]
        assert manual["kind"] == "manual" and manual["points"][0] == {
            "tick": 20, "index": 0, "drive": "0", "bits": "1", "sample": 1,
        }
        write(folder / "reloaded_status.json", {"status": "FAILED"})
        assert call(server, base + "/manual")[1]["kind"] == "none"

def test_project_downloads_are_ordered_and_bound_to_the_signed_layout(work):
    from rededa import delivery

    root = work.v2 / "demo"
    base = "/api/projects/v2_demo"
    write(root / "layout.json", {
        "top": "demo",
        "blocks": [[-32, 65, 1, "stone"], [16, 65, 1, "redstone_lamp"]],
    })
    report = delivery.export(root)
    with service(work) as server:
        assert not call(server, base)[1]["project"]["artifacts"]
        write(root / "signoff.json", {"bindings": {"layout.json": report["source_layout_sha256"]}})
        items = call(server, base)[1]["project"]["artifacts"]
        assert list(items) == ["litematic", "nbt", "parts"]
        for key, row in items.items():
            assert row["url"] == base + "/" + key
            code, body, headers = call(server, row["url"])
            assert code == 200 and row["name"] in headers["Content-Disposition"]
            assert len(body) == row["size"]
            assert hashlib.sha256(body).hexdigest() == row["sha256"]
        target = root / "exports" / items["nbt"]["name"]
        target.write_bytes(bytes(items["nbt"]["size"]))
        assert call(server, base + "/nbt")[0] == 409
        assert call(server, base + "/litematic")[0] == 200
        write(root / "signoff.json", {"bindings": {"layout.json": "0" * 64}})
        assert call(server, base + "/litematic")[0] == 404
        assert call(server, base + "/parts")[0] == 404
