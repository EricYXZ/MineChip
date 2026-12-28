"""Independent RTL front-end for equivalence checking.

There is deliberately no import of the native mapper, RTL lowering or placement.
Yosys elaborates fresh source, then bit-blasts to simple gates and DFFs.
Never choose concrete values for undefined bits. After checking the source,
mark only missing leaves of memory_map's non-power-of-two read trees as X.
Every X is a fresh free variable in the miter, including invalid addresses.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from graphlib import TopologicalSorter
from pathlib import Path

Bit = int | str
_IDENT = re.compile(r"[a-zA-Z_][a-zA-Z0-9_$]*")
_INCLUDE = re.compile(r'(?m)^([ \t]*\x60include[ \t]+)"([^"\r\n]+)"')
_DEFINE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:=[A-Za-z0-9_'.+-]+)?")
_MEM_ATOM = re.compile(
    r'//[^\r\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\$readmem[hb]\b', re.DOTALL
)
_MEM_FILE = re.compile(r'\s*\(\s*"([^"\r\n]+)"\s*,')
_MEM_NAME = re.compile(r"(?:[\w .-]+/)*[\w .-]+\.(?:hex|mem|memh|memb)", re.IGNORECASE)
# Pin order is deliberately explicit. For Yosys $_MUX_, A is selected on S=0.
_PINS = {
    "BUF": "A",
    "NOT": "A",
    "AND": "AB",
    "OR": "AB",
    "XOR": "AB",
    "XNOR": "AB",
    "NAND": "AB",
    "NOR": "AB",
    "ANDNOT": "AB",
    "ORNOT": "AB",
    "MUX": "ABS",
    "NMUX": "ABS",
    "AOI3": "ABC",
    "OAI3": "ABC",
    "AOI4": "ABCD",
    "OAI4": "ABCD",
}


@dataclass
class Reference:
    inputs: dict[str, int]
    outputs: dict[str, Bit]
    state: dict[str, int]
    next_state: dict[str, Bit]
    clock: str | None
    gates: list[tuple[int, str, tuple[Bit, ...]]]
    source_digest: str
    tool: str
    alias_matches: dict[str, str]


def _stage_sources(path, out: Path, include_dirs, defines):
    """Give the toolchain short portable filenames even across a WSL shim."""
    files = [path] if isinstance(path, (str, Path)) else list(path)
    if not files:
        raise ValueError("empty source list")
    files = [Path(x).resolve(strict=True) for x in files]
    dirs = [include_dirs] if isinstance(include_dirs, (str, Path)) else include_dirs
    dirs = [Path(x).resolve(strict=True) for x in dirs]
    names: dict[Path, str] = {}
    digest = hashlib.sha256()
    images = {}
    roots = {f.parent for f in files}
    archive = out / "rtl"
    archive.mkdir(exist_ok=True)
    if archive.is_symlink() or archive.resolve().parent != out.resolve():
        raise ValueError("unsafe RTL archive directory")
    entries = []
    image_indices = {}

    def stage_images(file, text, entry):
        # Read only literal data dependencies adjacent to an explicit source
        # or in one of its subdirectories. Do not glob a project or follow a
        # symlink outside it. Comments and ordinary HDL strings are inert.
        edits = []
        for token in _MEM_ATOM.finditer(text):
            if not token[0].startswith("$readmem"):
                continue
            match = _MEM_FILE.match(text, token.end())
            if not match:
                raise ValueError("readmem requires a literal relative image filename")
            rel = match[1]
            if not _MEM_NAME.fullmatch(rel) or ".." in rel.split("/"):
                raise ValueError(f"unsafe or unsupported readmem filename {rel!r}")
            src = (file.parent / rel).resolve(strict=True)
            if (
                not src.is_relative_to(file.parent)
                or not any(src.is_relative_to(root) for root in roots)
                or src.suffix.lower() not in {".hex", ".mem", ".memh", ".memb"}
                or not src.is_file()
            ):
                raise ValueError(f"readmem file outside RTL source tree {rel!r}")
            if src not in images:
                size = src.stat().st_size
                if (
                    size > 4 * 1024**2
                    or size + sum(i["bytes"] for i in images.values()) > 16 * 1024**2
                ):
                    raise ValueError("oversize readmem dependencies")
                data = src.read_bytes()
                sha = hashlib.sha256(data).hexdigest()
                name = "gold_mem_" + sha + src.suffix.lower()
                target = out / name
                if target.exists():
                    if target.is_symlink() or target.read_bytes() != data:
                        raise ValueError(f"conflicting staged image {name}")
                else:
                    with target.open("xb") as stream:
                        stream.write(data)
                image_indices[src] = len(images)
                images[src] = {
                    "literal": rel,
                    "file": name,
                    "bytes": len(data),
                    "sha256": sha,
                }
                digest.update(len(data).to_bytes(8, "big"))
                digest.update(data)
            entry["images"].append(image_indices[src])
            edits.append((match.start(1), match.end(1), images[src]["file"]))
        if not edits:
            return text
        parts = []
        start = 0
        for a, b, name in edits:
            parts.extend((text[start:a], name))
            start = b
        return "".join([*parts, text[start:]])

    def stage(file, root=False):
        if file in names:
            return names[file]
        index = len(names)
        name = "gold.sv" if not index else f"gold_{index}.{'sv' if root else 'svh'}"
        # Replaying against sources already kept inside the output directory
        # should never overwrite the input or turn a copy into a self-include.
        if (out / name).resolve() in files:
            name = "ref_" + name
        names[file] = name
        data = file.read_bytes()
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
        # Store exactly the bytes that fed the digest, before decoding BOMs
        # or renaming nested includes. Never rescan a source tree on export.
        entry = {
            "id": name,
            "name": file.name,
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
            "includes": [],
            "images": [],
        }
        entries.append(entry)
        target = archive / name
        if target.is_symlink() or target.resolve() in files:
            raise ValueError(f"unsafe RTL archive destination {name}")
        target.write_bytes(data)

        def include(m):
            inc = Path(m[2])
            for base in (file.parent, *dirs):
                p = base / inc
                if p.is_file():
                    child = stage(p.resolve())
                    entry["includes"].append(child)
                    return m[1] + '"' + child + '"'
            # An inactive preprocessor branch may reference an absent header.
            # Supply a private, missing name so it cannot bind stale files.
            entry["includes"].append(None)
            return (
                m[1]
                + '"gold_missing_'
                + hashlib.sha256(m[2].encode()).hexdigest()
                + '.svh"'
            )

        text = _INCLUDE.sub(
            include, stage_images(file, data.decode("utf-8-sig"), entry)
        )
        (out / name).write_text(text, encoding="utf8", newline="\n")
        return name

    sources = [stage(f, True) for f in files]
    (out / "gold.assets.json").write_text(
        json.dumps(list(images.values()), indent=2, ensure_ascii=False) + "\n",
        encoding="utf8",
    )
    manifest = {
        "format": "rededa/rtl-1",
        "roots": sources,
        "units": entries,
        "images": list(images.values()),
        "rtl_sha256": digest.hexdigest(),
    }
    if (archive / "manifest.json").is_symlink():
        raise ValueError("unsafe RTL manifest destination")
    (archive / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf8",
        newline="\n",
    )
    if isinstance(defines, str):
        defines = [defines]
    if isinstance(defines, dict):
        defines = [k if v is None else f"{k}={v}" for k, v in defines.items()]
    flags = []
    for raw in defines:
        if not _DEFINE.fullmatch(str(raw)):
            raise ValueError(f"unsupported Verilog define {raw!r}")
        flags.append(f"-D{raw}")
    return " ".join([*flags, *sources]), digest.hexdigest()


def _bit_names(name, record):
    bits = record["bits"]
    lo = int(record.get("offset", 0))
    up = record.get("upto", 0)
    for i, b in enumerate(bits):
        j = lo + (len(bits) - 1 - i if up else i)
        yield name if len(bits) == 1 else f"{name}[{j}]", b


def _only_bit(conn, k):
    if k not in conn or len(conn[k]) != 1:
        raise ValueError(f"reference cell has invalid pin width for {k}")
    b = conn[k][0]
    if not isinstance(b, int) and b not in ("0", "1", "x", "z"):
        raise ValueError(f"unsupported RTL bit {b!r}")
    return b


def decode(module, state_names, source_digest="", tool=""):
    """Cut the Yosys flop bank at output (Q) and next-state input (D)."""
    inputs, outputs = {}, {}
    for p, port in module["ports"].items():
        if port["direction"] not in ("input", "output"):
            raise ValueError(f"bidirectional RTL port {p!r}")
        target = inputs if port["direction"] == "input" else outputs
        for name, bit in _bit_names(p, port):
            if name in inputs or name in outputs:
                raise ValueError(f"ambiguous RTL port bit {name!r}")
            target[name] = bit
    if not outputs:
        raise ValueError("RTL has no observable output")
    if len(set(inputs.values())) != len(inputs) or not all(
        isinstance(i, int) for i in inputs.values()
    ):
        raise ValueError("aliased or constant primary inputs")
    q_to_d = {}
    clocks = set()
    by_bit = {}
    for cname, cell in module["cells"].items():
        kind, conn = cell["type"], cell["connections"]
        if kind == "$scopeinfo":
            continue
        if kind == "$_DFF_P_":
            clocks.add(_only_bit(conn, "C"))
            q = _only_bit(conn, "Q")
            if q in q_to_d or not isinstance(q, int):
                raise ValueError(f"multiple or invalid Q drivers on {q!r}")
            q_to_d[q] = _only_bit(conn, "D")
            continue
        op = kind[2:-1]
        if kind != f"$_{op}_" or op not in _PINS:
            raise ValueError(
                f"unsupported RTL cell {kind} ({cname}); only combinational logic and single-clock positive-edge DFFs"
            )
        y = _only_bit(conn, "Y")
        if not isinstance(y, int) or y in by_bit:
            raise ValueError(f"multiple or invalid RTL drivers on {y!r}")
        by_bit[y] = (op, tuple(_only_bit(conn, k) for k in _PINS[op]))

    clock = None
    if clocks:
        candidates = [key for key, v in inputs.items() if v in clocks]
        if len(clocks) != 1 or len(candidates) != 1:
            raise ValueError(
                "expected one primary clock, got derived or multiple clocks"
            )
        clock = candidates[0]
        del inputs[clock]

    aliases = {}
    init = set()
    for name, record in module["netnames"].items():
        if record.get("hide_name"):
            continue
        iv = record.get("attributes", {}).get("init", "")
        for i, (label, bit) in enumerate(_bit_names(name, record)):
            if bit in q_to_d:
                if label in aliases and aliases[label] != bit:
                    raise ValueError(f"ambiguous register alias {label}")
                aliases[label] = bit
                if i < len(iv) and iv[-1 - i] in "01":
                    init.add(label)
    if init:
        raise ValueError(
            f"explicit HDL register initialization is unsupported: {sorted(init)[:5]}"
        )

    # A conditional generate can leave an anonymous parent in Yosys'
    # flattened name where Slang retained only the inner, named branch.
    # Accept that spelling difference only for a unique DFF; never infer
    # correspondence from an arbitrary suffix or from register ordering.
    def logical_name(path):
        parts = path.split(".")
        return ".".join(
            [
                *(
                    item
                    for item in parts[:-1]
                    if not re.fullmatch(r"genblk[0-9]+", item)
                ),
                parts[-1],
            ]
        )

    short = {}
    for label, bit in aliases.items():
        short.setdefault(logical_name(label), {})[bit] = label
    state = {}
    alias_matches = {}
    for label in state_names:
        if label not in aliases:
            choices = short.get(logical_name(label), {})
            if len(choices) > 1:
                raise ValueError(
                    f"ambiguous anonymous generate path for {label!r}: {sorted(choices.values())[:5]}"
                )
            if not choices:
                raise ValueError(
                    f"no RTL DFF corresponding to physical state {label!r}; visible aliases {sorted(aliases)[:12]}"
                )
            bit, match = next(iter(choices.items()))
            alias_matches[label] = match
            state[label] = bit
        else:
            state[label] = aliases[label]
    if len(state) != len(q_to_d) or set(state.values()) != set(q_to_d):
        missing = set(q_to_d) - set(state.values())
        raise ValueError(
            f"non-bijective DFF correspondence; missing {sorted(k for k, v in aliases.items() if v in missing)[:12]}"
        )
    next_state = {k: q_to_d[v] for k, v in state.items()}
    primary = set(inputs.values()) | set(q_to_d)
    if primary.intersection(by_bit) or set(inputs.values()).intersection(q_to_d):
        raise ValueError("multiple drivers at the RTL state/input boundary")
    if clocks & set(by_bit):
        raise ValueError("clock has a logic driver")
    graph = TopologicalSorter()

    def validate(bit):
        if bit in clocks:
            raise ValueError(
                "RTL clock used as data; a clock must feed only the DFF clock pins"
            )
        if isinstance(bit, int) and bit not in by_bit and bit not in primary:
            raise ValueError(f"undriven RTL bit {bit!r}")

    for bit, (_, args) in by_bit.items():
        for dep in args:
            validate(dep)
        graph.add(bit, *(dep for dep in args if dep in by_bit))
    for bit in (*outputs.values(), *next_state.values()):
        validate(bit)
    gates = [(bit, *by_bit[bit]) for bit in graph.static_order()]
    return Reference(
        inputs,
        outputs,
        state,
        next_state,
        clock,
        gates,
        source_digest,
        tool,
        alias_matches,
    )


def elaborate(
    path,
    top: str,
    state_names,
    out: Path,
    *,
    parameters=None,
    include_dirs=(),
    defines=(),
    timeout_s=120,
):
    """Produce a replayable independent reference netlist in out."""
    if not _IDENT.fullmatch(top):
        raise ValueError("expected a simple top identifier")
    params = []
    items = parameters or {}
    if isinstance(items, str):
        items = [items]
    if not isinstance(items, dict):
        items = dict(item.split("=", 1) for item in items)
    for key, value in items.items():
        if not _IDENT.fullmatch(key) or not re.fullmatch(r"-?[0-9]+", str(value)):
            raise ValueError(f"only integer top parameters are accepted ({key})")
        params.append(f"-chparam {key} {value}")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    args, digest = _stage_sources(path, out, include_dirs, defines)
    script = f"""read_verilog -sv {args}
