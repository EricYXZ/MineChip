"""Verify a written SRAM across an actual Java save and a separate cold load.

Only the independent trial's external address levers may change. Never edits
the source save, never resets a running memory, and never drives a write edge.
"""

from __future__ import annotations

import csv
import re
import shutil
from pathlib import Path

from .. import anvil, memrtl
from .. import qualify as lab
from ..export import dump


def _require(ok, reason):
    if not ok:
        raise ValueError(f"SRAM retention: {reason}")


def _csv(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _order(lines, kind, named):
    """Bind test probes to physical coordinates. Reject aliases and duplicates."""
    index = {}
    for name, coordinates in named.items():
        for pos in coordinates:
            before = index.setdefault(tuple(pos), name)
            _require(before == name, f"aliased {kind} probes {name} and {before}")
    found = []
    for line in lines:
        if line[0] != kind:
            continue
        pos = tuple(map(int, line[1:]))
        _require(len(pos) == 3 and pos in index, f"unknown {kind} probe {pos}")
        found.append(index[pos])
    _require(
        len(found) == len(named) and set(found) == set(named),
        f"incomplete {kind} probe map",
    )
    return found


def _permute(bits, canonical, actual):
    values = dict(zip(canonical, bits, strict=True))
    return "".join(values[k] for k in actual)


def _program(out, layout, info):
    """Validate the signature, then adapt the independent sweep to real pins."""
    d, w = info["depth"], info["width"]
    final = memrtl.retained_bits(d, w)
    binding = info.get("binding", {})
    _require(
        binding == layout.get("sram", {}).get("binding", {}),
        "macro pin correspondence changed",
    )
    def actual(names):
        return [binding.get(k,k) for k in names]
    _require(
        info["retain"] is True and "1" in final,
        "a nonzero retained workload is required",
    )
    _require(
        info["final_q"] == final and info["state_order"] == actual(memrtl.state_names(d, w)),
        "memory signature or bit order does not match the RTL",
    )
    _require(
        info["retained_words"] == memrtl.retained_words(d, w), "invalid word signature"
    )

    def bits(name, n):
        return [f"{name}[{i}]" for i in range(n)] if n > 1 else [name]

    inputs = actual(["we", *bits("addr", (d-1).bit_length()), *bits("din", w), "clk"])
    outputs = actual(bits("dout", w))
    enable,clock_pin=inputs[0],inputs[-1]
    _require(
        info["input_order"] == inputs and info["output_order"] == outputs,
        "incorrect CSV pin order",
    )
    _require(
        layout["clock"] == clock_pin
        and set(layout["inputs"]) == set(inputs)
        and set(layout["outputs"]) == set(outputs)
        and set(layout["registers"]) == set(info["state_order"]),
        "layout does not match the SRAM ABI",
    )
    lines = [
        s.split()
        for s in (out / "test.txt").read_text(encoding="utf-8-sig").splitlines()
        if s.strip()
    ]
    pin_order = _order(lines, "in", {k: [v] for k, v in layout["inputs"].items()})
    lamp_order = _order(lines, "out", {k: [v] for k, v in layout["outputs"].items()})
    # A locked repeater exposes the latch itself. A column return exposes
    # its receiving bulb. Both are bound through the logical register name.
    receivers = {
        tuple(e["destination"]): e["receiver"] for e in layout.get("events", [])
    }
    probes = {}
    for name, reg in layout["registers"].items():
        q = reg["q"]
        probes[name] = [q, reg["slave"], receivers.get(tuple(q), q)]
    q_order = _order(lines, "state", probes)
    clock = [list(map(int, line[1:])) for line in lines if line[0] == "clock"]
    _require(clock == [layout["inputs"][clock_pin]], "manual clock probe binding is wrong")
    table = _csv(out / "readback.csv")
    _require(len(table) == d, "readback must cover every address exactly once")
    test = []
    for i, (record, (a, b)) in enumerate(
        zip(table, memrtl.readback(d, w), strict=True)
    ):
        _require(
            (
                record["address"],
                record["drive"],
                record["expected"],
                record["expected_q"],
            )
            == (str(i), a, b, final),
            f"invalid readback row {i}",
        )
        drive = _permute(a, inputs, pin_order)
        _require(
            drive[pin_order.index(enable)] == drive[pin_order.index(clock_pin)] == "0",
            "write attempted",
        )
        test.append(
            [
                drive,
                _permute(b, outputs, lamp_order),
                _permute(final, info["state_order"], q_order),
            ]
        )
    previous = [line[1:] for line in lines if line[0] == "test"]
    _require(
        previous and previous[-1] == test[0],
        "prior workload did not park on the retained address-zero value",
    )
    # Leave all levers, including address, at zero for a second Anvil audit.
    test.append(test[0])
    header = [" ".join(line) for line in lines if line[0] != "test"]
    script = "\n".join([*header, *("test " + " ".join(v) for v in test)]) + "\n"
    return (
        script,
        test,
        {"inputs": pin_order, "outputs": lamp_order, "state": q_order},
        len(previous),
    )


def _audit(world, layout, info, path):
    state = dict(zip(info["state_order"], map(int, info["final_q"]), strict=True))
    output = dict(
        zip(
            info["output_order"],
            map(int, info["final_q"][: info["width"]]),
            strict=True,
        )
    )
    # Override just the idle expectation on this copy. Never modify layout.json.
    result = anvil.audit(world, {**layout, "idle_state": state, "idle_outputs": output})
    dump(path, result)
    _require(
        result["status"] == "PASS",
        f"{path.stem} Anvil audit failed: {result.get('differences', [])[:3]}",
    )
    idle = result["idle"]
    _require(
        idle["registers"] == state and idle["outputs"] == output,
        "incorrect saved Q or DOUT",
    )
    _require(
        idle["inputs"] == dict.fromkeys(info["input_order"], 0)
        and idle["pending_ticks"] == 0,
        "saved SRAM is not quiescent",
    )
    return result["snapshot_sha256"]


def _status(path, count, q_bits):
    status = lab.read(path)
    _require(
        status["status"] == "PASS"
        and status["phase"] == "FINISHED"
        and status["errors"] == 0
        and status["total_vectors"] == count
        and status["vector"] == count - 1
        and status["q_bits"] == q_bits
        and status["reload"] is True
        and status["build_only"] is False
        and status["commands_placed"] == 0,
        f"not a completed reload trial at {path}",
    )
    return status


def _verify_evidence(stage, test):
    count = lab.verify_trace(stage, "retained")
    _require(count == len(test), "missing reload observations")
    _status(stage / "retained_status.json", count, len(test[0][2]))
    initial = _csv(stage / "retained_initial.csv")
    _require(len(initial) == 1, "missing initial Q before driving any pins")
    before = initial[0]
    _require(
        [before["inputs"], before["observed"], before["observed_q"]] == test[0]
        and before["status"] == "PASS"
        and before["clock"] == "0"
        and before["pending_ticks"] == "0",
        "nonzero state was not intact on first load",
    )
    samples = _csv(stage / "retained.csv")
    states = _csv(stage / "retained_states.csv")
    timing = _csv(stage / "retained_timing.csv")
    for i, (row, sample, duration, expected) in enumerate(
        zip(states, samples, timing, test, strict=True)
    ):
        _require(
            row["q_checked"] == "true"
            and row["vector"] == str(i)
            and row["clock"] == "0"
            and row["inputs"] == expected[0]
            and row["tick"] == sample["tick"] == duration["sample_tick"],
            f"missing or misaligned Q observation {i}",
        )
    events = _csv(stage / "retained_events.csv")
    _require(
        [r["detail"] for r in events if r["kind"] == "DRIVE"]
        == [a for a, _, _ in test],
        "incomplete drive event log",
    )
    for event in events:
        kind = event["kind"]
        _require(
            kind not in {"clock", "INSTALL", "FAIL"}
            and not re.fullmatch(r"Q[0-9]+", kind),
            f"unexpected {kind} transition at tick {event['tick']}",
        )
    return count


def _run(out, world, key, stage):
    info = lab.read(out / "memory.json")
    layout = lab.read(out / "layout.json")
    script, test, order, prior_count = _program(out, layout, info)
    prior = world.parent.parent
    _require(
        world.is_dir() and world.name == "chip" and world.parent.name == "saves",
        "expected lab/<take>/saves/chip",
    )
    _require(
        (prior / "test.txt").read_bytes() == (out / "test.txt").read_bytes(),
        "different prior test script",
    )
    _status(prior / "status.json", prior_count, len(info["final_q"]))
    initial = _csv(prior / "initial.csv")
    _require(
        len(initial) == 1
        and initial[0]["status"] == "PASS"
        and initial[0]["observed_q"] == "0" * len(info["final_q"])
        and initial[0]["inputs"] == test[0][0]
        and initial[0]["pending_ticks"] == "0",
        "prior write run did not start from the clean image",
    )
    previous = _csv(prior / "states.csv")
    _require(
        len(previous) == prior_count
        and previous[-1]["status"] == "PASS"
        and previous[-1]["q_checked"] == "true"
        and previous[-1]["clock"] == "0"
        and previous[-1]["observed_q"] == previous[-1]["expected_q"] == test[0][2]
        and previous[-1]["inputs"] == test[0][0],
        "prior run did not observe the expected final Q",
    )
    before = _audit(world, layout, info, stage / "before.json")
    settings = lab.read(out / "lab.json")
    settings.update(requireZero=False, failFast=True, buildOnly=False)
    dump(stage / "lab.json", settings)
    dump(stage / "probe-order.json", order)
    (stage / "test.txt").write_text(script, encoding="ascii")
    for filename in ["memory.json", "readback.csv", "place.mcfunction"]:
        shutil.copyfile(out / filename, stage / filename)
    for filename in ["test.txt", "states.csv", "status.json", "initial.csv"]:
        shutil.copyfile(prior / filename, stage / ("prior_" + filename))
    trial = lab.run_lab(stage, "retained_" + key, reload=world)
    reloaded = trial / "saves" / "chip"
    _require(reloaded.resolve() != world.resolve(), "reload must use a separate copy")
    for filename in [
        "samples.csv",
        "states.csv",
        "timing.csv",
        "initial.csv",
        "events.csv",
        "activity.csv",
        "status.json",
        "readback.txt",
    ]:
        target = "retained.csv" if filename == "samples.csv" else "retained_" + filename
        shutil.copyfile(trial / filename, stage / target)
    count = _verify_evidence(stage, test)
    after = _audit(reloaded, layout, info, stage / "after.json")
    return {
        "status": "PASS",
        "game": "Java 26.4",
        "depth": info["depth"],
        "width": info["width"],
        "readback": info["depth"],
        "vectors": count,
        "state_bits": len(info["final_q"]),
        "set_bits": info["final_q"].count("1"),
        "final_q": info["final_q"],
        "retained_words": info["retained_words"],
        "clock_edges": 0,
        "writes": 0,
        "before_sha256": before,
        "after_sha256": after,
        "identical_snapshots": before == after,
        "source_take": prior.name,
        "reload_take": trial.name,
        "evidence": stage.relative_to(out).as_posix(),
    }


def qualify(out: Path, tested_world: Path, key: str) -> dict:
    """Read back a previously written memory on a fresh, isolated Java trial.

    Expects the normal test to have finished at all-zero external pins and a
    nonzero signature. Raises on missing evidence, faults and incomplete runs.
    """
    _require(
        isinstance(key, str) and re.fullmatch("[a-zA-Z0-9_-]{1,64}", key),
        "invalid trial key",
    )
    out = Path(out).resolve()
    stage = out / "retention" / key
    stage.mkdir(parents=True, exist_ok=False)
    summary = stage.parent / "summary.json"
    dump(summary, {"status": "RUNNING", "key": key})
    try:
        result = _run(out, Path(tested_world).resolve(), key, stage)
    except Exception as error:
        dump(summary, {"status": "FAIL", "key": key, "reason": str(error)})
        raise
    dump(summary, result)
    return result
