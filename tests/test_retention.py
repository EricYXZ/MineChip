"""Cold-load protocol with real tiny Anvil regions and a synthetic lab transport.

No JVM is started. The Java launcher is replaced in every test.
"""

import csv
import json
import shutil

import pytest
from test_anvil import write_fixture

from rededa import memrtl, retention


def write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf8")


def read_json(path):
    return json.loads(path.read_text(encoding="utf8"))


def write_csv(path, header, rows):
    with path.open("w", newline="", encoding="utf8") as f:
        writer = csv.writer(f)
        writer.writerow(header.split())
        writer.writerows(rows)


def write_trial(folder, tests, initial):
    write_json(
        folder / "status.json",
        {
            "status": "PASS",
            "phase": "FINISHED",
            "errors": 0,
            "vector": len(tests) - 1,
            "total_vectors": len(tests),
            "reload": True,
            "build_only": False,
            "q_bits": 2,
            "commands_placed": 0,
        },
    )
    write_csv(
        folder / "initial.csv",
        "tick inputs clock observed observed_q pending_ticks status",
        [[20, "0000", 0, initial[1], initial[0], 0, "PASS"]],
    )
    write_csv(
        folder / "states.csv",
        "vector tick inputs clock expected_q observed_q status q_checked",
        [
            [i, i + 50, a, a[-1], q, q, "PASS", "true"]
            for i, (a, b, q) in enumerate(tests)
        ],
    )
    write_csv(
        folder / "samples.csv",
        "tick inputs expected observed status",
        [[i + 50, a, b, b, "PASS"] for i, (a, b, q) in enumerate(tests)],
    )
    write_csv(
        folder / "timing.csv",
        "vector sample_tick pending_ticks status",
        [[i, i + 50, 0, "PASS"] for i in range(len(tests))],
    )
    write_csv(
        folder / "events.csv",
        "tick vector kind detail",
        [[i + 49, i, "DRIVE", a] for i, (a, b, q) in enumerate(tests)],
    )
    write_csv(
        folder / "activity.csv", "vector changes", [[i, 0] for i in range(len(tests))]
    )
    (folder / "readback.txt").write_text("sample readback")


def make_fixture(tmp_path):
    # The real Anvil fixture contains two locked bits, their drivers and probes.
    # Test pin order deliberately differs from CSV order, both on address and Q.
    out = tmp_path / "build"
    info = memrtl.write_workload(out, 2, 1, profile="smoke")
    assert info["final_q"] == "10"
    prior = tmp_path / "lab" / "prior"
    world = prior / "saves" / "chip"
    registers = {}
    devices = {}
    for i, name in enumerate(info["state_order"]):
        z = 5 + 4 * i
        registers[name] = {"master": [2, 65, z], "slave": [5, 65, z], "q": [7, 65, z]}
        devices[2, 65, z] = "repeater"
        devices[4, 65, z] = "repeater[facing=west,powered=true]"
        devices[5, 65, z] = (
            "repeater[locked=true,powered=" + ("true" if i == 0 else "false") + "]"
        )
        devices[7, 65, z] = "redstone_lamp[lit=" + ("true" if i == 0 else "false") + "]"
    inputs = {name: [i + 2, 65, 2] for i, name in enumerate(info["input_order"])}
    devices.update({tuple(pos): "lever" for pos in inputs.values()})
    devices[9, 65, 3] = "redstone_lamp[lit=true]"
    layout = {
        "clock": "clk",
        "inputs": inputs,
        "outputs": {"dout": [9, 65, 3]},
        "registers": registers,
        "blocks": [[*p, b] for p, b in devices.items()],
        "idle_outputs": {"dout": 0},
    }
    write_json(out / "layout.json", layout)
    write_json(
        out / "lab.json",
        {"timeoutSeconds": 300, "requireZero": True, "failFast": False},
    )
    (out / "place.mcfunction").write_text("# inspect-only fixture\n")
    write_fixture(world, devices)
    header = [
        "wait 250",
        "in 3 65 2",
        "in 2 65 2",
        "in 4 65 2",
        "in 5 65 2",
        "out 9 65 3",
        "clock 5 65 2",
        "state 7 65 9",
        "state 7 65 5",
    ]
    tests = [
        (r.drive[1] + r.drive[0] + r.drive[2:], r.expected, r.expected_q[::-1])
        for r in memrtl.observations(2, 1, profile="smoke")
    ]
    (out / "test.txt").write_text(
        "\n".join([*header, *("test " + " ".join(row) for row in tests)]) + "\n"
    )
    shutil.copyfile(out / "test.txt", prior / "test.txt")
    write_trial(prior, tests, ("00", "0"))
    return out, world, devices


