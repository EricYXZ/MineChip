"""Drive the built peripheral templates through their extracted, named contacts."""

import json
from pathlib import Path

import pytest

from minechip.circuit_sim import Circuit
from rededa import native_hdl, weave

ROOT = Path(__file__).resolve().parents[1] / "examples/peripherals"


def board(tmp_path, name, **parameters):
    out = tmp_path / name
    result = weave.build(
        ROOT / (name + ".sv"),
        out=out,
        parameters=parameters,
        display=False,
        physical={"effort": "fast"},
    )
    assert result["closure"]["status"] == "LAYOUT_PROVED"
    assert result["report"]["formal"]["proof_engine"] == "redproof-native"
    return Circuit.load(out)


def bus(name, n, width):
    return {f"{name}[{k}]": (n >> k) & 1 for k in range(width)}


def test_display_exhausts_decimal_and_blanking(tmp_path):
    circuit = board(tmp_path, "seven_segment")
    for number, pattern in enumerate([63, 6, 91, 79, 102, 109, 125, 7, 127, 111] + [0] * 6):
        assert circuit.evaluate(bus("digit", number, 4))["outputs"] == bus("segments", pattern, 7)


@pytest.mark.parametrize("samples", [2, 3, 5])
def test_bouncing_input_and_single_notification(tmp_path, samples):
    circuit = board(tmp_path, "button_debounce", SAMPLES=samples)
    q = circuit.evaluate({"reset": 1}, steps=1)["state"]
    down, streak = 0, 0
    for signal in [1, 0, 1, 0] + [1] * (samples + 3) + [0, 1] + [0] * samples + [1] * samples:
        row = circuit.evaluate({"button": signal}, state=q, steps=1)
        q = row["state"]
        streak = streak + 1 if signal != down else 0
        pulse = 0
        if streak >= samples:
            down = signal
            pulse = down
            streak = 0
        assert row["outputs"] == {"down": down, "pressed": pulse}
    assert circuit.evaluate({"reset": 1, "button": 1}, state=q, steps=1)["outputs"] == {
        "down": 0,
        "pressed": 0,
    }


@pytest.mark.parametrize("divisor,width", [(1, 1), (5, 3), (8, 3)])
def test_divider_freezes_when_disabled_and_allows_exact_modulus(tmp_path, divisor, width):
    circuit = board(tmp_path, "tick_divider", DIVISOR=divisor, WIDTH=width)
    q = None
    count = 0
    for i in range(48):
        enable = int(i % 7 not in (0, 1))
        reset = int(i == 17)
        row = circuit.evaluate({"enable": enable, "reset": reset}, state=q, steps=1)
        q = row["state"]
        count = 0 if reset else count + enable
        assert row["outputs"] == {"tick": int(enable and not reset and count % divisor == 0)}


def test_parameter_guards(tmp_path):
    for name, config in [
        ("tick_divider", {"WIDTH": 2, "DIVISOR": 5}),
        ("button_debounce", {"SAMPLES": 1}),
    ]:
        with pytest.raises(ValueError):
            native_hdl.elaborate(ROOT / (name + ".sv"), name, parameters=config)


def test_uart_idle_start_8n1_and_back_to_back_bytes(tmp_path):
    circuit = board(tmp_path, "uart_tx")
    seed = circuit.evaluate()
    assert seed["outputs"] == {"tx": 1, "ready": 1}
    q = seed["state"]
    for byte in (0xA6, 0, 255, 0x55):
        for j, bit in enumerate([0, *[(byte >> i) & 1 for i in range(8)], 1]):
            # Changing the input while busy cannot alter the current frame.
            data = byte if j == 0 else byte ^ 255
            step = circuit.evaluate({"valid": 1, **bus("data", data, 8)}, state=q, steps=1)
            q = step["state"]
            assert step["outputs"] == {"tx": bit, "ready": 0}
        step = circuit.evaluate(state=q, steps=1)
        q = step["state"]
        assert step["outputs"] == {"tx": 1, "ready": 1}


def test_frame_buffer_has_independent_read_and_write_ports(tmp_path):
    circuit = board(tmp_path, "pixel_buffer")
    layout = json.loads((tmp_path / "pixel_buffer/layout.json").read_bytes())
    assert layout["instances"][0]["kind"] == "sram_1r1w"
    q = None
    frame = [0] * 16

    def port(prefix, n):
        return {**bus(prefix + "_x", n % 4, 2), **bus(prefix + "_y", n // 4, 2)}

    for n in range(16):
        color = (n + 1) % 4
        read = (n + 15) % 16
        step = circuit.evaluate(
            {**port("draw", n), **port("scan", read), **bus("color", color, 2), "we": 1},
            state=q,
            steps=1,
        )
        assert step["outputs"] == bus("pixel", frame[read], 2)
        q = step["state"]
        frame[n] = color
        assert circuit.evaluate(port("scan", n), state=q)["outputs"] == bus("pixel", color, 2)
    for n in range(16):
        step = circuit.evaluate({**port("scan", n), **port("draw", n), "we": 0}, state=q, steps=1)
        assert step["state"] == q and step["outputs"] == bus("pixel", frame[n], 2)
