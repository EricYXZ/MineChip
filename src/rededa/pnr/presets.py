"""Construct the two persistent copies of an explicitly initialized Q.

The locked slave stores the transmitted bit. A copper bulb holds the same
bit at the receive end. Setting just one would invert every later transition.
"""

from .. import anvil, lvs


def apply(chip, initial):
    bank = chip.registers
    if set(initial) - bank.keys() or not bank:
        raise ValueError("preset register missing from physical layout")
    chip.initial_state = dict(initial)
    chip.idle_state = {name: initial.get(name, 0) for name in bank}
    receivers = {
        e["destination"]: e["receiver"] for e in chip.events if e["kind"] in ("column", "wall")
    }
    for name, reg in bank.items():
        if not chip.idle_state[name]:
            continue
        for position, fields in (
            (reg["slave"], dict(powered="true", locked="true")),
            (receivers[reg.get("feedback", reg["q"])], dict(lit="true", powered="false")),
        ):
            kind, attrs = anvil._parse(chip.blocks[position])
            chip.blocks[position] = anvil._state(kind, {**attrs, **fields})
    return lvs.extract(vars(chip), chip.blocks)


def prime_inputs(chip):
    """A perimeter D repeater is installed only after the clock has settled.

    A constant-high rear conductor then has no edge left to schedule the
    new diode. Seed that diode from the actual initial combinational cone.
    Never drive a state output or assume an eventual test vector here.
    """
    from ..verify.levels import settled

    e = lvs.Extractor(vars(chip), chip.blocks)
    physical = e.extract()
    levels = settled(e, {}, getattr(chip, "idle_state", {}))
    for reg in chip.registers.values():
        x, y, z = reg["d"]
        p = x - 1, y, z
        e.require(p, "repeater")
        if levels[p]:
            kind, props = anvil._parse(chip.blocks[p])
            chip.blocks[p] = anvil._state(kind, {**props, "powered": "true"})
    return physical
