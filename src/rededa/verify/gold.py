"""Independent RTL front-end for equivalence checking.

There is deliberately no import of the native mapper, RTL lowering or placement.
The selected engine elaborates fresh source into simple gates and DFFs.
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
from dataclasses import dataclass, field
from graphlib import TopologicalSorter
from pathlib import Path

Bit = int | str
_IDENT = re.compile(r"[a-zA-Z_][a-zA-Z0-9_$]*")
_INCLUDE = re.compile(r'(?m)^([ \t]*\x60include[ \t]+)"([^"\r\n]+)"')
_DEFINE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:=[A-Za-z0-9_'.+-]+)?")
_MEM_ATOM = re.compile(r'//[^\r\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\$readmem[hb]\b', re.DOTALL)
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

NATIVE_REFERENCE = "MineChip ReferenceRTL 1 (Slang elaboration)"
SELF_REFERENCE = "MineChip ReferenceRTL Native 1"
SELF_ENGINE = "minechip-native"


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
    initial_state: dict[str, int] = field(default_factory=dict)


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
            return m[1] + '"gold_missing_' + hashlib.sha256(m[2].encode()).hexdigest() + '.svh"'

        text = _INCLUDE.sub(include, stage_images(file, data.decode("utf-8-sig"), entry))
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


def _valid_bit(bit):
    # JSON booleans, floats and integer zero compare equal to ordinary wire
    # IDs in Python. They are never legal nets in the bit-equation format.
    return (type(bit) is int and bit > 0) or (type(bit) is str and bit in ("0", "1", "x", "z"))


def _bit_names(name, record):
    bits = record["bits"]
    lo = record.get("offset", 0)
    up = record.get("upto", 0)
    if (
        not isinstance(name, str)
        or not name
        or not isinstance(bits, (tuple, list))
        or not bits
        or type(lo) is not int
        or type(up) not in (bool, int)
        or up not in (0, 1)
    ):
        raise ValueError(f"invalid or empty RTL bit vector {name!r}")
    for i, b in enumerate(bits):
        if not _valid_bit(b):
            raise ValueError(f"invalid RTL bit {b!r} on {name!r}")
        j = lo + (len(bits) - 1 - i if up else i)
        yield name if len(bits) == 1 else f"{name}[{j}]", b


def _only_bit(conn, k):
    if k not in conn or not isinstance(conn[k], (tuple, list)) or len(conn[k]) != 1:
        raise ValueError(f"reference cell has invalid pin width for {k}")
    b = conn[k][0]
    if not _valid_bit(b):
        raise ValueError(f"unsupported RTL bit {b!r}")
    return b


def _check_primitive(cell, name, pins, output):
    if cell["connections"].keys() != {*pins, output}:
        raise ValueError(f"unexpected reference pins at {name}")
    if cell.get("parameters"):
        raise ValueError(f"unsupported parameters on reference primitive {name}")
    if "port_directions" in cell:
        directions = dict.fromkeys(pins, "input")
        directions[output] = "output"
        if cell["port_directions"] != directions:
            raise ValueError(f"incorrect reference port directions at {name}")


def decode(module, state_names, source_digest="", tool=""):
    """Cut the Yosys flop bank at output (Q) and next-state input (D)."""
    blackbox = module.get("attributes", {}).get("blackbox", 0)
    if blackbox and not re.fullmatch("0+", str(blackbox)):
        raise ValueError("black-box declarations cannot serve as the RTL reference")
    if module.get("memories") or module.get("processes"):
        raise ValueError("unlowered memory or process in the reference graph")
    inputs, outputs = {}, {}
    for p, port in module["ports"].items():
        if port["direction"] not in ("input", "output"):
            raise ValueError(f"bidirectional RTL port {p!r}")
        if "init" in port.get("attributes", {}):
            raise ValueError(f"unsupported RTL port initialization on {p!r}")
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
        if not isinstance(conn, dict):
            raise ValueError(f"invalid reference connections at {cname}")
        if kind == "$scopeinfo":
            if conn:
                raise ValueError(f"connected metadata cell in reference: {cname}")
            continue
        if kind == "$_DFF_P_":
            _check_primitive(cell, cname, "CD", "Q")
            if "init" in cell.get("attributes", {}):
                raise ValueError(f"explicit reference register initialization at {cname}")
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
        _check_primitive(cell, cname, _PINS[op], "Y")
        y = _only_bit(conn, "Y")
        if not isinstance(y, int) or y in by_bit:
            raise ValueError(f"multiple or invalid RTL drivers on {y!r}")
        by_bit[y] = (op, tuple(_only_bit(conn, k) for k in _PINS[op]))

    clock = None
    if clocks:
        candidates = [key for key, v in inputs.items() if v in clocks]
        if len(clocks) != 1 or len(candidates) != 1:
            raise ValueError("expected one primary clock, got derived or multiple clocks")
        clock = candidates[0]
        del inputs[clock]

    aliases = {}
    init = set()
    for name, record in module["netnames"].items():
        attributes = record.get("attributes", {})
        iv = attributes.get("init", "")
        hidden = record.get("hide_name", 0)
        valid_init = "init" not in attributes or (
            isinstance(iv, str)
            and len(iv) == len(record["bits"])
            and not re.search("[^01xXzZ]", iv)
        )
        for i, (label, bit) in enumerate(_bit_names(name, record)):
            if bit in q_to_d:
                # An internal alias may carry a real power-up state even
                # if its synthetic name cannot be used for Q matching.
                if not valid_init:
                    raise ValueError(f"invalid register initialization on {name}")
                if i < len(iv) and iv[-1 - i] in "01":
                    init.add(label)
                if hidden:
                    continue
                if label in aliases and aliases[label] != bit:
                    raise ValueError(f"ambiguous register alias {label}")
                aliases[label] = bit
    if init:
        raise ValueError(f"explicit HDL register initialization is unsupported: {sorted(init)[:5]}")

    # A conditional generate can leave an anonymous parent in Yosys'
    # flattened name where Slang retained only the inner, named branch.
    # Accept that spelling difference only for a unique DFF; never infer
    # correspondence from an arbitrary suffix or from register ordering.
    def logical_name(path):
        parts = path.split(".")
        return ".".join(
            [
                *(item for item in parts[:-1] if not re.fullmatch(r"genblk[0-9]+", item)),
                parts[-1],
            ]
        )

    short = {}
    for label, bit in aliases.items():
        short.setdefault(logical_name(label), {})[bit] = label
    state = {}
    alias_matches = {}
    for label in state_names:
        if not isinstance(label, str) or not label or label in state:
            raise ValueError("invalid or duplicate reference state endpoint")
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
    presets = module.get("minechip_initial", {})
    if not isinstance(presets, dict):
        raise ValueError("invalid reference initialization")
    by_wire = {wire: label for label, wire in state.items()}
    initial_state = {}
    for alias, bit in presets.items():
        label = by_wire.get(aliases.get(alias))
        if label is None or label in initial_state or type(bit) is not int or bit not in (0, 1):
            raise ValueError(f"invalid reference initialization for {alias}")
        initial_state[label] = bit
    next_state = {k: q_to_d[v] for k, v in state.items()}
    primary = set(inputs.values()) | set(q_to_d)
    if primary.intersection(by_bit) or set(inputs.values()).intersection(q_to_d):
        raise ValueError("multiple drivers at the RTL state/input boundary")
    if clocks & (set(by_bit) | set(q_to_d)):
        raise ValueError("clock has an internal logic or register driver")
    graph = TopologicalSorter()

    def validate(bit):
        if bit in clocks:
            raise ValueError("RTL clock used as data; a clock must feed only the DFF clock pins")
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
        initial_state,
    )


def _parameters(top, parameters):
    if not _IDENT.fullmatch(top):
        raise ValueError("expected a simple top identifier")
    items = parameters or {}
    if isinstance(items, str):
        items = [items]
    if not isinstance(items, dict):
        items = dict(item.split("=", 1) for item in items)
    for key, value in items.items():
        if not _IDENT.fullmatch(key) or not re.fullmatch(r"-?[0-9]+", str(value)):
            raise ValueError(f"only integer top parameters are accepted ({key})")
    return {k: str(v) for k, v in items.items()}


def native_recipe(top, parameters, defines, roots, *, proof_engine="redproof"):
    """Bind the reference compiler's exact flags and ordered staged sources."""
    if isinstance(defines, str):
        defines = [defines]
    if isinstance(defines, dict):
        defines = [k if v is None else f"{k}={v}" for k, v in defines.items()]
    flags = list(defines)
    if not all(isinstance(v, str) and _DEFINE.fullmatch(v) for v in flags):
        raise ValueError("unsupported RedProof preprocessor definition")
    config = dict(
        format="minechip/reference-rtl-1",
        top=top,
        parameters=_parameters(top, parameters),
        defines=flags,
        roots=list(roots),
    )
    if proof_engine == "redproof-native":
        config.update(format="minechip/reference-rtl-native-1", reference_engine=SELF_ENGINE)
    elif proof_engine != "redproof":
        raise ValueError(f"unknown native reference engine {proof_engine!r}")
    return config


