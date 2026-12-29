"""On-demand MineChip workbench. Only compile RTL you trust.

The service listens on IPv4 loopback, with a fresh origin-bound session token.
It is a local tool with a deliberately narrow request format, not an HDL sandbox.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from minechip.paths import ROOT, SOURCE, examples, web_assets
TOP = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
V2 = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,95}")
LOCAL = re.compile(r"s_[0-9a-f]{24}")
MAX_SOURCE = 64 * 1024
MAX_BODY = 256 * 1024
MAX_LOG = 64 * 1024
REJECT_DRAIN_SECONDS = 0.2
DEFAULTS = {
    "frontend": "native",
    "macro": "auto",
    "mapper": "auto",
    "objective": "balanced",
    "effort": "normal",
    "clockSource": "auto",
    "display": True,
    "autoEdges": 24,
    "cycles": None,
    "banksPerTier": None,
    "returnPath": "auto",
    "wallBudget": None,
}
CHOICES = {
    "frontend": ("native", "slang"),
    "macro": ("auto", "logic", "rom", "sram"),
    "mapper": ("auto", "select", "refine", "portfolio"),
    "objective": ("balanced", "compact", "speed", "quiet", "throughput", "wallclock"),
    "effort": ("fast", "normal", "high"),
    "clockSource": ("auto", "ring", "external"),
    "returnPath": ("auto", "column", "wall", "critical"),
}
TEMPLATES = (
    "full_adder",
    "add4",
    "alu",
    "counter",
    "clocked/shift_lights",
    "clocked/bcd_counter",
    "clocked/traffic_lights",
    "reference/serial_stack",
    "macros/rtl/memory_engine",
    "macros/rtl/fib_cpu",
    "macros/rtl/array_controller",
    "macros/rtl/sweep",
    "macros/rtl/pixel_count",
    "macros/rtl/bank_array",
    "macros/rtl/scratchpad",
    "macros/rtl/queue_controller",
    "macros/rtl/dual_port_ram",
    "macros/rtl/three_port_ram",
    "macros/rtl/regfile",
    "macros/rtl/march_bist",
    "macros/rtl/digit_history",
    "processor/behavioral_cpu",
    "processor/micro8",
    "processor/micro8s",
    "macros/rtl/inline_lookup",
    "macros/rtl/inline_memory",
    "macros/rtl/banked_sram",
    "macros/rtl/generated_banks",
    "macros/rtl/indirect",
    "memory/sram/sram_16x8",
    "memory/sram/sram_32x8",
    "memory/rom/display64",
)


class RequestError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def require(ok, message, code=400):
    if not ok:
        raise RequestError(code, message)


def _object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON fields")
    return obj


def options(raw):
    require(
        isinstance(raw, dict) and not raw.keys() - DEFAULTS.keys(),
        "编译参数名称不受支持",
    )
    result = {**DEFAULTS, **raw}
    for key, allowed in CHOICES.items():
        require(result[key] in allowed, f"不支持的 {key} 选项")
    require(
        result["frontend"] != "native" or result["mapper"] != "portfolio",
        "原生流程不调用 ABC，请选原生映射或显式切换到对照流程",
    )
    require(type(result["display"]) is bool, "display 必须为布尔值")
    for key, lo, hi in [("cycles", 1, 512), ("autoEdges", 4, 1024), ("banksPerTier", 1, 256)]:
        n = result[key]
        if key in ("cycles", "banksPerTier") and n is None:
            continue
        require(type(n) is int and lo <= n <= hi, f"{key} 需要 {lo} 到 {hi} 之间的整数")
    budget = result["wallBudget"]
    if budget is not None:
        require(type(budget) is int and 0 <= budget < 2**53, "墙柱上限需要非负整数")
        require(result["returnPath"] == "critical", "墙柱上限只适用于关键墙柱策略")
    require(
        result["macro"] not in {"rom", "sram"} or result["clockSource"] != "ring",
        "ROM 和 SRAM 宏不支持环形振荡器",
    )
    return result


def validate(data):
    require(
        isinstance(data, dict) and not data.keys() - {"top", "source", "options"},
        "需要 top、source 和可选的 options",
    )
    top = data.get("top")
    require(
        isinstance(top, str) and TOP.fullmatch(top),
        "顶层名需要 1 至 64 个 ASCII 字母、数字或下划线，首字符不能是数字",
    )
    require(
        not re.fullmatch(r"(?i:con|prn|aux|nul|com[0-9]|lpt[0-9])", top),
        "不能使用系统保留名称",
    )
    source = data.get("source")
    require(isinstance(source, str) and source.strip(), "缺少 SystemVerilog 源码")
    try:
        size = len(source.encode("utf8"))
    except UnicodeError as exc:
        raise RequestError(400, "源码必须使用有效的 UTF-8") from exc
    require(size <= MAX_SOURCE, "单文件 RTL 不能超过 64 KiB", 413)
    require(all(ord(c) >= 32 or c in "\t\r\n" for c in source), "源码中存在控制字符")
    # Reject file and preprocessing syntax before stripping comments. This also
    # rules out escaped identifiers and multiline directive continuations.
    require(
        not any(c in source for c in ("\x60", '"', "\\")),
        "仅支持单文件 RTL，禁止预处理指令、双引号和反斜杠",
    )
    stripped = re.sub(r"/\*.*?\*/|//[^\n\r]*", " ", source, flags=re.DOTALL)
    require(
        "$" not in re.sub(r"\$(?:clog2|bits|signed|unsigned)\b", "", source),
        "禁止文件读写、仿真和其他系统调用",
    )
    require(
        not re.search(
            r"\b(initial|final|import|export|extern|bind|config|library|program|class|primitive|specify|force|release)\b",
            stripped,
        ),
        "仅支持可综合的模块，禁止 DPI、外部库、初始化和仿真语句",
    )
    require(
        re.search(
            r"\bmodule\s+(?:(?:automatic|static)\s+)?" + re.escape(top) + r"\b",
            stripped,
        ),
        "未找到指定顶层模块",
    )
    return top, source, options(data.get("options", {}))


def safe(path, *, directory=False):
    """All caller paths are already anchored and have server-chosen basenames."""
    try:
        if path.resolve(strict=True) != path or path.is_symlink():
            return False
        if directory:
            return path.is_dir()
        return path.is_file() and path.stat().st_nlink == 1
    except (OSError, RuntimeError):
        return False


def read_text(path, limit=2 * 1024 * 1024):
    if safe(path) and path.stat().st_size <= limit:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    return ""


def read_json(path):
    try:
        data = json.loads(read_text(path, 8 * 1024 * 1024))
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError, RecursionError):
        return {}


def closed(receipt, top):
    """Require a published receipt even when an old report still says PASS."""
    return (receipt.get("format")=="rededa/closure-1" and receipt.get("top")==top
            and receipt.get("status")=="CLOSED" and receipt.get("game")=="PASS"
            and bool(re.fullmatch("[a-f0-9]{64}",str(receipt.get("archive_sha256","")))))


def hardware_files(directory, top, base):
    """Only server-chosen filenames from an intact layout receipt are downloadable."""
    folder = directory / "exports"
    row = read_json(folder / "implementation.json")
    if (row.get("format") != "minechip/implementation-1" or row.get("status") != "PASS"
            or row.get("top") != top or not isinstance(row.get("files"), dict)):
        return {}
    frozen = read_json(directory / "signoff.json").get("bindings")
    if not isinstance(frozen, dict) or not frozen.get("layout.json") or (
            row.get("source_layout_sha256") != frozen["layout.json"]):
        return {}
    result = {}
    for key, name in (("litematic", top + ".litematic"), ("nbt", top.lower() + ".nbt"),
                      ("parts", top.lower() + "-structures.zip")):
        info = row["files"].get(key)
        file = folder / name
        if (isinstance(info, dict) and info.get("name") == name and safe(file)
                and re.fullmatch("[0-9a-f]{64}", str(info.get("sha256", "")))
                and type(info.get("bytes")) is int and info["bytes"] == file.stat().st_size):
            result[key] = dict(name=name, url=base + "/" + key, size=info["bytes"],
                               sha256=info["sha256"], count=info.get("count",1))
    return result


def search_summary(directory, report):
    """Expose only bounded physical comparisons, never worker paths or diagnostics.

    Scores and Pareto flags describe the search. Only the winning row may
    reference the certified design. Reject malformed or stale comparisons.
    """
    try:
        raw = read_text(directory / "candidates.json", 16*1024*1024)
        if not raw:
            return None
        candidates = json.loads(raw)
        if not isinstance(candidates, list) or not 2 <= len(candidates) <= 2048:
            return None
        rows = []
        for index,candidate in enumerate(candidates,1):
            if not isinstance(candidate, dict):
                return None
            if "rejected" in candidate or "score" not in candidate:
                continue
            score = candidate["score"]
            if type(score) not in (int,float) or not math.isfinite(score) or not 0 <= score < 2**53:
                return None
            dims = candidate["size"]
            if (not isinstance(dims,list) or len(dims)!=3
                    or any(type(n)!=int or not 0<n<=10**6 for n in dims)):
                return None
            x,y,z = dims
            if candidate["area"] != x*z or candidate["volume"] != x*y*z:
                return None
            selected = candidate.get("selected",False) is True
            row = dict(id=index, size=dims, score=score, selected=selected,
                       pareto=candidate.get("pareto",False) is True)
            for key in ("area","volume","blocks","delay_rt","active","period_gt","stages",
                        "vias","gates","bank_limit","captures","pulse_skew_rt"):
                if key in candidate:
                    val=candidate[key]
                    if type(val)!=int or not 0<=val<2**53:
                        return None
                    row[key]=val
            for key in ("mapper","topology","schedule","return_path","channels","orientation"):
                val=candidate.get(key,"")
                if not isinstance(val,str) or (val and not re.fullmatch("[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}",val)):
                    return None
                row[key]=val
            if (any(k not in row for k in ("blocks","active","delay_rt"))
                    or (selected and (candidate!=report.get("core") or
                        any(row[k]!=report[k] for k in ("area","volume","blocks","size","delay_rt"))))):
                return None
            rows.append(row)
        if len(rows)<2 or sum(r["selected"] for r in rows)!=1:
            return None
        target = report.get("objective","balanced")
        if target not in CHOICES["objective"]:
            return None
        return dict(objective=target,attempted=len(candidates),rejected=len(candidates)-len(rows),rows=rows)
    except (KeyError,TypeError,ValueError,OverflowError,OSError,RecursionError):
        return None


def memory_heatmap(directory):
    """Use fixed-size numeric tuples in the workbench, retain the full
    provenance and individual Q names in the project's coverage.json."""
    try:
        raw=read_text(directory/"coverage.json",64*1024*1024)
        if not raw:return None
        data=json.loads(raw)
        if data["format"]!="rededa/coverage-1" or data["status"]!="PASS":return None
        banks=[]
        for name,b in data["banks"].items():
            rows=[]
            for row in b["rows"]:
                activity=[[bit["rise"],bit["fall"],bit["after_reload"],
                           bit["lamp_sensitive_samples"],bit["next_sensitive_edges"]]
                          for bit in row["bits"]]
                rows.append([row["row"],row["requested_edges"],row["changed_edges"],activity])
            access={k:b[k] for k in ("port_mode","same_read_row_edges","distinct_read_row_edges",
                "three_distinct_row_edges","same_row_write_edges","other_row_write_edges","invalid_read_edges",
                "read_ports") if k in b}
            banks.append(dict(name=name,width=b["width"],depth=b["depth"],rows=rows,summary=b["summary"],
                              access=access))
        return dict(banks=banks,measured=data["measured"],campaigns=data["campaigns"])
    except (ValueError,OSError,KeyError,TypeError,AttributeError,RecursionError):
        return None


