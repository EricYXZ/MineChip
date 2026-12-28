"""Independent transition, primitive and evidence checks for the optional ABC path."""

from __future__ import annotations

import copy
import hashlib
import itertools
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from rededa import abcmap as abc
from rededa import fabric, formal, rtl

ROOT = Path(__file__).resolve().parents[1]
YOSYS = pytest.mark.skipif(
    not shutil.which("yosys"), reason="local Yosys with ABC is required"
)


def _document(op):
    labels = abc._PINS[op]
    ports = {
        f"i{i}": {"direction": "input", "bits": [i + 2]} for i in range(len(labels))
    }
    ports["z0"] = {"direction": "output", "bits": [99]}
    conn = {k: [2 + i] for i, k in enumerate(labels)}
    cell = {"type": f"$_{op}_", "connections": {**conn, "Y": [99]}}
    return {"modules": {abc._TOP: {"ports": ports, "cells": {"dut": cell}}}}


def _lit(values, pin):
    return values[pin] if pin > 0 else not values[-pin]


def _simulate(g, inputs):
    values = {1: True}
    for i, (op, pins) in g.nodes.items():
        if op == "IN":
            values[i] = inputs[pins[0]]
        elif op == "OR":
            values[i] = any(_lit(values, p) for p in pins)
        elif op == "XOR":
            values[i] = _lit(values, pins[0]) != _lit(values, pins[1])
        else:
            assert op == "TRUE"
    return tuple(_lit(values, p) for p in [*g.outputs.values(), *g.next_bits.values()])


def _circuit(c, values, fanin):
    data = {v: values[k] for sec in (c.inputs, c.state) for k, v in sec.items()}
    data.update(c.ties)
    for n, gate in c.gates.items():
        assert 1 <= len(gate.args) <= fanin and all(v in data for v in gate.args)
        assert n not in data
        data[n] = all(data[v] for v in gate.args) != gate.inv
    return tuple(data[v] for v in [*c.outputs.values(), *c.next.values()])


def _identity(g, c):
    assert c.inputs == g.inputs and c.state == g.state_bits and c.clock == g.clock
    assert list(c.next) == list(g.next_bits) and list(c.outputs) == list(g.outputs)
    assert len(set(c.next.values())) == len(c.next)
    assert set(c.next.values()).isdisjoint(c.outputs.values())
    assert fabric.plan(c, late=True).depth >= 0


def _exhaustive(g, batch, fanin=6):
    for c in batch.values():
        _identity(g, c)
    names = [*g.inputs, *g.state_bits]
    for seq in itertools.product((False, True), repeat=len(names)):
        values = dict(zip(names, seq, strict=True))
        expected = _simulate(g, values)
        for mode, c in batch.items():
            assert _circuit(c, values, fanin) == expected, (mode, seq)


@pytest.mark.parametrize("op", abc._PINS)
def test_abc_primitive_polarities_and_mux_selector(op):
    n = len(abc._PINS[op])
    net = abc._decode(_document(op), n, 1)
    g = abc._graph(net)
    for seq in itertools.product((False, True), repeat=n):
        a, b, c, d = (*seq, False, False, False)[:4]
        expected = {
            "NOT": not a,
            "BUF": a,
            "AND": a and b,
            "OR": a or b,
            "NAND": not (a and b),
            "NOR": not (a or b),
            "XOR": a != b,
            "XNOR": a == b,
            "ANDNOT": a and not b,
            "ORNOT": a or not b,
            "MUX": b if c else a,
            "NMUX": not (b if c else a),
            "AOI3": not ((a and b) or c),
            "OAI3": not ((a or b) and c),
            "AOI4": not ((a and b) or (c and d)),
            "OAI4": not ((a or b) and (c or d)),
        }[op]
        inputs = dict(zip(net.inputs, seq, strict=True))
        assert _simulate(g, inputs) == (expected,)
        if op in {"AND", "NAND", "BUF", "NOT"}:
            assert _circuit(abc._direct(net), inputs, 2) == (expected,)
        else:
            with pytest.raises(ValueError, match="binary ABC"):
                abc._direct(net)


@pytest.mark.parametrize(
    "invalid",
    ("x", "z", "dangling", "feedback", "dff", "alias", "pin", "direction", "duplicate"),
)
def test_decoder_does_not_coerce_unrepresentable_nets(invalid):
    doc = _document("AND")
    mod = doc["modules"][abc._TOP]
    cell = mod["cells"]["dut"]
    if invalid in ("x", "z"):
        mod["ports"]["z0"]["bits"] = [invalid]
    elif invalid == "dangling":
        cell["connections"]["A"] = [777]
    elif invalid == "feedback":
        cell["connections"]["A"] = [99]
    elif invalid == "dff":
        cell["type"] = "$_DFF_P_"
    elif invalid == "alias":
        mod["ports"]["i1"]["bits"] = [2]
    elif invalid == "pin":
        del cell["connections"]["B"]
    elif invalid == "direction":
        mod["ports"]["i0"]["direction"] = "output"
    else:
        mod["cells"]["extra"] = copy.deepcopy(cell)
    with pytest.raises(ValueError):
        abc._decode(doc, 2, 1)


