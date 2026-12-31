"""Find signed word cuts and price their electrical boundaries.

Node numbers in this module are the native signed DAG literals. Neither
the textual spelling of a signal nor the installed contents of a table
participate in the decision. The proposal never changes the reference RTL.
"""

from __future__ import annotations

from collections import defaultdict

from . import storage_cut


# Measurements on two groups of eight nibbles, over every directed voltage
# transition. The whole-board ROM comparison already includes one conversion
# at its output. Price any *additional* crossing separately, without claiming
# an amortization credit on a short link. See the qualification report.
TRANSFERS = 865
LANES = 16
DAC_CALLS = 736352 / (TRANSFERS * LANES)
ADC_CALLS = 2780924 / (TRANSFERS * LANES)
DAC_RT, ADC_RT = 7, 26
ROM_CALLS = (17046.75, 13604.1875)
ROM_BLOCKS = (11658, 4536)
ROM_LATENCY = (157.5, 99.5)


def _words(g):
    """Group D cones by one common signed hold condition and common data."""
    writes = defaultdict(list)
    for name, q in g.state_bits.items():
        arms = [(en, data) for en, data, old in storage_cut._mux(g, g.next_bits[name]) if old == q]
        if len(arms) == 1:
            en, data = arms[0]
            writes[en].append((q, data))
    banks = defaultdict(list)
    for pins in writes.values():
        if len(pins) >= 4:
            banks[tuple(d for _, d in pins)].append(tuple(q for q, _ in pins))
    return tuple((len(data), tuple(rows)) for data, rows in banks.items())


def _muxes(g):
    """Recognize common-select reductions in either polarity."""
    groups = defaultdict(list)
    for key, (op, args) in g.nodes.items():
        if op == "OR" and len(args) == 2:
            choices = {abs(en) for en, _, _ in storage_cut._mux(g, key)}
            if len(choices) == 1:
                groups[next(iter(choices))].append(key)
    return tuple(group for group in groups.values() if len(group) >= 4)


def _carry_runs(g):
    """Follow actual generate/propagate pairs and their XOR sum consumers."""
    pairs = {tuple(sorted(args)): n for n, (op, args) in g.nodes.items()
             if op == "XOR" and len(args) == 2}
    stages = {}
    for out, (op, args) in g.nodes.items():
        if op != "OR" or len(args) != 2 or max(args) >= 0:
            continue
        left, right = (g.nodes[-v] for v in args)
        if any(t != "OR" or len(a) != 2 for t, a in (left, right)):
            continue
        for gen, prop in ((left[1], right[1]), (right[1], left[1])):
            pair = tuple(sorted(-v for v in gen))
            p = pairs.get(pair)
            if p and -p in prop:
                carry = -prop[1 - prop.index(-p)]
                if tuple(sorted((p, carry))) in pairs:
                    stages[out] = carry
    tails = sorted(stages.keys() - set(stages.values()))
    runs = []
    for out in tails:
        length = 0
        while out in stages:
            out = stages[out]
            length += 1
        # A half adder at the LSB or the final discarded carry can
        # terminate this chain. Only count verified full-adder stages.
        if length >= 4:
            runs.append(length)
    return runs


def costs(width, depth, *, dac=0, adc=0):
    """Conservative per-lane savings for an independently addressed read.

    Scale storage by actual depth. Charge a complete return ADC at short
    depths and all additional conversions. The measured lower boundary is
    one sixteen-word bank. Do not extrapolate to smaller tables.
    """
    lanes = width // 4
    scale = lanes * depth / (8 * 16)
    extra = dac * DAC_CALLS + adc * ADC_CALLS
    calls = (ROM_CALLS[0] - ROM_CALLS[1]) * scale - extra
    latency = ROM_LATENCY[0] - ROM_LATENCY[1] - (DAC_RT if dac else 0) - (ADC_RT if adc else 0)
    saved = (ROM_BLOCKS[0] - ROM_BLOCKS[1]) * scale
    return dict(lanes=lanes, tail=width % 4, depth=depth, extra_dac=dac, extra_adc=adc,
                model_saved_calls=round(calls, 5), model_saved_blocks=round(saved, 5),
                model_saved_rt=latency, eligible=bool(lanes and depth >= 16 and
                calls > 0 and saved > 0 and latency > 0))


def partition(g):
    """Return a name-independent partition and the measured reasons for cuts.

    Separate one-bit Q contacts are mandatory where the reference exposes
    independent arbitrary initial state at every bit. Such banks cannot be
    merged by simply replacing a row of Q contacts by a voltage sample.
    """
    words = _words(g)
    muxes = _muxes(g)
    runs = _carry_runs(g)
    result = dict(format="minechip/hybrid-domains-2",
                  conversion=dict(dac_rt=DAC_RT, adc_rt=ADC_RT,
                                  dac_calls=round(DAC_CALLS, 6), adc_calls=round(ADC_CALLS, 6)),
                  state=[dict(width=w, depth=len(rows), domain="binary",
                              reason="independent-q-contacts") for w, rows in words],
                  selectors=[dict(width=len(bits), domain="binary",
                                  reason="local-bitwise-fanout") for bits in muxes],
                  carries=[dict(width=n, domain="binary", reason="bitwise-operands") for n in runs],
                  mode="binary")
    socket = getattr(g, "program_rom", {}) or {}
    if socket.get("direct") and socket.get("socket"):
        width = len(socket["data"])
        depth = 1 << len(socket["address"])
        # The source is already multi-level storage, with no inbound DAC.
        # One additional ADC cost per nibble covers the in-grid receiver,
        # conservatively overcharging the standalone measured read port.
        budget = costs(width, depth, adc=width // 4)
        result["read_port"] = budget
        if budget["eligible"]:
            result["mode"] = "mixed"
            result["read_port"]["strength_groups"] = [
                list(range(i, i + 4)) for i in range(0, width - 3, 4)]
    return result