PHOTO_NAMES = {
    "overview": "全景", "cabinet": "操作面板", "die": "整片电路", "iso": "斜视图", "console": "启动台",
    "panel": "灯与开关", "control": "运行控制", "pilot": "引脚侧视", "clock": "时钟",
    "tiers": "布线层", "top": "俯视图", "tile": "存储母版", "mask": "掩模阵列",
    "word": "存储字", "read_ports_0": "读端口 A", "read_ports_1": "读端口 B",
    "pins": "引脚", "pins_bank": "输入引脚组", "outputs_bank": "输出灯组",
    "entrance": "入口", "north": "北侧", "west": "西侧",
    "wall_rows": "墙柱阵列", "hinge": "回传接口", "return_cell": "接收单元",
    "chip": "芯片侧面", "spine": "时钟主干", "array": "阵列", "read": "读取端", "outputs": "输出灯",
}


def gallery(directory, base, archive_sha=None):
    """Use only known camera names. Never use a path supplied by a capture."""
    capture = read_json(directory/"photo-capture.json")
    status = capture.get("status")
    if not isinstance(status,dict) or status.get("status")!="PASS":
        return []
    if capture.get("archive_sha256") and archive_sha!=capture["archive_sha256"]:
        return []
    files = status.get("saved",[])
    if not isinstance(files,list):
        return []
    recorded = {e.get("file","").replace("\\","/").split("/")[-1]: e.get("bytes")
                for e in files if isinstance(e,dict) and isinstance(e.get("file"),str)}
    result = []
    images = capture.get("images")
    for name,label in PHOTO_NAMES.items():
        filename = name+".png"
        if images is not None and (not isinstance(images,dict)
                or not re.fullmatch("[a-f0-9]{64}",str(images.get(filename,"")))):
            continue
        image = directory/filename
        if filename not in recorded or not safe(image) or image.stat().st_size!=recorded[filename]:
            continue
        result.append({"id":name,"label":label,"url":base+("/photo" if name=="overview" else "/photos/"+name)})
    return result