def _boundary():
    g = rtl.Graph()
    g.clock = "strange.clock"
    a = g.make("IN", "a")
    q = g.make("IN", "bank[7].q")
    term = g.make("XOR", a, -q)
    b = g.make("IN", "additional")
    foo = g.make("IN", "$D.q")
    idle = g.make("IN", "unused")
    g.inputs = {"a": a, "additional": b, "unused": idle}
    # Real frontend names can contain hierarchical punctuation. Test an
    # independently interleaved source ID order and reversed D port order.
    g.state_bits = {"bank[7].q": q, "$D.q": foo}
    g.outputs = {
        "$D.bank[7].q": q,
        "z": term,
        "one": 1,
        "copy": term,
        "zero": -1,
        "f": g.make("OR", -a, b, foo),
    }
    g.next_bits = {"$D.q": term, "bank[7].q": term}
    return g


def test_only_generated_symbols_reach_the_script():
    g = _boundary()
    old = g.inputs.pop("a")
    token = 'odd name\n endmodule `include "body.sv"'
    g.inputs[token] = old
    g.nodes[old] = ("IN", (token,))
    source = abc._cut(g)
    assert "include" not in source and "bank" not in source and "clock" not in source
    assert source.count("endmodule") == 1 and source.count("input ") == 5
    assert source.count("output ") == 8 and "always" not in source
    assert "include" not in abc._script() and "cut.v" in abc._script()


def test_invalid_input_and_missing_tool_do_not_fall_back(monkeypatch):
    g = _boundary()
    monkeypatch.setattr(abc.shutil, "which", lambda _: None)
    with pytest.raises(ValueError, match="local Yosys"):
        abc.candidates(g)
    with pytest.raises(ValueError, match="unknown ABC recipe"):
        abc.cover(g, "abc-simple;exec")
    for k in (1, 9, True):
        with pytest.raises(ValueError, match="fanin"):
            abc.candidates(g, k)
    bad = copy.deepcopy(g)
    bad.next_bits.clear()
    with pytest.raises(ValueError, match="Q/D"):
        abc.candidates(bad)
    g.outputs["bad"] = 0
    with pytest.raises(ValueError, match="invalid RTL literal"):
        abc.candidates(g)


def test_external_timeout_is_not_accepted(monkeypatch, tmp_path):
    monkeypatch.setattr(abc.shutil, "which", lambda _: "yosys")

    def timed(*args, **kwargs):
        assert args[0] == ["yosys", "-s", "map.ys"] and kwargs["timeout"] == 120
        assert not kwargs.get("shell", False)
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(abc.subprocess, "run", timed)
    with pytest.raises(ValueError, match="120 seconds"):
        abc.candidates(_boundary(), workdir=tmp_path)
    assert not list(tmp_path.iterdir())


@YOSYS
def test_real_abc_q_d_aliases_constants_unused_inputs_and_replay(tmp_path, monkeypatch):
    g = _boundary()
    original = copy.deepcopy(vars(g))
    work = tmp_path / "abc"
    batch = abc.candidates(g, 2, workdir=work)
    assert tuple(batch) == abc.MODES
    _exhaustive(g, batch, 2)
    assert all(
        c.outputs["$D.bank[7].q"] == g.state_bits["bank[7].q"] for c in batch.values()
    )
    assert vars(g) == original
    meta = json.loads((work / "manifest.json").read_bytes())
    assert list(meta["modes"]) == list(batch)
    assert set(meta["sha256"]) == {
        "cut.v",
        "map.ys",
        "map.log",
        "simple.json",
        "binary.json",
        "gates.json",
        "cmos.json",
    }
    for f, digest in meta["sha256"].items():
        assert digest == hashlib.sha256((work / f).read_bytes()).hexdigest()
    assert abc.cover(g, "abc-cmos-kernel", 2) == batch["abc-cmos-kernel"]

    # Replay every recipe from the *same* saved external results without
    # invoking nine more processes during offline regression.
    def replay(temp):
        for f in meta["sha256"]:
            if f.endswith(".json") or f == "map.log":
                shutil.copyfile(work / f, temp / f)

    monkeypatch.setattr(abc, "_invoke", replay)
    for mode, c in batch.items():
        assert abc.cover(g, mode, 2) == c
    assert abc.candidates(g, 2, workdir=work) == batch
    stale = tmp_path / "stale"
    stale.mkdir()
    (stale / "map.ys").write_text("prior", encoding="ascii")
    with pytest.raises(ValueError, match="empty ABC"):
        abc.candidates(g, 2, workdir=stale)
    assert (stale / "map.ys").read_text() == "prior"