@pytest.fixture(autouse=True)
def block_launcher(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("a real Minecraft invocation is never permitted in this suite")

    monkeypatch.setattr(retention.lab, "run_lab", forbidden)


def use_trial(monkeypatch, world, devices, fault=""):
    def simulate(stage, take, *, reload):
        assert reload == world
        assert (stage / "before.json").is_file()
        assert not read_json(stage / "lab.json")["requireZero"]
        assert read_json(stage / "lab.json")["failFast"]
        assert not (stage / "osc.json").exists()
        folder = world.parent.parent.parent / take
        copy = folder / "saves" / "chip"
        shutil.copytree(world, copy)
        tests = [
            tuple(line.split()[1:])
            for line in (stage / "test.txt").read_text().splitlines()
            if line.startswith("test ")
        ]
        assert tests == [("0000", "1", "01"), ("1000", "0", "01"), ("0000", "1", "01")]
        write_trial(folder, tests, ("00", "0") if fault == "startup" else ("01", "1"))
        if fault == "pending":
            (folder / "timing.csv").write_text(
                (folder / "timing.csv")
                .read_text()
                .replace("0,50,0,PASS", "0,50,1,PASS")
            )
        if fault == "sample":
            (folder / "samples.csv").write_text(
                (folder / "samples.csv").read_text().replace("1000,0,0", "1000,0,1")
            )
        if fault == "transient":
            with (folder / "events.csv").open("a") as f:
                f.write("50,0,Q1,changed\n")
        if fault == "clock":
            with (folder / "events.csv").open("a") as f:
                f.write("50,0,clock,rising\n")
        if fault == "skip":
            (folder / "events.csv").write_text("tick,vector,kind,detail\n")
        if fault == "uncounted":
            (folder / "states.csv").write_text(
                (folder / "states.csv").read_text().replace("true", "false")
            )
        if fault == "post_save":
            write_fixture(
                copy, {**devices, (5, 65, 5): "repeater[locked=true,powered=false]"}
            )
        if fault == "install":
            status = read_json(folder / "status.json")
            status["commands_placed"] = 1
            write_json(folder / "status.json", status)
        return folder

    monkeypatch.setattr(retention.lab, "run_lab", simulate)


def test_qualify_reads_both_regions_and_preserves_build(tmp_path, monkeypatch):
    out, world, devices = make_fixture(tmp_path)
    use_trial(monkeypatch, world, devices)
    files = {p: p.read_bytes() for p in out.iterdir() if p.is_file()}
    summary = retention.qualify(out, world, "ok")
    assert summary == read_json(out / "retention/summary.json")
    assert summary["status"] == "PASS" and summary["identical_snapshots"]
    assert summary["vectors"] == 3 and summary["readback"] == 2
    assert summary["clock_edges"] == summary["writes"] == 0
    assert summary["set_bits"] == 1 and summary["final_q"] == "10"
    stage = out / summary["evidence"]
    assert read_json(stage / "before.json")["idle"]["registers"] == {
        "mem[0]": 1,
        "mem[1]": 0,
    }
    assert read_json(stage / "after.json")["status"] == "PASS"
    assert read_json(stage / "probe-order.json")["inputs"] == [
        "addr",
        "we",
        "din",
        "clk",
    ]
    assert all(p.read_bytes() == b for p, b in files.items())


@pytest.mark.parametrize(
    "fault",
    [
        "startup",
        "pending",
        "sample",
        "transient",
        "clock",
        "skip",
        "uncounted",
        "post_save",
        "install",
    ],
)
def test_reject_bad_reload_samples(tmp_path, monkeypatch, fault):
    out, world, devices = make_fixture(tmp_path)
    use_trial(monkeypatch, world, devices, fault)
    with pytest.raises(ValueError):
        retention.qualify(out, world, fault)
    assert read_json(out / "retention/summary.json")["status"] == "FAIL"


@pytest.mark.parametrize(
    "fault",
    [
        "lost",
        "prior",
        "alias",
        "csv",
        "unknown",
        "zero",
        "clock",
        "missing",
        "preloaded",
    ],
)
def test_reject_corrupt_source_before_launch(tmp_path, fault):
    out, world, devices = make_fixture(tmp_path)
    if fault == "lost":
        write_fixture(
            world, {**devices, (5, 65, 5): "repeater[locked=true,powered=false]"}
        )
    if fault == "prior":
        (world.parent.parent / "test.txt").write_text("test 0000 1 01\n")
    if fault == "alias":
        path = out / "test.txt"
        path.write_text(path.read_text().replace("state 7 65 9", "state 7 65 5"))
    if fault == "csv":
        path = out / "readback.csv"
        path.write_text(path.read_text().replace("0100,0,10", "1101,0,10"))
    if fault == "unknown":
        path = out / "test.txt"
        path.write_text(path.read_text().replace("in 3 65 2", "in 11 65 2"))
    if fault == "zero":
        memrtl.write_workload(out, 2, 1, retain=False)
    if fault == "clock":
        path = out / "test.txt"
        path.write_text(path.read_text().replace("clock 5 65 2", "clock 4 65 2"))
    if fault == "missing":
        path = out / "readback.csv"
        path.write_text("\n".join(path.read_text().splitlines()[:-1]))
    if fault == "preloaded":
        path = world.parent.parent / "initial.csv"
        path.write_text(path.read_text().replace("0,00,0,PASS", "0,01,0,PASS"))
    with pytest.raises(ValueError):
        retention.qualify(out, world, fault)
    assert read_json(out / "retention/summary.json")["status"] == "FAIL"


def test_single_lock_and_event_return_both_accepted(tmp_path):
    out, _, _ = make_fixture(tmp_path)
    info = read_json(out / "memory.json")
    layout = read_json(out / "layout.json")
    layout["sram"] = {"depth": 2, "width": 1}
    for r in layout["registers"].values():
        r.pop("master")
        r["slave"] = r["q"]
        r["lock"] = [6, 65, r["q"][2]]
    _, test, order, _ = retention._program(out, layout, info)
    assert test[1] == ["1000", "0", "01"] and order["state"] == ["mem[1]", "mem[0]"]
    layout["events"] = [{"destination": [7, 65, 9], "receiver": [8, 65, 9]}]
    path = out / "test.txt"
    path.write_text(path.read_text().replace("state 7 65 9", "state 8 65 9"))
    assert retention._program(out, layout, info)[1] == test


@pytest.mark.parametrize("key", ["", "..", "a/b", "x y", "a" * 80])
def test_reject_invalid_take(tmp_path, key):
    with pytest.raises(ValueError, match="trial key"):
        retention.qualify(tmp_path, tmp_path, key)
