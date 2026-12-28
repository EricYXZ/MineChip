"""Coverage tests. Fixtures use temporary assemblies or explicitly synthetic probes."""

from __future__ import annotations

import csv
import hashlib
import itertools
import json
import random
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from rededa import coverage as cov
from rededa import formal, gold, hierarchy, optimize, patterns

ROOT = Path(__file__).resolve().parents[1]


def save(path, obj):
    path.write_text(json.dumps(obj), encoding="utf8")


def table(path, rows):
    with path.open("w", newline="", encoding="utf8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


@pytest.mark.parametrize("kind", list(gold._PINS))
def test_bit_parallel_gate_truth_tables_match_standard_gold(kind):
    values = list(itertools.product((0, 1), repeat=len(gold._PINS[kind])))
    columns = [
        sum(row[i] << j for j, row in enumerate(values)) for i in range(len(values[0]))
    ]
    actual = cov._Logic((1 << len(values)) - 1).gate(kind, columns)
    expected = sum(
        int(formal._gold_gate(patterns.Bool, kind, row)) << j
        for j, row in enumerate(values)
    )
    assert actual == expected


def test_reconvergence_and_self_hold_do_not_count_as_a_read():
    # Q XOR Q cancels both paths. A self-loop only preserves state.
    oracle = SimpleNamespace(
        n=0,
        m=1,
        out=[2],
        d=[1],
        ins=[],
        states=[1],
        ops=[(2, "XOR", (1, 1))],
        c=SimpleNamespace(outputs=["y"]),
    )
    taps = SimpleNamespace(eval=lambda *_: {}, qnames=["a"])
    track = cov._track("manual", [("0", "0", "0"), ("1", "0", "0")], "0", oracle)
    sim = cov._Replay(oracle, taps, [track])
    assert sim.influence(0) == (0, 0)
    # Q now feeds another state bit, though both sampled values stay zero.
    oracle.m = 2
    oracle.states = [1, 3]
    oracle.d = [1, 1]
    taps.qnames.append("ctrl")
    track = cov._track("manual", [("0", "0", "00"), ("1", "0", "00")], "00", oracle)
    sim = cov._Replay(oracle, taps, [track])
    assert sim.influence(0) == (0, 2) and sim.influence(1) == (0, 0)


def test_sessions_have_independent_initial_conditions():
    # Two loads each begin at zero. A retained read starts at the last stored one.
    oracle = SimpleNamespace(
        n=0,
        m=1,
        out=[1],
        d=["1"],
        ins=[],
        states=[1],
        ops=[],
        c=SimpleNamespace(outputs=["y"]),
    )
    taps = SimpleNamespace(eval=lambda *_: {}, qnames=["q"])
    tracks = [
        cov._track("manual", [("0", "0", "0"), ("1", "1", "1")], "0", oracle),
        cov._track("autonomous", [("0", "1", "1")], "0", oracle, automatic=True),
        cov._track("cold", [("0", "1", "1")], "1", oracle),
    ]
    sim = cov._Replay(oracle, taps, tracks)
    assert sim.after[0] == 0b1110 and sim.before[0] == 0b1000
    assert not (sim.before[0] & ~sim.after[0])


class Direct:
    """A standalone pin permutation fixture with a true word-level simulator.

    The BUF chain is used only to discover the package drive pattern. This
    fixture never claims a formal proof or an observation from the game.
    """

    def __init__(self, folder, depth, width):
        self.depth, self.width = depth, width
        self.aw = (depth - 1).bit_length()
        self.n = 1 + self.aw + width
        self.m = depth * width
        self.clock = "tick"
        names = [f"u.{k}" for r in range(depth) for k in cov._bus(f"mem[{r}]", width)]
        self.c = SimpleNamespace(
            inputs=[f"p{i}" for i in range(self.n)], state=dict.fromkeys(names)
        )
        self.perm = list(range(self.n))
        random.Random(77).shuffle(self.perm)
        self.polarity = (1 << self.n) // 3
        nodes = {}
        pos = {}

        def alloc(op, *fan, at=None):
            k = len(nodes) + 1
            nodes[k] = [op, list(fan)]
            pos[k] = [k, 10, 10] if at is None else at
            return k

        inputs = {k: alloc("IN") for k in self.c.inputs}
        state = {k: alloc("STATE") for k in names}
        pins = []
        for j, pin in enumerate(
            ["we", *cov._bus("addr", self.aw), *cov._bus("din", width)]
        ):
            source = inputs[f"p{self.perm[j]}"]
            if self.polarity & (1 << j):
                source = alloc("NOT", source)
            alloc("BUF", source, at=[j, 64, 0])
            pins.append(
                {
                    "direction": "input",
                    "position": [j, 64, 1],
                    "face": "north",
                    "name": pin,
                    "use": "data",
                }
            )
        inst = {
            "name": "u",
            "kind": "sram",
            "depth": depth,
            "width": width,
            "pins": pins,
        }
        save(folder / "netlist.json", {"instances": [inst]})
        save(
            folder / "physical.json",
            {
                "nodes": nodes,
                "positions": pos,
                "inputs": inputs,
                "outputs": {"y": next(iter(state.values()))},
                "state": state,
                "next": state,
                "clock": "tick",
            },
        )

    def drive(self, words):
        mem = [0] * self.depth
        q = []
        vectors = []
        edges = 0
        previous = "0"
        for j, word in enumerate(words):
            v = (
                sum(int(word[pin]) << i for i, pin in enumerate(self.perm))
                ^ self.polarity
            )
            address = (v >> 1) & ((1 << self.aw) - 1)
            if previous == "0" and word[-1] == "1":
                assert j and word[:-1] == words[j - 1][:-1]
                edges += 1
                if v & 1 and address < self.depth:
                    mem[address] = v >> (1 + self.aw)
            previous = word[-1]
            vectors.append(
                (
                    word,
                    patterns.word(
                        mem[address] if address < self.depth else 0, self.width
                    ),
                )
            )
            q.append("".join(patterns.word(d, self.width) for d in mem))
        return patterns.Program(vectors, q, "test", edges=edges)


@pytest.mark.parametrize("depth,width", [(2, 1), (3, 1), (3, 128), (13, 7), (64, 32)])
def test_mapping_is_positional_bounded_and_reproducible(tmp_path, depth, width):
    oracle = Direct(tmp_path, depth, width)
    plan = cov.generate(tmp_path, oracle)
    assert plan == cov.generate(tmp_path, oracle)
    assert plan.edges == max(64, 3 * depth)
    assert plan.states[3 * depth] == "1" * (depth * width)
    assert plan.states[6 * depth] == "0" * (depth * width)
    assert "1" in plan.states[-1]
    assert plan.vectors[-1][0] == "0" * (oracle.n + 1)
    assert cov.generate(tmp_path, oracle, cycles=2).edges == 2
    assert cov.generate(tmp_path, oracle, limit=5).edges == 5
    assert cov.generate(tmp_path, oracle, trace="predefined.csv") is None


def test_large_unrelated_bus_does_not_expand_exponentially():
    words = cov._choices((1 << 2048) - 1, random.Random(2604))
    assert len(words) <= 256 and 0 in words and (1 << 2048) - 1 in words


def test_controller_trace_and_rom_are_preserved(tmp_path):
    oracle = Direct(tmp_path, 3, 2)
    oracle.m += 1
    assert cov.generate(tmp_path, oracle) is None
    oracle.m -= 1
    oracle.c.inputs[0] = "reset"
    assert cov.generate(tmp_path, oracle) is None
    oracle.clock = None
    assert cov.generate(tmp_path, oracle) is None
    save(tmp_path / "layout.json", {"top": "font"})
    save(tmp_path / "report.json", {})
    assert cov.analyze(tmp_path)["status"] == "NOT_APPLICABLE"


def test_bad_trace_rejected_before_coverage():
    oracle = SimpleNamespace(n=1, m=2, out=[1])
    with pytest.raises(ValueError, match="setup"):
        cov._track("manual", [("00", "0", "00"), ("11", "0", "00")], "00", oracle)
    with pytest.raises(ValueError, match="binary|bits"):
        cov._track("manual", [("00", "0", "x0")], "00", oracle)


@pytest.fixture(scope="module")
def assembly(tmp_path_factory):
    if not shutil.which("yosys"):
        pytest.skip("building a real temporary placement requires Yosys")
    folder = tmp_path_factory.mktemp("assembly")
    rtl = folder / "tiny.sv"
    rtl.write_text(
        "module tiny(input clk,load,input [1:0] key,input [2:0] payload,output [2:0] result);\n"
        "rededa_sram #(.DEPTH(3),.WIDTH(3)) block_a(.clk(clk),.we(load),.addr(key),"
        ".din(payload),.dout(result));\nendmodule\n"
    )
    out = folder / "project"
    hierarchy.build_rtl(
        [rtl],
        "tiny",
        out,
        optimize.Options(
            base=74, effort="fast", mapper="factor", clock_source="external"
        ),
        cov._read(ROOT / "src/minechip/pdk/weave26.json"),
        display=False,
        limit=64,
    )
    return out


def _oracle(out):
    layout = cov._read(out / "layout.json")
    spec = SimpleNamespace(
        inputs=list(layout["inputs"])[:-1],
        outputs=layout["outputs"],
        state=layout["registers"],
        clock=layout["clock"],
    )
    return patterns.Oracle(out, layout["top"], spec)


def _trial(folder, run, rows, initial):
    """Synthetic Java-format rows for strict evidence parser tests only."""
    status = {
        "status": "PASS",
        "phase": "FINISHED",
        "errors": 0,
        "total_vectors": len(rows),
        "q_bits": len(initial),
    }
    save(folder / (run + "_status.json"), status)
    table(
        folder / (run + "_initial.csv"),
        [
            {
                "status": "PASS",
                "tick": 10,
                "inputs": "0000000",
                "clock": "0",
                "observed_q": initial,
                "observed": initial[:3],
                "pending_ticks": "0",
            }
        ],
    )
    table(
        folder / (run + "_states.csv"),
        [
            {
                "status": "PASS",
                "vector": i,
                "tick": 20 + i,
                "inputs": a,
                "clock": a[-1],
                "expected_q": q,
                "observed_q": q,
                "q_checked": "true",
            }
            for i, (a, _, q) in enumerate(rows)
        ],
    )
    table(
        folder / (run + ".csv"),
        [
            {
                "status": "PASS",
                "tick": 20 + i,
                "inputs": a,
                "expected": y,
                "observed": y,
            }
            for i, (a, y, _) in enumerate(rows)
        ],
    )


@pytest.fixture
def trial(assembly, tmp_path):
    out = shutil.copytree(assembly, tmp_path / "toy")
    r = cov._read(out / "report.json")
    plan = [
        (*v, q)
        for v, q in zip(
            cov._read(out / "vectors.json"), cov._read(out / "states.json"), strict=True
        )
    ]
    runs = ["placed", "reloaded"]
    for run in runs:
        _trial(out, run, plan, "0" * 9)
    cold = cov._read(out / "cold-program.json")
    folder = out / "cold" / "fixture"
    folder.mkdir(parents=True)
    _trial(folder, "retained", cold["samples"], cold["final_q"])
    r["game"] = {
        "status": "PASS",
        "vectors_per_run": len(plan),
        "runs": runs,
        "cold_reload": {
            "status": "PASS",
            "evidence": "cold/fixture",
            "writes": 0,
            "clock_edges": 0,
            "identical_snapshots": True,
            "vectors": len(cold["samples"]),
            "final_q": cold["final_q"],
            "set_bits": cold["final_q"].count("1"),
        },
    }
    save(out / "report.json", r)
    return out


def test_offline_rows_and_strict_game_mode(assembly):
    got = cov.analyze(assembly)
    assert got["status"] == "PASS" and not got["measured"]
    assert got["summary"]["post_reload_ones"] is None
    assert got["summary"]["bits_both"] == got["summary"]["read_sensitive_bits"] == 9
    assert got["summary"]["invalid_write_addresses"] > 0
    assert got["banks"]["block_a"]["untouched_rows"] == []
    with pytest.raises(ValueError, match="Java release"):
        cov.analyze(assembly, mode="game")


def test_duplicate_trials_not_counted_twice_and_cold_zero_is_known(trial):
    def snapshot():
        return {
            p.relative_to(trial): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in trial.rglob("*")
            if p.is_file()
        }

    before = snapshot()
    actual = cov.analyze(trial)
    planned = cov.analyze(trial, mode="offline")
    assert before == snapshot()
    assert actual["measured"] and not planned["measured"]
    assert actual["campaigns"]["manual"]["runs_checked"] == 2
    assert actual["campaigns"]["cold"]["rising_edges"] == 0
    assert actual["summary"]["changes_01"] == planned["summary"]["changes_01"]
    assert (
        actual["summary"]["post_reload_ones"]
        == cov._read(trial / "states.json")[-1].count("1")
        > 0
    )
    assert actual["summary"]["requested_word_edges"] == (
        actual["summary"]["changed_word_edges"]
        + actual["summary"]["unchanged_requests"]
    )
    for row in actual["banks"]["block_a"]["rows"]:
        assert row["after_reload"] == sum(
            b["after_reload"] << b["bit"] for b in row["bits"]
        )


def test_unchanged_request_is_distinct_from_storage_transition(assembly):
    oracle = _oracle(assembly)
    layout = cov._read(assembly / "layout.json")
    taps = cov._Taps(cov._read(assembly / "physical.json"), layout["instances"], oracle)
    drive = ["0000000"]
    for word in ("000", "100", "100", "000"):
        drive.extend("100" + word + level for level in "010")
    prog = oracle.drive(drive)
    samples = [(*v, q) for v, q in zip(prog.vectors, prog.states, strict=True)]
    track = cov._track("manual", samples, "0" * 9, oracle)
    sim = cov._Replay(oracle, taps, [track])
    report = cov._bank_report(taps.banks[0], sim, taps.qnames, None)
    row = report["rows"][0]
    assert row["requested_edges"] == 4 and row["unchanged_requests"] == 2
    assert row["changed_edges"] == 2 and report["untouched_rows"] == [1, 2]
    assert row["bits"][0]["rise"] == row["bits"][0]["fall"] == 1
    assert report["summary"]["bits_both"] == 1
    assert report["no_read_influence"] == [1, 2]


@pytest.mark.parametrize(
    "file,field",
    [
        ("placed", "observed"),
        ("reloaded", "expected"),
        ("reloaded_states", "observed_q"),
        ("reloaded_states", "q_checked"),
        ("placed_initial", "observed_q"),
        ("placed_states", "clock"),
        ("placed_states", "tick"),
        ("reloaded_states", "vector"),
        ("cold/fixture/retained_states", "observed_q"),
        ("cold/fixture/retained", "observed"),
        ("cold/fixture/retained_initial", "observed_q"),
    ],
)
def test_no_fallback_to_offline_after_measured_corruption(trial, file, field):
    path = trial / (file + ".csv")
    rows = list(csv.DictReader(path.read_text().splitlines()))
    row = rows[len(rows) // 2]
    old = row[field]
    row[field] = str(1 - int(old[0])) + old[1:] if old[0] in "01" else old + "x"
    if field == "observed_q" and "expected_q" in row:
        row["expected_q"] = row[field]
    if field == "observed" and "expected" in row:
        row["expected"] = row[field]
    table(path, rows)
    with pytest.raises(ValueError, match="SRAM coverage"):
        cov.analyze(trial)
    assert cov.analyze(trial, mode="offline")["mode"] == "offline"


@pytest.mark.parametrize(
    "fault",
    [
        "source_hash",
        "physical_graph",
        "state_map",
        "duplicate_state",
        "missing_driver",
        "rewire_addr",
        "probe_order",
        "q_and_script",
        "lamp_and_script",
        "false_retention",
        "extra_run",
    ],
)
def test_structural_and_correlated_faults(trial, fault):
    r = cov._read(trial / "report.json")
    l = cov._read(trial / "layout.json")
    p = cov._read(trial / "physical.json")
    path = trial / "test.txt"
    lines = path.read_text().splitlines()
    if fault == "source_hash":
        r["formal"]["reference_json_sha256"] = "0" * 64
    if fault == "physical_graph":
        r["formal"]["physical_graph_sha256"] = "0" * 64
    if fault == "state_map":
        l["instances"][0]["state_map"] = {"mem[0][0]": "alien"}
    if fault == "duplicate_state":
        l["registers"][list(l["registers"])[1]]["q"] = l["registers"][
            next(iter(l["registers"]))
        ]["q"]
    if fault in ("missing_driver", "rewire_addr"):
        pins = {pin["name"]: pin for pin in l["instances"][0]["pins"]}

        def lead(k):
            x, y, z = pins[k]["position"]
            return next(i for i, pt in p["positions"].items() if pt == [x, y, z - 1])

        a, b = lead("addr[0]"), lead("addr[1]")
        if fault == "missing_driver":
            p["positions"][a] = [999, 99, 99]
        if fault == "rewire_addr":
            p["positions"][a], p["positions"][b] = p["positions"][b], p["positions"][a]
    if fault == "probe_order":
        i = next(i for i, s in enumerate(lines) if s.startswith("state "))
        lines[i], lines[i + 1] = lines[i + 1], lines[i]
    if fault in ("q_and_script", "lamp_and_script"):
        key = "states" if fault == "q_and_script" else "vectors"
        entries = cov._read(trial / (key + ".json"))
        i = next(i for i, s in enumerate(lines) if s.startswith("test "))
        words = lines[i].split()
        bit = 3 if key == "states" else 2
        words[bit] = str(1 - int(words[bit][0])) + words[bit][1:]
        lines[i] = " ".join(words)
        if key == "states":
            entries[0] = words[bit]
        else:
            entries[0][1] = words[bit]
        save(trial / (key + ".json"), entries)
    if fault == "false_retention":
        r["game"]["cold_reload"]["set_bits"] += 1
    if fault == "extra_run":
        (trial / "repeat_5.csv").write_text("unused")
    save(trial / "report.json", r)
    save(trial / "layout.json", l)
    save(trial / "physical.json", p)
    net = cov._read(trial / "netlist.json")
    net["instances"] = l["instances"]
    save(trial / "netlist.json", net)
    path.write_text("\n".join(lines) + "\n")
    mode = "offline" if fault in ("q_and_script", "lamp_and_script") else "game"
    with pytest.raises(ValueError, match="SRAM coverage"):
        cov.analyze(trial, mode=mode)


@pytest.fixture(scope="module", params=["pixel_count", "sweep"])
def capture(tmp_path_factory, request):
    if not shutil.which("yosys"):
        pytest.skip("Yosys needed for independent reference")
    from rededa import arrayinfer

    top = request.param
    src = ROOT / "examples/macros/rtl" / (top + ".sv")
    out = tmp_path_factory.mktemp(top)
    design = (
        arrayinfer.split([src], top, allow_feedback=True) if top == "sweep" else None
    )
    if top == "sweep":
        assert design is not None
    opt = optimize.Options(
        base=74, mapper="factor", effort="fast", clock_source="external"
    )
    hierarchy.build_rtl(
        [src],
        top,
        out,
        opt,
        cov._read(ROOT / "src/minechip/pdk/weave26.json"),
        display=False,
        design=design,
        cycles=16,
    )
    return out


def test_capture_is_not_an_architectural_or_write_edge(capture):
    layout = cov._read(capture / "layout.json")
    result = cov.analyze(capture)
    assert result["campaigns"]["manual"]["rising_edges"] == 16
    assert len(layout["captures"]) == 4
    assert set(layout["captures"]).isdisjoint(layout["registers"])
    assert result["register_bits"] == len(layout["registers"])
    assert (
        result["register_bits"]
        == result["summary"]["storage_bits"] + result["peripheral_bits"]
    )
    assert all(
        not b["name"].startswith("$sample")
        for row in result["banks"]["histogram"]["rows"]
        for b in row["bits"]
    )
    rows = result["banks"]["histogram"]["rows"]
    if result["top"] == "sweep":
        # First and last manual edges reset the cursor. Registered LEDs see
        # the pre-edge row. The temporary sample is invisible at the lamps.
        assert result["summary"]["storage_bits"] == 20
        assert result["summary"]["requested_word_edges"] == 14
        assert [r["next_sensitive_edges"] for r in rows] == [3, 3, 3, 3, 2]
        assert all(not r["lamp_sensitive_samples"] for r in rows)
        assert cov.generate(capture, _oracle(capture)) is None
    else:
        vectors = cov._read(capture / "vectors.json")
        requests = sum(a[-1] == "1" and "1" in a[:2] for a, _ in vectors)
        assert result["summary"]["storage_bits"] == 32
        assert result["summary"]["requested_word_edges"] == requests
        assert all(r["lamp_sensitive_samples"] == r["addressed_samples"] for r in rows)
        # The top bit of the count cannot influence a different bit of the
        # increment result. Its own D is explicitly excluded from a read.
        assert all(not r["bits"][-1]["next_sensitive_edges"] for r in rows)


@pytest.mark.parametrize(
    "fault", ["overlap", "count", "timing", "wrong_buffer", "missing_commit"]
)
def test_capture_phase_order_and_cut_bindings(capture, fault):
    r = cov._read(capture / "report.json")
    l = cov._read(capture / "layout.json")
    p = cov._read(capture / "physical.json")
    key, item = next(iter(l["captures"].items()))
    if fault == "overlap":
        l["registers"][key] = item
    if fault == "count":
        l["memories"]["capture_bits"] -= 1
    if fault == "timing":
        r["capture_paths"][key]["close_rt"] = r["cts"]["first_commit_rt"]
        r["cts"]["last_sample_close_rt"] = r["cts"]["first_commit_rt"]
    if fault == "wrong_buffer":
        node = next(k for k, v in p["positions"].items() if v == item["q"])
        p["nodes"][node][0] = "STATE"
    if fault == "missing_commit":
        r["clock_paths"].pop(next(iter(r["clock_paths"])))
    with pytest.raises(ValueError):
        cov._check_captures(l, r, p)


@pytest.mark.parametrize(
    "name",
    [
        "banked_sram",
        "generated_banks",
        "inline_memory",
        "indirect",
        "rom_to_ram",
        "odd_sram",
        "pixel_count",
        "sweep",
        "array_controller",
        "memory_engine",
        "fib_cpu",
        "sram_8x8",
        "byte_store",
    ],
)
def test_optional_published_hardware(name):
    out = ROOT / "build/v2" / name
    if not (out / (name + ".zip")).exists():
        pytest.skip("optional published archive absent")
    result = cov.analyze(out, mode="game")
    assert result["status"] == "PASS" and result["measured"]
    s = result["summary"]
    assert s["post_reload_ones"] is not None
    assert (
        s["changed_word_edges"] + s["unchanged_requests"] == s["requested_word_edges"]
    )
    assert s["read_sensitive_rows"] <= s["rows"] and s["bits_both"] <= s["storage_bits"]
    if name == "pixel_count":
        assert s["requested_word_edges"] == s["changed_word_edges"] == 166
        assert s["bits_both"] == 32 and result["register_bits"] == 32
        assert all(
            r["lamp_sensitive_samples"] > 0
            for r in result["banks"]["histogram"]["rows"]
        )
    if name == "sweep":
        assert s["requested_word_edges"] == s["changed_word_edges"] == 158
        assert s["bits_both"] == 20 and result["register_bits"] == 27
        assert all(
            r["lamp_sensitive_samples"] == 0 and r["next_sensitive_edges"] > 0
            for r in result["banks"]["histogram"]["rows"]
        )
    if name in ("fib_cpu", "array_controller", "memory_engine"):
        assert cov.generate(out, _oracle(out)) is None
    if name == "array_controller":
        assert result["banks"]["history"]["untouched_rows"] == [11]
    if name == "byte_store":
        assert s["bits_both"] == s["read_sensitive_bits"] == 512
    if name in (
        "banked_sram",
        "generated_banks",
        "inline_memory",
        "indirect",
        "rom_to_ram",
        "odd_sram",
    ):
        oracle = _oracle(out)
        plan = cov.generate(out, oracle, cycles=64)
        assert plan.edges == 64 and plan == cov.generate(out, oracle, cycles=64)
        assert all(
            any(a == "1" and b == "0" for a, b in itertools.pairwise(column))
            for column in zip(*plan.states, strict=True)
        )
