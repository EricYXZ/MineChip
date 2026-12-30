"""Re-extract and certify a stand-alone or installed near-core storage tile.

The archive stores local voxels, the port and Q correspondence and a compact
behavioral specification. Replaying an installed instance also rediscovers its
translation and every electrical boundary crossing in the complete board.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from .. import formal, lvs, macrocheck
from ..lvs import expect, shift
from . import near_bank_lvs

_TOP = "memory_boundary"


def _model(desc):
    if desc == {"kind": "toggle"}:
        return """module memory_boundary(input wire clk, toggle, output wire dout);
    reg q;
    always @(posedge clk) if (toggle) q <= !q;
    assign dout = q;
endmodule
"""
    rows, width, groups = desc["rows"], desc["width"], desc["groups"]
    if (
        desc["kind"] != "array"
        or type(width) is not int
        or type(groups) is not int
        or not 2 <= width <= 32
        or not 1 <= groups <= width
        or width % groups
        or not 2 <= len(rows) <= 32
        or len(rows) != len(set(rows))
        or any(type(r) is not int or not 0 <= r < 32 for r in rows)
    ):
        raise ValueError("invalid memory boundary specification")
    aw = max(rows).bit_length()
    we = "we" if groups == 1 else f"[{groups - 1}:0] we"
    address = "" if aw == 1 else f"[{aw - 1}:0] "
    lines = [
        f"module {_TOP}(",
        f"    input wire clk, input wire {we},",
        f"    input wire {address}waddr, raddr,",
        f"    input wire [{width - 1}:0] din,",
        f"    output reg [{width - 1}:0] dout",
        ");",
        f"    reg [{width - 1}:0] mem [0:{max(rows)}];",
    ]
    if groups > 1:
        masks = (
            "{" + str(width // groups) + "{we[" + str(g) + "]}}" for g in reversed(range(groups))
        )
        lines.append(f"    wire [{width - 1}:0] mask = {{" + ", ".join(masks) + "};")
    lines.append("    always @(posedge clk) begin")
    for r in rows:
        cond = f"waddr == {aw}'d{r}"
        if groups == 1:
            lines.append(f"        if (we && {cond}) mem[{r}] <= din;")
        else:
            lines.append(f"        if ({cond}) mem[{r}] <= (mask & din) | (~mask & mem[{r}]);")
    lines.extend(("    end", "    always @* begin", "        case (raddr)"))
    lines.extend(f"            {aw}'d{r}: dout = mem[{r}];" for r in rows)
    lines.extend(("            default: dout = 0;", "        endcase", "    end", "endmodule", ""))
    return "\n".join(lines)


def _translation(m, e, names):
    """Find an instance via its real Q cells, then check every installed block."""
    q = [r["q"] for r in m.registers.values()]
    anchors = tuple(dict.fromkeys((q[0], q[-1], q[len(q) // 2])))
    matches = []
    for candidate in e.qpins:
        delta = tuple(x - y for x, y in zip(candidate, q[0], strict=True))
        if not all(shift(v, delta) in e.qpins for v in anchors):
            continue
        if not all(shift(v, delta) in e.qpins for v in q):
            continue
        if names is not None and not all(
            e.qpins[shift(r["q"], delta)] == names[n] for n, r in m.registers.items()
        ):
            continue
        if all(
            macrocheck._static(e.b.get(shift(p, delta), "air")) == macrocheck._static(b)
            for p, b in m.blocks.items()
        ):
            matches.append(delta)
    expect(
        len(matches) == 1,
        "BANK.REGION",
        None,
        f"expected a unique installed footprint, found {len(matches)}",
    )
    return matches[0]


def _binding(m, bare, e, delta):
    """Validate electrical isolation, including loads added inside unused air."""
    body = {shift(p, delta) for p in m.blocks}
    drivers = {}
    for name, socket in m.inputs.items():
        loc = shift(socket, delta)
        sources = e.driven[loc]
        expect(
            len(sources) == 1 and sources[0] not in body,
            "BANK.INLET",
            loc,
            "one external strong driver required",
        )
        drivers[name] = sources[0]
    outputs = {shift(p, delta): name for name, p in bare.outputs.items()}
    expect(len(outputs) == len(m.outputs), "BANK.ALIAS", None, "shared output contact")
    for p, name in outputs.items():
        site = shift(m.outputs[name], delta)
        expect(e.driven[site] == [p], "BANK.OUTLET", site, "output was shorted")
    state = {}
    for name, word in bare.reg.items():
        net = e.qpins[shift(word["q"], delta)]
        placed = e.reg[net]
        state[name] = net
        for k in ("q", "slave", "d", "lock", "gate", "mask", "read", "source"):
            if k in word:
                expect(
                    placed.get(k) == shift(word[k], delta),
                    "BANK.STORAGE",
                    placed["q"],
                    f"changed {k} path at {net}",
                )
        expect(
            word["storage"] == placed.get("storage"),
            "BANK.STORAGE",
            placed["q"],
            "changed storage primitive",
        )
    for v, deps in bare.inputs_by_device.items():
        if v in bare.inputs:
            continue
        p = shift(v, delta)
        expected = {drivers[bare.inputs[q]] if q in bare.inputs else shift(q, delta) for q in deps}
        expect(
            p in e.inputs_by_device and set(e.inputs_by_device[p]) == expected,
            "BANK.CROSSING",
            p,
            "unexpected source inside array",
        )
    loads = {name: [] for name in m.outputs}
    for p, deps in e.inputs_by_device.items():
        if p in body:
            continue
        for v in deps:
            if v not in body:
                continue
            expect(v in outputs, "BANK.TAP", p, "external load on internal storage path")
            name = outputs[v]
            socket = shift(m.outputs[name], delta)
            expect(
                p in e.dirs and shift(p, e.dirs[p]) == socket,
                "BANK.TAP",
                p,
                "load bypasses output conductor",
            )
            loads[name].append(p)
    for target, control in e.locks.items():
        expect(
            (target in body) == (control in body),
            "BANK.LOCK_CROSSING",
            target,
            "side-lock driver crosses the array boundary",
        )
    for name in loads:
        expect(
            loads[name], "BANK.OPEN", shift(m.outputs[name], delta), f"{name} has no external load"
        )
        loads[name].sort()
    return dict(offset=delta, names=state, drivers=drivers, loads=loads)


def _installed(m, e, offset, names):
    if e is None:
        if offset is not None or names is not None:
            raise ValueError("an installed bank needs a fully extracted board")
        return m, None
    if names is not None:
        expect(
            names.keys() == m.registers.keys() and len(set(names.values())) == len(names),
            "BANK.NAMES",
            None,
            "non-bijective state correspondence",
        )
    delta = _translation(m, e, names)
    expect(
        offset is None or tuple(offset) == delta,
        "BANK.OFFSET",
        delta,
        "declared placement differs from installed one",
    )
    # Use the installed voxels for the proof, including their actual initial
    # states. The footprint is a selector, never a replacement for readback.
    body = {p: e.b[shift(p, delta)] for p in m.blocks}
    return SimpleNamespace(**{**vars(m), "blocks": body}), delta


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _read(path):
    def unique(pairs):
        d = dict(pairs)
        if len(d) != len(pairs):
            raise ValueError("duplicate key in boundary archive")
        return d

    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def _check(m, extractor, offset, names):
    m, delta = _installed(m, extractor, offset, names)
    e, result = near_bank_lvs._probe(m)
    contacts = near_bank_lvs._measure(m, e, result)
    binding = None if extractor is None else _binding(m, e, extractor, delta)
    body = dict(
        clock=m.clock,
        inputs=m.inputs,
        outputs=m.outputs,
        registers={name: dict(q=r["q"]) for name, r in m.registers.items()},
        blocks=[[*pos, block] for pos, block in sorted(m.blocks.items())],
    )
    summary = dict(
        format="minechip/near-bank-1",
        blocks=len(m.blocks),
        state_bits=len(m.registers),
        output_bits=len(m.outputs),
        contacts=contacts,
        binding=binding,
        footprint_sha256=hashlib.sha256(_json(body)).hexdigest(),
        graph_sha256=hashlib.sha256(_json(result.graph)).hexdigest(),
    )
    return body, result, summary


def prove(master, out, *, extractor=None, offset=None, names=None, timeout_ms=60000):
    """Publish native RedProof evidence over arbitrary prior Q and input values."""
    if hasattr(master, "spec"):
        a = master.spec
        spec = dict(kind="array", rows=list(a.rows), width=a.width, groups=a.groups)
    else:
        spec = dict(kind="toggle")
    body, result, manifest = _check(master, extractor, offset, names)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    source = out / "boundary.sv"
    source.write_bytes(_model(spec).encode("ascii"))
    (out / "bare.json").write_bytes(_json(body))
    (out / "physical.json").write_bytes(_json(result.graph))
    proof = formal.prove(
        source,
        _TOP,
        result.graph,
        out / "formal",
        proof_engine="redproof-native",
        timeout_ms=timeout_ms,
    )
    if proof["status"] != "PROVED":
        raise ValueError(f"boundary {proof['status']}: {proof.get('reason', out)}")
    manifest.update(
        spec=spec,
        status=proof["status"],
        checked_bits=proof["checked_bits"],
        evidence_sha256=proof["evidence_sha256"],
    )
    (out / "boundary.json").write_bytes(_json(manifest))
    return manifest


def replay(out, *, extractor=None, timeout_ms=60000):
    """Recheck body, electrical bindings, physical graph, RTL and proof certificate."""
    out = Path(out)
    manifest = _read(out / "boundary.json")
    data = _read(out / "bare.json")
    m = SimpleNamespace(
        clock=data["clock"],
        blocks=lvs.layout_blocks(data),
        registers={name: dict(q=tuple(r["q"])) for name, r in data["registers"].items()},
        inputs={name: tuple(p) for name, p in data["inputs"].items()},
        outputs={name: tuple(p) for name, p in data["outputs"].items()},
    )
    binding = manifest["binding"] or {}
    body, result, current = _check(m, extractor, binding.get("offset"), binding.get("names"))
    if _json(body) != _json(data) or _json(result.graph) != (out / "physical.json").read_bytes():
        raise ValueError("memory boundary extraction differs from archive")
    source = out / "boundary.sv"
    text = _model(manifest["spec"]).encode("ascii")
    if any(
        f.read_bytes() != text
        for f in (source, out / "formal" / "gold.sv", out / "formal" / "rtl" / "gold.sv")
    ):
        raise ValueError("memory boundary model differs from specification")
    proof = _read(out / "formal" / "equivalence.json")
    from ..frontend.reference_rtl_parse import parse_modules
    if (
        set(parse_modules([source])) != {proof["top"]}
        or proof["proof_engine"] != "redproof-native"
        or proof["status"] != "PROVED"
    ):
        raise ValueError("expected a complete native memory proof")
    formal.replay_redproof(out / "formal", result.graph, proof, [source], timeout_ms=timeout_ms)
    current.update(
        spec=manifest["spec"],
        status="PROVED",
        checked_bits=proof["checked_bits"],
        evidence_sha256=proof["evidence_sha256"],
    )
    if _json(current) != _json(manifest):
        raise ValueError("memory boundary manifest differs")
    return current
