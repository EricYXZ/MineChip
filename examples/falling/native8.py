"""Observe a SERV board with the independent, pure-Python RTL interpreter.

Only the external switch sequence is a stimulus. No instruction decoder,
timing table, expected image or register trajectory enters this observer.
"""

from __future__ import annotations

from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from rededa import gold, reference_rtl_native


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _instrument(sources, top, width, graph):
    """Append one read-only port on a private copy; keep every original driver.

    The board itself observes only six bits of PC and twelve bits of store
    data. Probing the unmodified trimmed graph would lose the other bits.
    """
    fields = {
        "i_ack": 1,
        "pc": 32,
        "instruction": 32,
        "x1": 32,
        "wr_en": 1,
        "rst": 1,
        "rd": 5,
        "wr_bit": width,
        "d_ack": 1,
        "commit": 1,
        "db_addr": 32,
        "db_data": 32,
        "byte_en": 4,
    }
    source = sources[-1].read_text(encoding="utf8")
    declaration = "output reg [127:0] led"
    _require(
        source.count(declaration) == source.count("endmodule") == 1,
        "unexpected twin-well probe attachment",
    )
    size = sum(fields.values())
    source = source.replace(declaration, f"{declaration}, output wire [{size - 1}:0] observer")
    wires = ",".join(reversed(fields))
    source = source.replace("endmodule", f"assign observer = {{{wires}}};\nendmodule")
    with TemporaryDirectory(prefix="minechip-passive-") as folder:
        probe = Path(folder) / sources[-1].name
        probe.write_text(source, encoding="utf8")
        module = reference_rtl_native.compile_module(
            [*sources[:-1], probe], top, parameters={"W": width}
        )
    # decode maps named DFFs bijectively and orders combinational equations.
    ref = gold.decode(module, graph.state_bits, tool=gold.SELF_ENGINE)
    _require(
        ref.clock == graph.clock == "clk"
        and list(ref.inputs) == list(graph.inputs)
        and list(ref.state) == list(graph.state_bits),
        "native observer and original design disagree on clock, switches or Q",
    )
    taps = {}
    offset = 0
    for name, count in fields.items():
        taps[name] = [ref.outputs[f"observer[{offset + i}]"] for i in range(count)]
        offset += count
    _require(
        len(ref.outputs) == size + 128
        and len(graph.outputs) == 128
        and all(ref.outputs[k] == ref.state[k] for k in graph.outputs),
        "expected 128 direct LED register outputs",
    )
    return ref, taps


# The reference compiler proves guarded X/Z literals unreachable. Keep them
# unknown in the interpreter anyway, and reject unknown active probe or D bits.
_X = 2


def _settle(gates, values):
    for dest, op, args in gates:
        a = values[args[0]]
        if op == "NOT":
            values[dest] = _X if a == _X else 1 - a
            continue
        b = values[args[1]]
        if op == "MUX":
            select = values[args[2]]
            value = a if select == 0 or a == b else b if select == 1 else _X
        elif op == "AND":
            value = 0 if a == 0 or b == 0 else _X if a == _X or b == _X else 1
        elif op == "OR":
            value = 1 if a == 1 or b == 1 else _X if a == _X or b == _X else 0
        elif op == "XOR":
            value = _X if a == _X or b == _X else a ^ b
        else:
            raise ValueError(f"unsupported native RTL operation {op}")
        values[dest] = value


def observe(sources, top, width, graph, switches):
    """Sample bus activity before each rise and all Q and LEDs on both sides."""
    ref, taps = _instrument(sources, top, width, graph)
    values = {"0": 0, "1": 1, "x": _X, "z": _X}
    q = list(ref.state.values())
    d = list(ref.next_state.values())
    leds = [ref.outputs[name] for name in graph.outputs]
    values.update(dict.fromkeys(q, 0))
    log = StringIO()

    def read(name):
        result = 0
        for i, pin in enumerate(taps[name]):
            value = values[pin]
            _require(value != _X, f"unknown {name} at edge {edge}")
            result |= value << i
        return result

    def packed(pins):
        return "".join("01"[values[pin]] for pin in reversed(pins))

    for edge, switches_at_edge in enumerate(switches):
        _require(0 <= switches_at_edge < 256, "switch vector must be 8 bits")
        for i, pin in enumerate(ref.inputs.values()):
            values[pin] = (switches_at_edge >> i) & 1
        _settle(ref.gates, values)
        if read("i_ack"):
            log.write(f"FETCH {edge} {read('pc'):08x} {read('instruction'):08x} {read('x1'):08x}\n")
        if read("wr_en") and not read("rst"):
            log.write(f"RF {edge} {read('rd'):02x} {read('wr_bit'):x}\n")
        if read("d_ack"):
            _require(read("commit"), f"invalid native MMIO transaction at edge {edge}")
            log.write(
                f"STORE {edge} {read('db_addr'):08x} {read('db_data'):08x} {read('byte_en'):x}\n"
            )
        prior_led, prior_q = packed(leds), packed(q)
        # Capture all D first, then update Q together. Each LED is itself Q.
        after = [values[pin] for pin in d]
        _require(_X not in after, f"unknown native next state at edge {edge}")
        values.update(zip(q, after, strict=True))
        log.write(
            f"EDGE {edge} {switches_at_edge:08b} {prior_led} {packed(leds)} {prior_q} {packed(q)}\n"
        )
    log.write(f"DONE {len(switches)}\n")
    return log.getvalue()
