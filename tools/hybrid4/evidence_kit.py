"""Portable offline engineering evidence, with strict positive and negative receipts."""

from __future__ import annotations

import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import subprocess
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED, ZIP_STORED

from minechip.paths import ROOT
from tools.weave3_micro.meter import require
from . import diagnostic_replay, lab_io as io

FORMAT = "minechip/hybrid-evidence-1"
INDEX = "manifest.json"
NO_BINARY = {".exe", ".dll", ".pyd", ".mca", ".jar", ".class", ".pyc", ".zip"}
RECEIPTS = {"release": "result.json", "components": "stage1.json", "reference": "result.json",
            "packaging": "result.json", "cold": "compile.json", "blind": "result.json",
            "ablation": "ablation-result.json", "identity": "identity.json",
            "views": "views.json", "failed": "failed.json", "address": "result.json",
            "guard": "summary.json", "pins": "contacts.json", "postroute": "result.json",
            "screen": "screen.json", "mask-history": "result.json",
            "public-match": "result.json", "family-meter": "result.json",
            "wiring-floor": "result.json", "history": "result.json",
            "domain-study": "result.json", "rejected-socket": "result.json",
            "rejected-outlet": "result.json", "repository-gates": "result.json",
            "short-study": "study.json", "short-installation": "receipt.json",
            "short-wave": "summary.json", "pad-study": "index.json",
            "voltage-q": "result.json", "voltage-samples": "result.json",
            "observation-interop": "interop.json", "byte-control": "result.json",
            "capture": "summary.json", "mesh-cut": "receipt.json", "mesh-pair": "result.json"}

RECEIPTS.update(diagnostic_replay.NAMES)

DIAGNOSTIC_INPUTS = {
    "short-study": "minechip/staggered-array-study-1",
    "short-installation": "minechip/short-bank-install-1",
    "short-wave": "minechip/physical-address-screen-1",
    "pad-study": "minechip/pad-study-replay-1",
}


def _safe(name):
    parts = PurePosixPath(name).parts
    require(bool(name) and not PureWindowsPath(name).drive and not name.startswith("/")
            and "\\" not in name and ":" not in name and name == "/".join(parts)
            and all(not p.endswith((".", " ")) and p not in (".", "..", "")
                    and p.split(".")[0].upper() not in {"CON", "PRN", "AUX", "NUL",
                           *{f"COM{i}" for i in range(1, 10)}, *{f"LPT{i}" for i in range(1, 10)}}
                    for p in parts), "unsafe kit member")
    return name


def _files(root):
    for p in sorted(root.rglob("*")):
        require(not p.is_symlink() and p.resolve().is_relative_to(root.resolve()),
                "redirected experiment file")
        if p.is_file() and "__pycache__" not in p.parts:
            yield p


def _sha(path):
    with path.open("rb") as src:
        return file_digest(src, "sha256").hexdigest()


