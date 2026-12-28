"""Small synthetic traces exercise order/coverage checks without a game launch."""

import csv
import json

import pytest

from examples.falling import audit


def _test_pins():
    pins = []
    test = []
    for index, name in enumerate(
        ["reset", "prog", "slot[0]", "slot[1]", *[f"nibble[{i}]" for i in range(4)], "clk", "RUN"]
    ):
        pos = [60 - index * 2, 64, -18]
        kind = {"RUN": "run", "clk": "clock"}.get(name, "input")
        pins.append(dict(kind=kind, contact=pos, name=name, facing="north"))
        if name != "RUN":
            test.append("in " + " ".join(map(str, pos)))
        if name == "clk":
            test.append("clock " + " ".join(map(str, pos)))
    for i in reversed(range(24)):
        pos = [60 - i % 4 * 2, 90 - i // 4 * 2, -18]
        pins.append(dict(kind="output", contact=pos, name=f"led[{i}]", facing="north"))
        test.append("out " + " ".join(map(str, pos)))
    return dict(status="PASS", pins=pins), "\n".join(test)


def test_reversed_probe_order_and_miswired_lamp():
    p, test = _test_pins()
    inputs, outputs, positions = audit.panel(p, test)
    assert len(inputs) == 9 and inputs[-1] == "clk"
    assert outputs == [f"led[{i}]" for i in reversed(range(24))]
    assert positions["led[23]"] == [54, 80, -18]
    p["pins"][-1]["contact"][0] += 1
    with pytest.raises(ValueError, match="screen coordinate"):
        audit.panel(p, test)


def _write(path, entries):
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(entries[0]))
        writer.writeheader()
        writer.writerows(entries)


def test_clock_trace_tampering_and_loop_coverage(tmp_path):
    spec = dict(
        registers=[dict(name="b"), dict(name="a")],
        inputs="000000000",
        expected=[dict(q="01", out="10")],
    )
    summary = dict(
        q_order=["a", "b"], output_order=["y", "x"], writes=[dict(edge=0, led=2, cleared=False)]
    )
    refs = [dict(edge=0, q_before="00", q_after="10", before_bits="00", expected_bits="01")]
    row = dict(
        edge=0,
        inputs="000000000",
        expected_q="01",
        observed_q="01",
        expected="10",
        observed="10",
        status="PASS",
        sample_gt=64,
        rise_gt=10,
    )
    _write(tmp_path / "run-trace.csv", [row])

    def check(complete=False):
        return audit._automatic(tmp_path, spec, summary, refs, ["x", "y"], True, complete)

    report = check()
    assert not report["completed_loop"] and report["sampled_q_transitions"] == 1
    assert report["frames"][0]["sample_gt"] == 64
    with pytest.raises(ValueError, match="line clear"):
        check(complete=True)
    for key in ("observed_q", "expected_q", "observed", "expected", "inputs", "status"):
        _write(tmp_path / "run-trace.csv", [dict(row, **{key: "00"})])
        with pytest.raises(ValueError, match="automatic game sample"):
            check()
    spec["expected"][0]["q"] = "10"
    with pytest.raises(ValueError, match="clock plan"):
        check()


def test_manual_replay_checks_every_setup_rise_and_hold(tmp_path):
    summary = dict(
        q_order=["a"],
        input_order=["prog", "reset"],
        output_order=["out"],
        patches=[0xC8, 0x32],
        writes=[],
    )
    refs = [
        dict(edge=0, input_bits="01", q_before="0", q_after="1", before_bits="0", expected_bits="1")
    ]
    vectors = [["100", "0"], ["101", "1"], ["100", "1"]]
    states = ["0", "1", "1"]
    test = "test 100 0 0\ntest 101 1 1\ntest 100 1 1\n"
    (tmp_path / "vectors.json").write_text(json.dumps(vectors))
    (tmp_path / "states.json").write_text(json.dumps(states))
    samples = [
        dict(tick=i * 16, inputs=x, observed=y, expected=y, status="PASS")
        for i, (x, y) in enumerate(vectors)
    ]
    q = [
        dict(vector=i, tick=i * 16, inputs=x, observed_q=y, expected_q=y, status="PASS")
        for i, (x, y) in enumerate(vectors)
    ]
    _write(tmp_path / "reloaded.csv", samples)
    _write(tmp_path / "reloaded_states.csv", q)

    def check():
        return audit._manual(
            tmp_path, test, summary, refs, ["reset", "prog", "clk"], ["out"], ["a"], ["reloaded"]
        )

    assert check()["samples_per_run"] == 3
    q[-1]["observed_q"] = "0"
    _write(tmp_path / "reloaded_states.csv", q)
    with pytest.raises(ValueError, match="vector 2"):
        check()
    (tmp_path / "states.json").write_text('["0","1","0"]')
    with pytest.raises(ValueError, match="manual vectors"):
        check()