@YOSYS
def test_constant_only_no_external_signals():
    g = rtl.Graph()
    g.outputs = {"one": 1, "zero": -1}
    result = abc.candidates(g)
    _exhaustive(g, result)
    assert all(not c.gates and c.ties == {0: 0, 1: 1} for c in result.values())


@YOSYS
def test_external_abc_on_flat_alu():
    g = rtl.read_design(ROOT / "examples" / "alu.sv", "alu")
    result = abc.candidates(g)
    _exhaustive(g, result)
    assert all(
        len(cell.args) <= 2 for cell in result["abc-binary-direct"].gates.values()
    )


def _equations(c):
    def ports(mapping):
        return {k: v + 1 for k, v in mapping.items()}

    nodes = {v + 1: ("IN", ()) for v in c.inputs.values()}
    nodes.update({v + 1: ("STATE", ()) for v in c.state.values()})
    nodes.update(
        {v + 1: ("TRUE" if truth else "FALSE", ()) for v, truth in c.ties.items()}
    )
    for v, gate in c.gates.items():
        nodes[v + 1] = (
            "NOT" if gate.kind == "INV" else gate.kind,
            tuple(pin + 1 for pin in gate.args),
        )
    return {
        "nodes": nodes,
        "inputs": ports(c.inputs),
        "outputs": ports(c.outputs),
        "clock": c.clock,
        "state": ports(c.state),
        "next": ports(c.next),
    }


@YOSYS
def test_serv_all_recipes_and_independent_truth(tmp_path):
    z = pytest.importorskip("z3")
    from examples.board import generate as board

    paths = board.sources()
    g = rtl.read_design(paths, "serv_counter")
    batch = abc.candidates(g)
    assert (
        len(g.state_bits) == 200 and len(g.outputs) == 9 and tuple(batch) == abc.MODES
    )
    golden = {
        1: z.BoolVal(True),
        **{i: z.Bool(f"s{i}") for i in (*g.inputs.values(), *g.state_bits.values())},
    }

    def bit(pin):
        return golden[pin] if pin > 0 else z.Not(golden[-pin])

    for i, (op, args) in g.nodes.items():
        if op == "OR":
            golden[i] = z.Or(*map(bit, args))
        if op == "XOR":
            golden[i] = z.Xor(*map(bit, args))
    for mode, c in batch.items():
        _identity(g, c)
        impl = {v: golden[v] for v in (*c.inputs.values(), *c.state.values())}
        impl.update({v: z.BoolVal(bool(t)) for v, t in c.ties.items()})
        for i, gate in c.gates.items():
            value = z.And(*(impl[p] for p in gate.args))
            impl[i] = z.Not(value) if gate.inv else value
        solver = z.Solver()
        solver.set(timeout=20000)
        solver.add(
            z.Or(
                *(
                    bit(src[name]) != impl[dst[name]]
                    for src, dst in ((g.outputs, c.outputs), (g.next_bits, c.next))
                    for name in src
                )
            )
        )
        assert solver.check() == z.unsat, mode
    proof = formal.prove(
        paths, "serv_counter", _equations(batch["abc-simple-cut4d"]), tmp_path
    )
    assert proof["status"] == "PROVED" and proof["checked_bits"] == 209, proof


@YOSYS
@pytest.mark.skipif(
    not any(shutil.which(t) for t in ("g++", "clang++", "wsl.exe")),
    reason="requires the C++17 grid router",
)
def test_clocked_abc_route_and_checkpoint_replay(tmp_path):
    pytest.importorskip("z3")
    from rededa import optimize, weave

    source = ROOT / "examples" / "clocked" / "bcd_counter.sv"
    before = tmp_path / "before"
    after = tmp_path / "after"
    for out, extra in (
        (before, {"mapper": "abc-simple-cut4d"}),
        (after, {"floorplan": str(before / "route.json")}),
    ):
        opts = optimize.Options(
            topology="grid",
            router="classic",
            effort="fast",
            clock_source="ring",
            **extra,
        )
        report = weave.compile_chip(source, "bcd_counter", out, opts, frontend="slang")
        assert report["engine"] == "abc"
        assert report["core"]["mapper"] == "abc-simple-cut4d"
        assert report["formal"]["status"] == "PROVED"
        assert report["game"]["status"] == "NOT_RUN"
    for name in ("layout.json", "netlist.json", "physical.json", "osc.json"):
        assert json.loads((before / name).read_bytes()) == json.loads(
            (after / name).read_bytes()
        )