def _text(item):
    return (json.dumps(item, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def _entry(name):
    z = ZipInfo(_safe(name), (2026, 1, 1, 0, 0, 0))
    z.create_system, z.external_attr = 3, 0o100644 << 16
    z.compress_type = ZIP_STORED if name.endswith((".png", ".gz", ".webp", ".woff2")) else ZIP_DEFLATED
    return z


def _git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT).decode("utf8").strip()


def _sources():
    # Only the compiler, benchmark code and test inputs. No SDK, save,
    # computed project or local user configuration enters the source tree.
    names = _git("ls-files", "-z", "--", "README.md", "LICENSE", "pyproject.toml",
                 "src/rededa", "src/minechip", "examples", "tools",
                 ":(glob)benchmarks/wallclock/*/weave3/cold/**", "docs").split("\0")
    for name in names:
        if not name or Path(name).suffix.lower() in NO_BINARY:
            continue
        path = ROOT / name
        require(path.is_file() and not path.is_symlink(), "missing source input " + name)
        yield name, path


def _trial(index, folder, protocol, expected, **extra):
    require(protocol in RECEIPTS, "unknown evidence protocol")
    target = folder / RECEIPTS[protocol]
    data = io.read(target)
    if protocol in diagnostic_replay.NAMES:
        require(expected == diagnostic_replay.grade(protocol, data), "unsubstantiated screen grade")
    elif protocol == "components":
        require(data["qualified"] == 6, "incomplete admission set")
    elif protocol == "capture":
        require(data["format"] == "minechip/address-hold-screen-1" and data["status"] == "SCREENED"
                and data["verdict"] == expected == "DEFER", "unverified physical address capture")
    elif protocol in DIAGNOSTIC_INPUTS:
        require(data["format"] == DIAGNOSTIC_INPUTS[protocol] and expected in
                (("REPLAYED",) if protocol == "pad-study" else ("SCREENED", "REJECT")),
                "diagnostic observation is not a production qualification")
    elif protocol not in ("views", "cold", "pins"):
        require(data["status"] == expected, f"incorrect admission for {folder.name}")
    return dict(path=index, protocol=protocol, status=expected, sha256=_sha(target), **extra)


class Selection:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.trials = {}
        self.payload = {}
        self.links = {}

    def add(self, source, dest=None):
        source = Path(source)
        require(source.is_file() and not source.is_symlink() and
                source.resolve().is_relative_to(self.root), "missing or external evidence")
        dest = _safe(dest or "evidence/" + source.relative_to(self.root).as_posix())
        require(source.suffix.lower() not in NO_BINARY, "unexpected executable or world")
        require(self.payload.setdefault(dest, source) == source, "ambiguous evidence binding")

    def tree(self, folder, *, implementation=False):
        for p in _files(folder):
            relative = p.relative_to(folder)
            # Project interchange exports, user worlds and presentation pages
            # are separate products. Do not drop signed nested master files.
            if implementation and (relative.parts[0] in {"exports", "routing", "abcmap"}
                                   or relative.name in {"index.html", "macro.html"}
                                   or relative.suffix.lower() == ".zip"):
                continue
            self.add(p)

    def include(self, name, protocol, relative, status, **extra):
        require(name not in self.trials, "repeated trial")
        folder = self.root / _safe(relative)
        key = "evidence/" + relative
        self.trials[name] = _trial(key, folder, protocol, status, **extra)
        self.tree(folder, implementation=protocol in ("identity", "cold", "screen"))

    def components(self):
        from .stage1_replay import ADMISSIONS
        self.trials["stage1"] = _trial("evidence", self.root, "components", "PASS")
        for name in ("stage0.json", "stage0-pytest-01.xml", "stage1.json"):
            self.add(self.root / name)
        for name in io.read(self.root / "stage0.json")["files"]:
            self.add(self.root / "logs" / _safe(name))
        for _, relative, _, _ in ADMISSIONS:
            self.tree(self.root / relative)

    @classmethod
    def read(cls, root, choices):
        selected = cls(root)
        if choices.get("components"):
            selected.components()
        for item in choices.get("trials", []):
            selected.include(**item)
        from . import joint_receipt
        for name, spec in choices.get("links", {}).items():
            require(name not in selected.trials, "ambiguous logical board and trial name")
            bindings = spec["bindings"]
            report = joint_receipt.check(selected.root, selected.trials, bindings,
                                         source_prefix="evidence")
            require(report["status"] == spec["status"], "unsubstantiated board result")
            selected.links[name] = dict(bindings=bindings, report=report)
        for relative in choices.get("project_inputs", []):
            selected.tree(selected.root / _safe(relative), implementation=True)
        for relative in choices.get("supplements", []):
            p = selected.root / _safe(relative)
            require(p.exists(), "missing supplement " + relative)
            if p.is_dir():
                selected.tree(p)
            else:
                selected.add(p)
        require(selected.trials, "no replayable trials in kit")
        return selected


LAUNCHER = """# Run inside the extracted package. Use the project Python environment, without a game installation.
from hashlib import file_digest
import json, os, sys
from pathlib import Path

root = Path(__file__).resolve().parent
record = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
if record["format"] != "minechip/hybrid-evidence-1":
    raise SystemExit("invalid package manifest")
for name, item in record["files"].items():
    p = root / name
    if not p.is_file() or not p.resolve().is_relative_to(root) or p.stat().st_size != item["bytes"]:
        raise SystemExit("absent or resized file: " + name)
    with p.open("rb") as src:
        if file_digest(src, "sha256").hexdigest() != item["sha256"]:
            raise SystemExit("changed kit file: " + name)
print("Verified", len(record["files"]), "files from", record["commit"], flush=True)
if sys.argv[1:] == ["--integrity-only"]:
    raise SystemExit(0)
sys.dont_write_bytecode = True
sys.path[:0] = [str(root / "src"), str(root)]
os.environ["MINECHIP_WORKSPACE"] = str(root)
from tools.hybrid4.campaign_replay import main
main([str(root), *sys.argv[1:]])
"""

GUIDE = """# Weave 4 · 离线重放

完整解压，先核对发放时附带的 ZIP SHA-256。使用 Python 3.11 或更高版本及本项目
`pyproject.toml` 中的 Python 依赖。在解压目录执行下列命令。无需游戏、存档、
JDK、Git、联网、布线器或外部证明工具。首次完整重放包含所有原始 GT、冷链、
布尔图和四位强度 miter 的复核，耗时可能较长。

```text
python replay.py --integrity-only
python replay.py
```

选择单项时向命令追加 `--case 名称`，可重复。下列状态是封包时的原裁决。
重放失败、失效和淘汰样本的目标是复核原记录，不会把它们升级为通过。
`failed` 条目只有不完整现场和失败清单，不能代替完整时序试验。
源文件及报告位于同级目录，`trials.json` 绑定每项原始收据。
程序不安装世界，不修改来源工程，解压后的目录可以只读。

"""


def pack(target, selected, *, draft=False):
    target = Path(target)
    require(not target.exists(), "choose a new kit path")
    head = _git("rev-parse", "HEAD")
    require(_git("merge-base", io.BASE, head) == io.BASE, "unrelated source history")
    for row in selected.trials.values():
        if row["protocol"] == "repository-gates":
            from . import gate_receipt

            folder = selected.root / row["path"].removeprefix("evidence/")
            receipt = gate_receipt.verify(folder)
            require(receipt["commit"] == head and receipt["tree"] == _git("rev-parse", "HEAD^{tree}"),
                    "repository gates belong to a different tree")
    if not draft:
        require(not _git("status", "--porcelain", "--untracked-files=normal"),
                "publish only the final committed revision")
    record = dict(format=FORMAT, commit=head, baseline=io.BASE, draft=draft, files={})
    ledger = dict(format="minechip/portable-trials-1", base=io.BASE, trials=selected.trials)
    if selected.links:
        ledger["links"] = selected.links
    guide = GUIDE + "\n".join(
        f"- `{k}`　{v['protocol']}　**{v['status']}**" for k, v in selected.trials.items()) + "\n"
    paths = set()
    target.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(target, "x", compression=ZIP_DEFLATED, compresslevel=4, allowZip64=True) as z:
        def put(name, data):
            require(name.casefold() not in paths and name.casefold() != INDEX, "duplicate kit member")
            paths.add(name.casefold())
            h = sha256()
            size = 0
            entry = _entry(name)
            if isinstance(data, Path):
                entry.file_size = data.stat().st_size
                with data.open("rb") as src, z.open(entry, "w", force_zip64=True) as out:
                    while chunk := src.read(1024 * 1024):
                        h.update(chunk)
                        size += len(chunk)
                        out.write(chunk)
                require(size == data.stat().st_size, "changed file during copy")
            else:
                h.update(data)
                size = len(data)
                z.writestr(entry, data)
            record["files"][name] = dict(bytes=size, sha256=h.hexdigest())

        put("replay.py", LAUNCHER.encode())
        put("OFFLINE.md", guide.encode())
        put("trials.json", _text(ledger))
        for name, p in _sources():
            put(name, p)
        for name, p in sorted(selected.payload.items()):
            put(name, p)
        z.writestr(_entry(INDEX), _text(record))
    result = dict(bytes=target.stat().st_size, sha256=_sha(target), commit=head,
                  members=len(record["files"]) + 1, baseline=io.BASE)
    io.freeze(target.with_suffix(".sha256.json"), result, False)
    return result


def verify(target, checksum, *, destination=None):
    target = Path(target)
    require(_sha(target) == checksum, "corrupted or substituted ZIP")
    if destination:
        destination = Path(destination).resolve()
        destination.mkdir(parents=True, exist_ok=False)
    with ZipFile(target) as z:
        entries = z.infolist()
        names = {_safe(i.filename) for i in entries}
        require(len({n.casefold() for n in names}) == len(entries)
                and all(not f.is_dir() and (f.external_attr >> 16) & 0o170000 == 0o100000
                        for f in entries), "duplicate or non-file archive member")
        record = json.loads(z.read(INDEX))
        require(record["format"] == FORMAT and record["baseline"] == io.BASE
                and names == {INDEX, *record["files"]}, "missing or extra evidence")
        for entry in entries:
            with z.open(entry) as source:
                if destination:
                    out = destination / entry.filename
                    require(out.resolve().is_relative_to(destination), "unsafe archive output")
                    out.parent.mkdir(exist_ok=True, parents=True)
                    with out.open("xb") as writer:
                        shutil.copyfileobj(source, writer, length=1024 * 1024)
                    value = _sha(out)
                else:
                    value = file_digest(source, "sha256").hexdigest()
            if entry.filename != INDEX:
                require(record["files"][entry.filename] == dict(bytes=entry.file_size, sha256=value),
                        "bad signed member " + entry.filename)
    return dict(members=len(names), commit=record["commit"], sha256=checksum)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    p = actions.add_parser("pack")
    p.add_argument("root", type=Path)
    p.add_argument("choices", type=Path)
    p.add_argument("target", type=Path)
    p.add_argument("--draft", action="store_true")
    p = actions.add_parser("verify")
    p.add_argument("target", type=Path)
    p.add_argument("--sha256", required=True)
    p.add_argument("--extract", type=Path)
    args = parser.parse_args(argv)
    if args.action == "pack":
        result = pack(args.target, Selection.read(args.root, io.read(args.choices)), draft=args.draft)
    else:
        result = verify(args.target, args.sha256, destination=args.extract)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