def native_payload(paths, recipe):
    """Compile only caller-verified local files. Never open a path from the recipe."""
    if (
        recipe["format"] == "minechip/reference-rtl-native-1"
        and recipe.get("reference_engine") == SELF_ENGINE
    ):
        from ..frontend.reference_rtl_native import compile_module

        creator = SELF_REFERENCE
    elif recipe["format"] == "minechip/reference-rtl-1" and "reference_engine" not in recipe:
        from ..frontend.reference_rtl import compile_module

        creator = NATIVE_REFERENCE
    else:
        raise ValueError("unsupported reference recipe or parser")

    top = recipe["top"]
    source = [Path(f) for f in paths]
    if not source or len(source) != len(recipe["roots"]):
        raise ValueError("missing reference compilation units")
    module = compile_module(
        source,
        top,
        parameters=recipe["parameters"],
        defines=recipe["defines"],
        include_dirs=[source[0].parent],
    )
    return {"creator": creator, "modules": {top: module}}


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
    proof_engine="yosys-z3",
):
    """Produce a replayable independent reference netlist in out."""
    if proof_engine not in ("yosys-z3", "redproof", "redproof-native"):
        raise ValueError(f"unknown proof engine {proof_engine!r}")
    items = _parameters(top, parameters)
    params = [f"-chparam {key} {value}" for key, value in items.items()]
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    if proof_engine in ("redproof", "redproof-native"):
        config = native_recipe(top, items, defines, (), proof_engine=proof_engine)
        _, digest = _stage_sources(path, out, include_dirs, config["defines"])
        roots = json.loads((out / "rtl" / "manifest.json").read_bytes())["roots"]
        config["roots"] = roots
        (out / "gold.recipe.json").write_text(
            json.dumps(config, indent=2) + "\n", encoding="utf8", newline="\n"
        )
        (out / "gold.json").unlink(missing_ok=True)
        result = native_payload([out / n for n in roots], config)
        (out / "gold.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8", newline="\n"
        )
        return decode(result["modules"][top], state_names, digest, result["creator"])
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
    (out / "gold.log").write_text(proc.stdout.decode("utf8", "replace") + notes, encoding="utf8")
    if proc.returncode:
        lines = (
            (proc.stdout + proc.stderr).decode("utf8", "replace").replace("\x00", "").splitlines()
        )
        raise ValueError("Yosys failed (see gold.log): " + " ".join(lines[-3:])[-750:])
    gold = json.loads((out / "gold.json").read_text(encoding="utf8"))
    if top not in gold["modules"]:
        raise ValueError(f"missing reference module {top!r}")
    return decode(gold["modules"][top], state_names, digest, gold.get("creator", "Yosys"))
