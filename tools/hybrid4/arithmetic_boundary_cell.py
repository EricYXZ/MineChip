"""Re-extract an admitted M1 and expose both inputs of each B mask.

The signed M1 proof already covers every original probe, flag, lock and
lamp. Observing main and side contacts separately distinguishes a defect
on an inhibited input from the unchanged output of the real subtractor.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from rededa import logic, rtl
from tools.weave3_micro.meter import digest, require
from . import lab_io as io, proof, proof_strobe
from .extract import Extracted

ARMS = ("raw", "complement")


def name(digit, arm, pin, bit):
    return f"mask{digit}_{arm}_{pin}{bit}"


def contacts(e):
    points = {}
    sub = e.inputs[-3]
    for j in range(e.width // 4):
        for arm in ARMS:
            p = e.probes[j, arm]
            kind, drivers, arg, _ = e.eq[p]
            require(kind == "subtract" and len(drivers) == 2 and arg < 0 and p not in points,
                    "not a real independent single-side mask")
            main, side = drivers
            require(e.support[side] == {sub}
                    and e.support[main] == set(e.inputs[e.width+4*j:e.width+4*j+4]),
                    "mixed mask control or unbound operand lane")
            points[p] = (j, arm)
    return points


def reference(e):
    original = proof.reference(e.width, precombined="a_xor_b" in e.probes)
    outputs, gates = original.outputs.copy(), list(original.gates)
    inverse = {}

    def flip(n):
        if n not in inverse:
            fresh = 1 + max(gates[-1][0], *original.inputs.values(), *original.state.values())
            gates.append((fresh, "NOT", (n,)))
            inverse[n] = fresh
        return inverse[n]

    sub = original.inputs["sub"]
    for j in range(e.width // 4):
        for arm in ARMS:
            for bit in range(4):
                operand = original.inputs[f"b{4*j+bit}"]
                outputs[name(j, arm, "main", bit)] = operand if arm == "raw" else flip(operand)
                outputs[name(j, arm, "side", bit)] = flip(sub) if arm == "raw" else sub
    return replace(original, gates=gates, outputs=outputs)


def physical(e, fault=None):
    """Inject at one incidence before saturation, not at a detached observer."""
    require(fault is None or fault in ARMS, "unknown mask defect")
    points = contacts(e)
    g = rtl.Graph()
    arithmetic = logic.Logic(g, "ripple")
    inputs = proof._entry(g, "IN", proof._pins(e.width))
    saved = proof._entry(g, "STATE", proof._state(e.width))
    old = dict(zip(e.locks, saved.values(), strict=True))
    values = {p: (bit,) * 4 for p, bit in zip(e.inputs, inputs.values(), strict=True)}
    extra = {}
    for p in e.order:
        if p in values:
            continue
        op, sources, arg, _ = e.eq[p]
        words = [values[t] for t in sources]
        if p in points:
            digit, arm = points[p]
            a, control = words
            require(len(set(control)) == 1, "mask control is not a restored binary value")
            if digit == 0 and fault == arm:
                # Saturating subtraction by 15 hides this error for every
                # possible operand. The changed value still drives the cell.
                words[0] = (g.make("XOR", a[0], control[0]), *a[1:])
            for pin, word in zip(("main", "side"), words, strict=True):
                extra.update({name(digit, arm, pin, i): v for i, v in enumerate(word)})
        values[p] = proof._blast(g, arithmetic, op, words, arg, old.get(p))
    raw = [arithmetic.fold("OR", values[eq[1][0]]) for eq in e.locks.values()]
    holds = [arithmetic.fold("OR", values[eq[1][1]]) for eq in e.locks.values()]
    lamps = [values[p][0] for p in e.outputs]
    taps = {key: values[p] for key, p in e.probes.items()}
    mapped = dict(inputs=inputs, outputs=proof._ports(taps, raw, holds, lamps), nodes=g.nodes,
                  clock=proof._CLOCK, state=saved,
                  next=dict(zip(saved, (values[p][0] for p in e.locks), strict=True)),
                  initial_state=dict.fromkeys(saved, 0))
    if fault is None:
        require(mapped == proof.bitblast(e), "instrumentation changed the certified M1 graph")
    require(len(extra) == 4 * e.width and extra.keys().isdisjoint(mapped["outputs"]),
            "incomplete input-side mask endpoints")
    mapped["outputs"].update(extra)
    return mapped


def pins(e, cut):
    """Serialize the actual limb, aperture and pre-latch insertion contacts."""
    require(e.width == cut.width and len(e.locks) == e.width + 4, "incompatible arithmetic width")
    arms = []
    for point, (j, arm) in contacts(e).items():
        main, side = e.eq[point][1]
        arms.append(dict(digit=j, arm=arm, subtractor=point, main=main, side=side))
    outputs = []
    for i, ((lock, (_, (data, enable), _, _)), lamp) in enumerate(
            zip(e.locks.items(), e.outputs, strict=True)):
        require(e.eq[lamp][1] == (lock,) and e.inputs[-1] not in e.support[data]
                and e.support[enable] == {e.inputs[-1]}, "unverified pre-capture data source")
        outputs.append(dict(endpoint=f"data{i}", contact=data, lock=lock, enable=enable, lamp=lamp,
                            root=cut.roots[i] if i < e.width else None))
    return dict(inputs=[dict(port=k, contact=p, literal=v) for k, p, v in zip(
        proof._pins(e.width), e.inputs, (*cut.a, *cut.b, cut.select, -1, None), strict=True)],
        outputs=outputs, masks=arms, contacts_sha256=e.digest,
        carry=[dict(digit=j, incoming=e.probes[j, "cin"], outgoing=e.probes[j, "cout"],
                    local=e.probes[j, "local_carry"], value=e.probes[j, "sum"])
               for j in range(e.width // 4)])


def load(folder):
    """Bind the old admission, its exact geometry and all free-input proof artifacts."""
    folder = Path(folder)
    cell, spine = folder / "proofs/B", folder / "proofs/strobe"
    selection, result = (io.read(folder / n) for n in ("selection.json", "result.json"))
    record = selection["boards"]["B"]
    details = record["details"]
    board = proof.load_board(cell)
    require(selection["base"] == result["base"] == io.BASE
            and selection["width"] == board.width == result["width"] == details["width"]
            and result["selection"] == digest(folder / "selection.json")
            and result["classification"] == "PASS" and result["gates"] and all(result["gates"].values())
            and result["releases"]["B"]["result"]["status"] == "CLOSED"
            and result["releases"]["B"]["result"]["loads"] == 3
            and record["pins_sha256"] == io.sha([board.inputs, board.outputs])
            and record["voxels_sha256"] == io.sha([[*p, s] for p, s in sorted(board.blocks.items())])
            and details["certificate_sha256"] == digest(cell / "summary.json")
            and result["spine_proof"] == digest(spine / "summary.json"),
            "unbound or unqualified M1 physical admission")
    cert = proof.certify(board, cell, replay=True)
    control = proof_strobe.certify(board, spine, replay=True)
    e = Extracted(board)
    require(cert["status"] == control["status"] == "PROVED" and cert["lvs"] == "PASS"
            and cert["contacts_sha256"] == e.digest
            and control["graph_sha256"] == result["strobe"]["graph_sha256"]
            and all(cert[k] == details[k] for k in (
                "status", "lvs", "delay_rt", "capture_rt", "checked_bits", "physical_graph_sha256")),
            "different mixed endpoints or capture phase evidence")
    return e, dict(width=e.width, blocks=len(board.blocks), contacts=e.digest,
                   result=digest(folder / "result.json"), selection=result["selection"],
                   certificate=details["certificate_sha256"], geometry=record["voxels_sha256"],
                   pins=record["pins_sha256"], strobe=result["spine_proof"],
                   physical=cert["physical_graph_sha256"], checked=cert["checked_bits"],
                   original_miter=cert["miter_sha256"], inputs=cert["hashes"])