def photo_frame(directory, archive_sha):
    """Expose a frame number only for an archive-bound replay of the stated vector."""
    cap = read_json(directory / "photo-capture.json")
    row, status = cap.get("replay"), cap.get("status")
    if (not archive_sha or cap.get("archive_sha256") != archive_sha
            or not isinstance(status, dict) or status.get("status") != "PASS"
            or not isinstance(row, dict) or type(row.get("sample")) is not int
            or row["sample"] < 1):
        return None
    sample = row["sample"]
    n = 0
    for line in read_text(directory / "test.txt").splitlines():
        if not line.startswith("test "):
            continue
        n += 1
        if n != sample:
            continue
        vector = line.split()[1:]
        if len(vector) not in (2, 3) or not all(re.fullmatch("[01]+", v) for v in vector):
            return None
        inputs, lamps = vector[:2]
        state = vector[2] if len(vector) == 3 else ""
        if (inputs, lamps, state) != (row.get("inputs"), row.get("observed"), row.get("observed_q")):
            return None
        return {"sample": sample, "bits": lamps, "inputs": inputs}
    return None


def seal(directory):
    """Bind review and release to the same generated commands and input files."""
    require(safe(directory, directory=True), "项目位置已改变", 409)
    digest = hashlib.sha256()
    for folder, dirs, files in os.walk(directory, followlinks=False):
        dirs.sort()
        for name in dirs:
            require(safe(Path(folder) / name, directory=True), "项目含重定向目录", 409)
        for name in sorted(files):
            p = Path(folder) / name
            if p.parent == directory and name in {
                "studio.json",
                "studio-compile.log",
                "studio-release.log",
            }:
                continue
            require(safe(p), "项目含链接或文件不可读", 409)
            digest.update(p.relative_to(directory).as_posix().encode("utf8") + b"\0")
            with p.open("rb") as f:
                digest.update(hashlib.file_digest(f, "sha256").digest())
    return digest.hexdigest()


def project_args(top, opt):
    args = ["source.sv", "--top", top, "--out", ".", "--offline", "--frontend", opt.get("frontend", "native")]
    for key, flag in [
        ("macro", "macro"),
        ("objective", "objective"),
        ("effort", "effort"),
        ("clockSource", "clock-source"),
        ("autoEdges", "auto-edges"),
        ("cycles", "cycles"),
    ]:
        if opt[key] is not None:
            args.extend(["--" + flag, str(opt[key])])
    if not opt["display"]:
        args.append("--bare")
    if opt.get("mapper","auto")!="auto":
        args.extend(["--mapper",opt["mapper"]])
    if opt.get("banksPerTier") is not None:
        args.extend(["--banks-per-tier",str(opt["banksPerTier"])])
    if opt.get("returnPath","auto")!="auto":
        args.extend(["--return-path",opt["returnPath"]])
    if opt.get("wallBudget") is not None:
        args.extend(["--wall-budget",str(opt["wallBudget"])])
    return args


def execute(directory, args, log, cancel):
    env = os.environ.copy()
    env.update(
        PYTHONPATH=str(SOURCE), MINECHIP_WORKSPACE=str(ROOT),
        PYTHONSAFEPATH="1", PYTHONUTF8="1", PYTHONUNBUFFERED="1"
    )
    timeout = 14400 if "--offline" not in args else 1200
    deadline = time.monotonic() + timeout
    with log.open("xb") as capture:
        proc = subprocess.Popen(
            [sys.executable, "-m", "minechip", *args],
            cwd=directory,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=capture,
            stderr=subprocess.STDOUT,
            shell=False,
        )
        try:
            pulse = time.monotonic() + 10
            while proc.poll() is None:
                if time.monotonic() >= pulse:
                    # A second design window can distinguish a live job from
                    # stale metadata even during long, silent routing phases.
                    status_path = directory / "studio.json"
                    if safe(status_path):
                        try:
                            os.utime(status_path, None)
                        except OSError:
                            pass
                    pulse = time.monotonic() + 10
                if cancel.wait(0.25) or time.monotonic() >= deadline:
                    raise TimeoutError("任务超时或工作台已关闭")
            return proc.returncode
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)