hierarchy -check -top {top} {" ".join(params)}
proc
flatten
check -assert
memory_map
setundef -undriven -undef w:*rdmux*
opt_clean
opt_expr -keepdc
techmap
dffunmap
simplemap
opt_clean
opt_expr -keepdc
opt_clean
check -assert
write_json gold.json
"""
    (out / "gold.ys").write_text(script, encoding="utf8", newline="\n")
    executable = shutil.which("yosys")
    if not executable:
        raise ValueError("Yosys unavailable, cannot construct an independent reference")
    (out / "gold.json").unlink(missing_ok=True)
    proc = subprocess.run(
        [executable, "-s", "gold.ys"],
        cwd=out,
        capture_output=True,
        timeout=timeout_s,
        check=False,
    )
    # A WSL shim can prefix stderr with UTF-16 diagnostics. Keep the Yosys
    # transcript readable and ensure a failed parse does not leave a stale gold.
    notes = proc.stderr.decode("utf8", "replace").replace("\x00", "")
    (out / "gold.log").write_text(
        proc.stdout.decode("utf8", "replace") + notes, encoding="utf8"
    )
    if proc.returncode:
        lines = (
            (proc.stdout + proc.stderr)
            .decode("utf8", "replace")
            .replace("\x00", "")
            .splitlines()
        )
        raise ValueError("Yosys failed (see gold.log): " + " ".join(lines[-3:])[-750:])
    gold = json.loads((out / "gold.json").read_text(encoding="utf8"))
    if top not in gold["modules"]:
        raise ValueError(f"missing reference module {top!r}")
    return decode(
        gold["modules"][top], state_names, digest, gold.get("creator", "Yosys")
    )
