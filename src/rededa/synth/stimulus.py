"""Deterministic, name-independent workloads for synchronous circuits."""

from __future__ import annotations


def reset_indices(width, initial, step):
    """Probe one-hot controls with two data backgrounds and opposite old words.

    This is a stimulus heuristic only. The asserted cofactor must keep the
    initial word and clear a nonempty subset of old ones. Retention of the
    remaining bits is permitted. Disabled and asserted updates must differ.
    """
    if not initial or not width:
        return
    for index in range(width):
        if "1" in initial:
            continue
        useful = cleared = False
        for fill in ("0", "1"):
            low = fill * index + "0" + fill * (width - index - 1)
            high = fill * index + "1" + fill * (width - index - 1)
            for q in ("0" * len(initial), "1" * len(initial)):
                # Reset can intentionally retain a bank. With Q at its
                # initial value all state must be invariant. From the
                # opposite word at least one bit must actually be cleared.
                after = step(high, q)[1]
                if q == initial and after != q:
                    break
                useful |= after != step(low, q)[1]
                cleared |= after.count("1") < q.count("1")
            else:
                continue
            break
        else:
            if useful and cleared:
                yield index


def active_word(c):
    """Prefer an input word that exercises state changes over repeated captures.

    Zero is the neutral choice at a mixed-memory boundary where these gates
    alone do not describe the entire machine. Ties use declaration order.
    """
    size = len(c.inputs)
    zero = "0" * size
    if not size or not getattr(c, "gates", None) or getattr(c, "program", None):
        return zero
    if getattr(c, "read_pins", None) or not c.state:
        return zero
    presets = getattr(c, "initial_state", {})
    ports = [(node, c.next[k]) for k, node in c.state.items()]
    enables = getattr(c, "write_enable", {})

    def score(bits):
        values = {v: presets.get(k, 0) for k, v in c.state.items()}
        values.update(zip(c.inputs.values(), map(int, bits), strict=True))
        values.update((v, int(x)) for x, v in c.ties.items())
        changes = 0
        for _ in range(4):
            for node, gate in c.gates.items():
                values[node] = int(all(values[x] for x in gate.args)) ^ int(gate.inv)
            update = {q: values[d] for k, (q, d) in zip(c.state, ports, strict=True)
                      if k not in enables or values[enables[k]]}
            changes += sum(values[q] != v for q, v in update.items())
            values.update(update)
        return changes

    probes = [zero, *("0" * i + "1" + "0" * (size - i - 1) for i in range(min(size, 16)))]
    return max(probes, key=score)