class Workspace:
    def __init__(self, root=ROOT, *, runner=execute):
        self.root = Path(root).resolve()
        self.studio = self.root / "build" / "studio"
        self.v2 = self.root / "build" / "v2"
        self.stock = self.root / "build" / "template-validation"
        self.assets = web_assets(self.root)
        self.runner = runner
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.jobs = {}
        self.latest = {}
        self.authorized = {}
        self.active = None
        self.worker = None
        for p in (self.studio.parent, self.studio):
            p.mkdir(exist_ok=True)
            require(safe(p, directory=True), "工作目录不能重定向")

    def templates(self):
        result = []
        for relative in TEMPLATES:
            p = examples(self.root) / (relative + ".sv")
            source = read_text(p, MAX_SOURCE)
            if not source:
                continue
            opt = dict(DEFAULTS)
            if p.stem == "fib_cpu":
                opt["autoEdges"] = 128
            if p.stem == "memory_engine":
                opt["autoEdges"] = 48
            if p.stem=="sweep":
                opt["autoEdges"]=96
            if p.stem=="array_controller":
                opt["autoEdges"]=52
            if p.stem in ("scratchpad","queue_controller"):
                opt["autoEdges"]=64
            if p.stem=="micro8":
                opt.update(autoEdges=186,mapper="select",banksPerTier=2)
            if p.stem=="micro8s":
                opt.update(autoEdges=186,mapper="select",returnPath="column",cycles=188)
            if p.stem=="behavioral_cpu":
                opt.update(autoEdges=186,cycles=188)
            if p.stem=="bank_array":
                opt["banksPerTier"]=2
            if relative.startswith("memory/rom/"):
                opt["macro"] = "rom"
            if relative.startswith("memory/sram/"):
                opt["macro"] = "sram"
            result.append(
                {"id": p.stem, "top": p.stem, "source": source, "options": opt}
            )
        return result

    def published_templates(self):
        """Expose the optional clean rebuilds only as a complete named collection."""
        if not safe(self.stock, directory=True):
            return {}
        manifest = read_json(self.stock / "templates.json")
        rows = manifest.get("projects")
        if (manifest.get("format") != "minechip/studio-suite-1" or not isinstance(rows,list)
                or len(rows) != len(TEMPLATES) or manifest.get("count") != len(rows)):
            return {}
        allowed = {Path(relative).stem for relative in TEMPLATES}
        index = {}
        for row in rows:
            if not isinstance(row,dict) or row.get("status") != "CLOSED":
                return {}
            name = row.get("top")
            digest = row.get("archive_sha256")
            if (not isinstance(name,str) or name not in allowed or name in index
                    or not isinstance(digest,str) or not re.fullmatch("[0-9a-f]{64}", digest)):
                return {}
            index[name] = digest
        return index

    def locate(self, pid):
        if LOCAL.fullmatch(pid):
            p = self.studio / pid
        elif pid == "demo_vex_flash8":
            p = self.root / "build" / "ember" / "flash8"
            require(closed(read_json(p / "closure.json"), "vex_flash8"),
                    "可烧录 CPU 尚未通过验收", 404)
        elif pid.startswith("v2_") and V2.fullmatch(pid[3:]):
            p = self.v2 / pid[3:]
        elif pid.startswith("tpl_") and TOP.fullmatch(pid[4:]):
            name = pid[4:]
            digest = self.published_templates().get(name)
            require(digest, "未找到已验收模板", 404)
            p = self.stock / name
            seal = read_json(p / "closure.json")
            require(closed(seal,name) and seal["archive_sha256"] == digest
                    and safe(p / (name + ".zip")), "模板实测记录已改变", 409)
        else:
            raise RequestError(404, "项目不存在")
        require(safe(p, directory=True), "项目不存在", 404)
        return p

    def job(self, jid):
        with self.lock:
            require(jid in self.jobs, "任务不存在", 404)
            job = dict(self.jobs[jid])
        log = self.locate(job["projectId"]) / ("studio-" + job["action"] + ".log")
        job["log"] = ""
        if safe(log):
            with log.open("rb") as f:
                f.seek(max(0, log.stat().st_size - MAX_LOG))
                job["log"] = (
                    f.read(MAX_LOG)
                    .decode("utf8", errors="replace")
                    .replace("\r\n", "\n")
                )
        return job

    def project(self, pid, *, detail=False):
        directory = self.locate(pid)
        local = bool(LOCAL.fullmatch(pid))
        report = read_json(directory / "report.json")
        meta = read_json(directory / "studio.json") if local else {}
        top = meta.get("top") if local else report.get("top")
        require(
            isinstance(top, str) and TOP.fullmatch(top), "项目没有有效的顶层名", 404
        )
        formal = report.get("formal", {}).get("status", "NOT_RUN")
        game = report.get("game", {}).get("status", "NOT_RUN")
        closure = read_json(directory / "closure.json")
        with self.lock:
            prev = self.latest.get(pid)
            last = self.jobs.get(prev, {}).get("status", meta.get("status"))
            can_release = pid in self.authorized
        heartbeat = False
        if local and not prev and last == "running":
            try:
                heartbeat = 0 <= time.time() - (directory/"studio.json").stat().st_mtime < 60
            except OSError:
                pass
        if (last == "running" and (prev or heartbeat)) or (not local and game == "RUNNING"):
            status = "running"
        elif last in ("failed", "running") or game == "FAILED" or formal != "PROVED":
            status = "failed"
        elif game == "PASS":
            status = "verified" if closed(closure,top) else "failed"
        else:
            status = "ready"
        base = "/api/projects/" + pid
        source = directory / ("source.sv" if local else "input.sv")
        viewer = safe(directory / "index.html")
        archive = status == "verified" and safe(directory / (top + ".zip"))
        photo = safe(directory / "overview.png")
        floor = safe(directory / "macro.html")
        bundle = safe(directory / "exports" / "macros.zip")
        attrs = {
            "id": pid,
            "top": top,
            "origin": "studio" if local else "v2",
            "collection": "studio" if local else "templates" if pid.startswith("tpl_") else "projects",
            "updated": max(
                directory.stat().st_mtime,
                (directory / "report.json").stat().st_mtime if report else 0,
            ),
            "status": status,
            "formal": formal,
            "game": game,
            "canRelease": can_release and status == "ready",
            "hasSource": safe(source),
            "hasViewer": viewer,
            "hasManualTrace": (
                status == "verified"
                and safe(directory / "run-trace.csv")
                and safe(directory / "reloaded.csv")
            ),
            "hasZip": archive,
            "artifacts": hardware_files(directory, top, base) if status in ("verified", "ready") else {},
            "viewerUrl": base + "/viewer" if viewer else None,
            "zipUrl": base + "/zip" if archive else None,
            "macroUrl": base + "/macro" if floor else None,
            "libraryUrl": base + "/library" if bundle else None,
            "closure": closure.get("status"),
            "macroInstances": report.get("macro_instances",0),
            "photoUrl": base + "/photo" if photo else None,
            **{
                k: report.get(k)
                for k in (
                    "blocks",
                    "area",
                    "volume",
                    "size",
                    "delay_rt",
                    "registers",
                    "vectors",
                )
            },
        }
        if not detail:
            return attrs
        if local:
            opts = meta.get("options", dict(DEFAULTS))
        else:
            recipe = read_json(directory / "recipe.json")
            physical = recipe.get("physical", {})
            opts = {
                **DEFAULTS,
                "frontend": "native" if recipe.get("frontend") == "native" else "slang",
                "display": recipe.get("display", True),
                "objective": physical.get("objective", "balanced"),
                "clockSource": physical.get("clock_source", "auto"),
                "effort": physical.get("effort", "normal"),
                "autoEdges": recipe.get("auto_edges", 24),
                "cycles": recipe.get("cycles"),
                "banksPerTier": physical.get("bank_limit"),
                "returnPath": physical.get("return_path","auto"),
                "wallBudget": physical.get("wall_budget"),
                "mapper":physical.get("mapper") if physical.get("mapper") in CHOICES["mapper"] else "auto",
            }
            macro = report.get("macro", {})
            if macro.get("kind") == "ROM":
                opts["macro"] = "rom"
            if macro.get("mode") == "1RW":
                opts["macro"] = "sram"
        design=read_text(source)
        if not local and safe(directory / "memory-models.v"):
            models=read_text(directory / "memory-models.v")
            if models and design.endswith("\n"+models):
                design=design[:-len(models)-1]
        memory=read_json(directory / "memory.json")
        return {
            "project": attrs,
            "photos": gallery(directory,base,closure.get("archive_sha256")) if photo else [],
            "photoFrame": photo_frame(directory, closure.get("archive_sha256")) if photo else None,
            "report": report,
            "source": design,
            "signoff": closure,
            "heatmap": memory_heatmap(directory),
            "search": search_summary(directory,report),
            "binding": memory.get("binding"),
            "options": opts,
            "job": self.job(prev) if prev else None,
        }

    def listing(self, *, templates=False):
        projects = []
        catalog = self.published_templates()
        if templates:
            require(catalog, "本机没有完整的模板实测库", 404)
        library = (self.stock, "tpl_") if templates else (self.v2, "v2_")
        for parent, prefix in ((self.studio, ""), library):
            if not safe(parent, directory=True):
                continue
            for directory in parent.iterdir():
                try:
                    projects.append(self.project(prefix + directory.name))
                except (RequestError, OSError, TypeError, AttributeError):
                    continue
        if not templates and safe(self.root / "build" / "ember" / "flash8", directory=True):
            try:
                projects.append(self.project("demo_vex_flash8"))
            except (RequestError, OSError, TypeError, AttributeError):
                pass
        if templates:
            ready = {p["top"] for p in projects if p["collection"] == "templates"
                     and p["status"] == "verified" and p["hasZip"]}
            require(ready == set(catalog), "模板实测工程缺失或与记录不一致", 409)
        with self.lock:
            active = self.job(self.active) if self.active else None
        return {
            "projects": sorted(projects, key=lambda p: -p["updated"]),
            "hasTemplateLibrary": bool(catalog),
            "active": active,
        }

    def pads(self, pid):
        """Expose the pin correspondence only, without unpacking the voxel list."""
        folder = self.locate(pid)
        layout = folder / "layout.json"
        response = {"pads": [], "spawn": []}
        if not safe(layout):
            return response
        # layouts can exceed 16 MiB; the compiler emits spawn and pads before
        # the block list. Read only its bounded prefix, then decode two arrays.
        chunks = []
        with layout.open(encoding="utf-8-sig") as stream:
            for _ in range(32):
                part = stream.read(256 * 1024)
                if not part:
                    break
                chunks.append(part)
                if '"blocks"' in part:
                    break
        header = "".join(chunks)
        decoder = json.JSONDecoder()

        def array(name):
            m = re.search(r'"' + name + r'"\s*:\s*', header)
            if m:
                try:
                    values, _ = decoder.raw_decode(header, m.end())
                    if isinstance(values, list):
                        return values
                except (ValueError, RecursionError):
                    pass
            return []

        def xyz(value):
            return (
                isinstance(value, list)
                and len(value) == 3
                and all(type(i) is int for i in value)
            )

        spawn = array("spawn")
        if xyz(spawn):
            response["spawn"] = spawn
        audit = folder / "pin-audit.json"
        record = read_json(audit if audit.exists() else folder / "pin-map.json")
        nc = set()
        if record.get("status") == "PASS" and isinstance(record.get("nc"), list):
            nc = {name for name in record["nc"] if isinstance(name, str)}
        for pin in array("pads"):
            if (
                not isinstance(pin, dict)
                or not isinstance(pin.get("name"), str)
                or pin.get("kind") not in ("input", "output", "clock", "run")
                or pin.get("facing") not in ("north", "south", "east", "west")
                or not xyz(pin.get("contact"))
                or not xyz(pin.get("socket"))
            ):
                continue
            response["pads"].append(
                {
                    **{
                        k: pin[k]
                        for k in ("name", "kind", "contact", "socket", "facing")
                    },
                    "nc": pin["kind"] == "input" and pin["name"] in nc,
                }
            )
        return response

    def trace(self, pid, *, manual=False):
        """Only report actual lamp reads. Never substitute simulation vectors."""
        project = self.project(pid)
        folder = self.locate(pid)
        # layout.json emits physical port order before its much larger block
        # list. Avoid unpacking an entire SERV layout on every scrub request.
        inputs, outputs = [], []
        layout = folder / "layout.json"
        if safe(layout):
            with layout.open(encoding="utf-8-sig") as f:
                prefix = f.read(512 * 1024)
            def port_order(key):
                match = re.search(r'"' + key + r'"\s*:\s*', prefix)
                if match:
                    try:
                        ports, _ = json.JSONDecoder().raw_decode(prefix, match.end())
                        if isinstance(ports, dict):
                            return list(ports)
                    except (ValueError, RecursionError):
                        pass
                return []

            inputs, outputs = port_order("inputs"), port_order("outputs")
        if not outputs:
            ports = read_json(folder / "netlist.json").get("outputs", [])
            if isinstance(ports, (dict, list)):
                outputs = list(ports)
        empty = {"kind": "none", "total": 0, "outputs": outputs, "points": []}
        if project["status"] != "verified" or not outputs:
            return empty
        limit = min(4096, 1048576 // len(outputs))
        if not limit:
            return empty
        for kind, filename, status_file, clock in (
            ("clock", "run-trace.csv", "osc-status.json", "sample_gt"),
            ("manual", "reloaded.csv", "reloaded_status.json", "tick"),
        ):
            if manual and kind == "clock":
                continue
            source = folder / filename
            status = folder / status_file
            if not safe(source) or (
                status.exists() and read_json(status).get("status") != "PASS"
            ):
                continue
            points, drives = [], []
            drive_limit = 1048576 // (len(outputs) + len(inputs)) if inputs else 0
            total = 0
            try:
                with source.open(encoding="utf-8-sig", newline="") as f:
                    for number, row in enumerate(csv.DictReader(f), 1):
                        bits = row.get("observed") or ""
                        tick = row.get(clock) or ""
                        if (
                            row.get("status") != "PASS"
                            or len(bits) != len(outputs)
                            or not re.fullmatch("[01]+", bits)
                            or row.get("expected", bits) != bits
                            or not re.fullmatch("[0-9]{1,18}", tick)
                        ):
                            continue
                        if total < limit:
                            snap = {"index": total, "tick": int(tick), "bits": bits}
                            points.append(snap)
                            drive = row.get("inputs", "")
                            if (
                                total < drive_limit
                                and isinstance(drive, str)
                                and len(drive) == len(inputs)
                                and re.fullmatch("[01]+", drive)
                            ):
                                item = {"drive": drive, "sample": number}
                                if (
                                    kind == "clock"
                                    and row.get("segment") in ("run", "resume")
                                    and row.get("run") in ("0", "1")
                                ):
                                    item.update(phase=row["segment"], run=row["run"])
                                drives.append(item)
                        total += 1
            except (OSError, UnicodeError, csv.Error):
                continue
            if points:
                result = {"kind": kind, "total": total, "outputs": outputs, "points": points}
                if len(drives) == len(points):
                    # Keep drive and lamp order from the same physical design.
                    # Partial or legacy inputs leave the older output-only API intact.
                    result["inputs"] = inputs
                    for point, drive in zip(points, drives, strict=True):
                        point.update(drive)
                return result
        return empty

    def _available(self):
        require(not self.cancel.is_set(), "工作台正在关闭", 503)
        require(not self.active, "已有编译或发布任务在运行，请稍后再试", 409)

    def compile(self, data, *, build=False):
        top, source, opt = validate(data)
        with self.lock:
            self._available()
            require(safe(self.studio, directory=True), "工作目录已改变", 409)
            pid = "s_" + secrets.token_hex(12)
            directory = self.studio / pid
            directory.mkdir()
            with (directory / "source.sv").open(
                "x", encoding="utf8", newline="\n"
            ) as f:
                f.write(source)
            args=project_args(top,opt)
            if build:
                args.remove("--offline")
                args.extend(["--world", "--install"])
            return self._start(pid,"build" if build else "compile",args,{"top":top,"options":opt})

    def release(self, pid, data):
        require(
            isinstance(data, dict)
            and data.keys() == {"install", "runs"}
            and type(data["install"]) is bool
            and type(data["runs"]) is int
            and data["runs"] in (1, 2),
            "发布需要明确 install 布尔值和 1 或 2 次复验",
        )
        with self.lock:
            self._available()
            require(
                pid in self.authorized, "只可发布本次会话中已通过离线编译的项目", 403
            )
            directory = self.locate(pid)
            digest, meta = self.authorized[pid]
            require(seal(directory) == digest, "编译产物发生变化，请重新编译", 409)
            require(
                not (directory / (meta["top"] + ".zip")).exists(),
                "项目已存在存档，不能覆盖",
                409,
            )
            args = ["release", ".", "--runs", str(data["runs"])]
            if not data["install"]:
                args.append("--no-install")
            del self.authorized[pid]
            return self._start(pid, "release", args, meta)

    def _start(self, pid, action, args, meta):
        jid = secrets.token_hex(12)
        directory = self.locate(pid)
        job = {
            "id": jid,
            "projectId": pid,
            "action": action,
            "status": "running",
            "started": time.time(),
            "finished": None,
            "error": None,
        }

        def save(status):
            tmp = directory / ("metadata-" + secrets.token_hex(8) + ".tmp")
            with tmp.open("x", encoding="utf8") as f:
                json.dump(
                    {**meta, "status": status, "action": action}, f, ensure_ascii=False
                )
            tmp.replace(directory / "studio.json")

        def run():
            evidence = None
            error = None
            try:
                exit_code = self.runner(
                    directory,
                    args,
                    directory / ("studio-" + action + ".log"),
                    self.cancel,
                )
                require(exit_code == 0, f"任务退出码 {exit_code}，请查看日志", 422)
                report = read_json(directory / "report.json")
                require(
                    report.get("top") == meta["top"]
                    and report.get("formal", {}).get("status") == "PROVED",
                    "缺少有效的形式证明结果",
                    422,
                )
                if action == "compile":
                    require(
                        report.get("game", {}).get("status") == "NOT_RUN"
                        and read_json(directory/"closure.json").get("status")=="LAYOUT_PROVED",
                        "离线编译状态异常",
                        422,
                    )
                    required = [
                        "layout.json",
                        "physical.json",
                        "test.txt",
                        "place.mcfunction",
                        "lab.json",
                        "formal/equivalence.json",
                        "index.html",
                    ]
                    require(
                        all(safe(directory / name) for name in required),
                        "离线编译产物不完整",
                        422,
                    )
                    require(
                        read_json(directory / "formal" / "equivalence.json").get(
                            "status"
                        )
                        == "PROVED",
                        "形式验证报告未通过",
                        422,
                    )
                    evidence = seal(directory)
                else:
                    require(
                        report.get("game", {}).get("status") == "PASS"
                        and closed(read_json(directory/"closure.json"),meta["top"])
                        and safe(directory / (meta["top"] + ".zip")),
                        "缺少实机通过报告或存档",
                        422,
                    )
            # A worker failure must always transition the job out of RUNNING.
            except Exception as exc:  # noqa: BLE001
                error = str(exc)[:500] or "任务未能完成"
            with self.lock:
                try:
                    save("failed" if error else "succeeded")
                except OSError as exc:
                    error = "无法保存项目状态：" + str(exc)
                if evidence and not error:
                    self.authorized[pid] = (evidence, meta)
                job.update(
                    status="failed" if error else "succeeded",
                    finished=time.time(),
                    error=error,
                )
                self.active = None

        save("running")
        self.jobs[jid] = job
        self.latest[pid] = jid
        self.active = jid
        self.worker = threading.Thread(
            target=run, name="minechip-studio-job", daemon=True
        )
        self.worker.start()
        return self.job(jid)

    def close(self):
        with self.lock:
            self.cancel.set()
            worker = self.worker
        if worker:
            worker.join(timeout=12)


CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; "
    "frame-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)
VIEWER_CSP = (
    "sandbox allow-scripts allow-downloads; default-src 'none'; script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; img-src data: blob:; font-src data:; worker-src blob:; "
    "frame-ancestors 'self'; base-uri 'none'; form-action 'none'"
)


class Handler(BaseHTTPRequestHandler):
    server_version = "MineChip"
    sys_version = ""

    def log_message(self, *_):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(12)

    def _headers(self, status, mime, size, *, viewer=False, archive=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(size))
        if status >= 400:
            self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", VIEWER_CSP if viewer else CSP)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "SAMEORIGIN" if viewer else "DENY")
        if archive:
            self.send_header("Content-Disposition", f'attachment; filename="{archive}"')
        self.end_headers()

    def _json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        self._headers(status, "application/json; charset=utf-8", len(body))
        self.wfile.write(body)

    def _reject(self, status, message):
        """Send the error first, then discard only in-flight transport bytes.

        Closing a socket with an unread POST body can reset the connection on
        Windows before the client sees the response. Do not trust a rejected
        Content-Length or wait for a complete body. Nothing here re-enters the
        request parser, and closure has both an absolute deadline and byte cap.
        """
        self.close_connection = True
        try:
            self._json({"error": message}, status)
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_WR)
            deadline = time.monotonic() + REJECT_DRAIN_SECONDS
            remaining = MAX_BODY
            while remaining > 0:
                timeout = deadline - time.monotonic()
                if timeout <= 0:
                    break
                self.connection.settimeout(timeout)
                data = self.connection.recv(min(16384, remaining))
                if not data:
                    break
                remaining -= len(data)
        except OSError:
            # The peer may have disconnected already or stopped sending.
            pass

    def _file(self, path, mime, *, expected_sha=None, **meta):
        require(safe(path), "文件不存在", 404)
        with path.open("rb") as stream:
            if expected_sha is not None:
                require(hashlib.file_digest(stream,"sha256").hexdigest()==expected_sha,
                        "存档与签核证据不一致",409)
                stream.seek(0)
            self._headers(200, mime, os.fstat(stream.fileno()).st_size, **meta)
            shutil.copyfileobj(stream, self.wfile, length=128 * 1024)

    def _guard(self, write):
        require(
            self.headers.get_all("Host", []) == [self.server.host], "Host 无效", 403
        )
        origins = self.headers.get_all("Origin", [])
        require(
            origins == [self.server.origin] or (not write and not origins),
            "需要工作台同源请求",
            403,
        )
        sites = self.headers.get_all("Sec-Fetch-Site", [])
        require(
            not sites or sites == ["same-origin"] or (not write and sites == ["none"]),
            "拒绝跨站请求",
            403,
        )
        require(not self.headers.get_all("Transfer-Encoding"), "不支持分块请求")
        if write:
            tokens = self.headers.get_all("X-Studio-Token", [])
            require(
                len(tokens) == 1
                and tokens[0].isascii()
                and secrets.compare_digest(tokens[0], self.server.token),
                "会话令牌无效，请刷新页面",
                403,
            )
        raw = self.path.partition("?")[0]
        require(
            re.fullmatch(r"/[a-zA-Z0-9._/-]*", raw)
            and ".." not in raw
            and "//" not in raw,
            "无效路径",
            404,
        )
        return raw

    def _get(self, path):
        w = self.server.workspace
        if path in ("/", "/templates"):
            if path == "/templates":
                require(w.published_templates(), "本机没有完整的模板实测库", 404)
            html = read_text(w.assets / "studio.html")
            require("__STUDIO_TOKEN__" in html, "工作台页面缺少会话令牌占位符", 503)
            page = html.replace("__STUDIO_TOKEN__", self.server.token).encode()
            self._headers(200, "text/html; charset=utf-8", len(page))
            self.wfile.write(page)
            return
        if path == "/favicon.ico":
            return self._headers(204, "image/x-icon", 0)
        if path == "/Geist.woff2":
            return self._file(w.assets / "Geist.woff2", "font/woff2")
        if path == "/MineChip.woff2":
            return self._file(w.assets / "MineChip.woff2", "font/woff2")
        if path == "/MineChip-LICENSE.txt":
            return self._file(w.assets / "MineChip-LICENSE.txt", "text/plain; charset=utf-8")
        if path == "/minechip-mark.svg":
            return self._file(w.assets / "minechip-mark.svg", "image/svg+xml",viewer=True)
        if path == "/Geist-LICENSE.txt":
            return self._file(
                w.assets / "Geist-LICENSE.txt", "text/plain; charset=utf-8"
            )
        if path.startswith("/memory/"):
            return self._memory(path[len("/memory/"):])
        if path == "/api/masters":
            from .. import masterbook
            try:
                masters=masterbook.templates(w.root/"build"/"memory-pdk")
                for item in masters:
                    item["options"]=options(item["options"])
            except (ValueError,OSError,KeyError,TypeError) as e:
                raise RequestError(409,"存储宏库不完整，请先复核母版") from e
            return self._json({"masters":masters})
        if path == "/api/templates":
            return self._json({"templates": w.templates()})
        if path in ("/api/projects", "/api/template-projects"):
            return self._json(w.listing(templates=path == "/api/template-projects"))
        book = re.fullmatch(r"/cells/(index\.html|book\.json|(?:cells|pins|arcs|truth|bom)\.csv|"
                            r"[A-Z][A-Z0-9_]{0,40}/(?:index\.html|input\.sv|projection\.svg|cell\.json|"
                            r"macro\.html|formal/(?:equivalence\.json|proof\.smt2)))",path)
        if book:
            file=w.root/"build"/"pdk"/"cells"/book[1]
            suffix=file.suffix
            mime={".html":"text/html; charset=utf-8",".json":"application/json; charset=utf-8",
                  ".csv":"text/csv; charset=utf-8",".svg":"image/svg+xml"}.get(suffix,"text/plain; charset=utf-8")
            return self._file(file,mime,viewer=True)
        photo = re.fullmatch(r"/api/projects/([a-zA-Z0-9_-]+)/photos/([a-z_0-9]+)",path)
        if photo:
            pid,name=photo.groups()
            directory=w.locate(pid)
            allowed=gallery(directory,"",read_json(directory/"closure.json").get("archive_sha256"))
            require(any(item["id"]==name for item in allowed),"没有这张游戏截图",404)
            data=read_json(directory/"photo-capture.json").get("images",{})
            sha=data.get(name+".png") if isinstance(data,dict) else None
            return self._file(directory/(name+".png"),"image/png",expected_sha=sha)
        job = re.fullmatch(r"/api/jobs/([0-9a-f]{24})", path)
        if job:
            return self._json({"job": w.job(job[1])})
        m = re.fullmatch(
            r"/api/projects/([a-zA-Z0-9_-]+)(?:/(viewer|zip|photo|trace|manual|pads|macro|archive|library|bundle|litematic|nbt|parts))?", path
        )
        if m:
            pid, endpoint = m.groups()
            if not endpoint:
                return self._json(w.project(pid, detail=True))
            if endpoint in ("trace", "manual"):
                return self._json(w.trace(pid, manual=endpoint == "manual"))
            if endpoint == "pads":
                return self._json(w.pads(pid))
            project = w.project(pid)
            directory = w.locate(pid)
            if endpoint == "viewer":
                return self._file(
                    directory / "index.html", "text/html; charset=utf-8", viewer=True
                )
            if endpoint == "photo":
                receipt=read_json(directory/"photo-capture.json")
                if receipt:
                    allowed=gallery(directory,"",read_json(directory/"closure.json").get("archive_sha256"))
                    require(any(x["id"]=="overview" for x in allowed),"截图记录不匹配",409)
                sha=(receipt.get("images") or {}).get("overview.png")
                return self._file(directory / "overview.png", "image/png",expected_sha=sha)
            if endpoint == "macro":
                return self._file(directory / "macro.html", "text/html; charset=utf-8", viewer=True)
            if endpoint in ("litematic","nbt","parts"):
                item = project["artifacts"].get(endpoint)
                require(item is not None, "本工程未生成该格式", 404)
                return self._file(directory / "exports" / item["name"],
                                  "application/zip" if endpoint == "parts" else "application/octet-stream",
                                  archive=item["name"], expected_sha=item["sha256"])
            if endpoint in ("archive","bundle","library"):
                is_world=endpoint == "archive"
                require(project["hasZip" if is_world else "libraryUrl"],"该工程暂无相应导出文件",404)
                filename=project["top"]+(".zip" if is_world else "-macros.zip")
                file=directory/(filename if is_world else "exports/macros.zip")
                require(safe(file),"导出路径已变更",409)
                if endpoint=="library":
                    return self._file(file,"application/zip",archive=filename)
                require(file.stat().st_size<=64*1024*1024,"请直接从工程目录复制大文件",413)
                blob=file.read_bytes()
                sha=hashlib.sha256(blob).hexdigest()
                if is_world:
                    expected=read_json(directory/"closure.json").get("archive_sha256")
                    require(expected==sha,"存档与签核证据不一致",409)
                return self._json({"filename":filename,"sha256":sha,"payload":base64.b64encode(blob).decode("ascii")})
            require(project["hasZip"], "尚无已通过实机验证的存档", 404)
            name = project["top"] + ".zip"
            expected=read_json(directory/"closure.json").get("archive_sha256")
            require(bool(expected),"整片签核证据已失效",409)
            return self._file(directory / name, "application/zip", archive=name,expected_sha=expected)
        raise RequestError(404, "接口不存在")

    def _memory(self, path):
        """Only known view names belonging to locally registered masters."""
        from .. import masterbook
        folder=self.server.workspace.root/"build"/"memory-pdk"
        try:
            if path == "index.html":
                # Render trusted application code with escaped, inert data.
                doc=masterbook.page(masterbook.artwork(folder)).encode("utf8")
                self._headers(200,"text/html; charset=utf-8",len(doc))
                return self.wfile.write(doc)
            records=masterbook.records(folder)
            if path == "bundle":
                archive=folder/"exports"/"macros.zip"
                require(safe(archive),"宏库压缩包不存在",404)
                require(archive.stat().st_size<=64*1024*1024,"请直接从工程目录复制大文件",413)
                expected=masterbook.bundle_digest(folder,records)
                content=masterbook.local(archive,expected)
                return self._json({"filename":"MineChip-macros.zip","sha256":expected,
                                   "payload":base64.b64encode(content).decode("ascii")})
            if path == "exports/macros.zip":
                return self._file(folder/path,"application/zip",archive="MineChip-macros.zip",
                    expected_sha=masterbook.bundle_digest(folder,records))
            name,sep,rel=path.partition("/")
            if name=="use" and sep:
                for item in records.values():
                    temp=masterbook.template(item)
                    if rel==temp["top"]+".sv":
                        masterbook.checked(folder,item)
                        data=temp["source"].encode("utf8")
                        self._headers(200,"text/plain; charset=utf-8",len(data),archive=rel)
                        return self.wfile.write(data)
            require(name in records and sep,"没有这份母版",404)
            entry=masterbook.checked(folder,records[name])
            allowed={"macro.html","abstract.json","formal/equivalence.json","image.hex","bom.csv",
                     *(name+ext for ext in (".lef",".lib",".sv",".svg",".blackbox.v"))}
            require(rel in allowed and rel in entry["files"],"没有这份母版视图",404)
            suffix=Path(rel).suffix
            mime={".html":"text/html",".json":"application/json",".svg":"image/svg+xml",
                  ".csv":"text/csv"}.get(suffix,"text/plain")+"; charset=utf-8"
            return self._file(folder/name/rel,mime,viewer=True,expected_sha=entry["files"][rel],
                              archive=None if rel in {"formal/equivalence.json","macro.html"} else Path(rel).name)
        except RequestError:
            raise
        except (ValueError,OSError,KeyError,TypeError,AttributeError,struct.error) as e:
            raise RequestError(409,"母版或物理视图不完整，请先复核存储宏库") from e

    def _post(self, path):
        w = self.server.workspace
        lengths = self.headers.get_all("Content-Length", [])
        require(
            len(lengths) == 1 and re.fullmatch("[0-9]{1,9}", lengths[0]),
            "缺少有效的 Content-Length",
            411,
        )
        size = int(lengths[0])
        require(0 < size <= MAX_BODY, "请求过大或为空", 413)
        require(
            len(self.headers.get_all("Content-Type", [])) == 1
            and self.headers.get_content_type() == "application/json",
            "请求必须为 application/json",
            415,
        )
        raw = self.rfile.read(size)
        require(len(raw) == size, "请求体不完整")
        try:
            data = json.loads(raw.decode("utf8"), object_pairs_hook=_object)
        except (UnicodeError, ValueError, RecursionError) as exc:
            raise RequestError(400, "无效的 JSON 请求") from exc
        if path in ("/api/compile","/api/build"):
            job = w.compile(data,build=path=="/api/build")
        elif m := re.fullmatch(r"/api/projects/([a-zA-Z0-9_-]+)/release", path):
            job = w.release(m[1], data)
        else:
            raise RequestError(404, "接口不存在")
        self._json({"job": job}, 202)

    def _respond(self, write):
        try:
            path = self._guard(write)
            if write:
                self._post(path)
            else:
                self._get(path)
        except RequestError as exc:
            self._reject(exc.code, str(exc))
        except (TimeoutError, ConnectionError):
            self.close_connection = True
        except (OSError, ValueError, TypeError, RuntimeError, AttributeError, KeyError):
            self._reject(500, "工作台无法读取项目或处理请求")

    def do_GET(self):
        self._respond(False)

    def do_POST(self):
        self._respond(True)

    def _unsupported(self):
        self._reject(405, "仅支持 GET 和 POST 请求")

    do_OPTIONS = do_PUT = do_PATCH = do_DELETE = do_TRACE = _unsupported


class StudioServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, workspace, port=0):
        self.workspace = workspace
        self.token = secrets.token_urlsafe(32)
        super().__init__(("127.0.0.1", port), Handler)
        self.host = (
            "127.0.0.1" if self.server_port == 80 else f"127.0.0.1:{self.server_port}"
        )
        self.origin = "http://" + self.host

    def server_close(self):
        super().server_close()
        self.workspace.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--no-open", action="store_true", help="do not open the default browser"
    )
    parser.add_argument(
        "--port", type=int, default=0, help="loopback port, 0 selects an available port"
    )
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("port must be between 0 and 65535")
    with StudioServer(Workspace(), args.port) as server:
        url = server.origin + "/"
        print(f"MineChip Studio  {url}", flush=True)
        print("仅编译你信任的 RTL。按 Ctrl+C 关闭工作台。", flush=True)
        if not args.no_open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
