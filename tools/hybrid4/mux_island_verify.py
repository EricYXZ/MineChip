"""Check the mux identities and expose the masking branches of the Hex proposal."""

from __future__ import annotations

from collections import Counter
from itertools import product

from .mesh_cut import require
from .mux_island import verify_choice


def _control(net, k):
    inverted = False
    while k in net.gates:
        g = net.gates[k]
        if len(g.args) != 1:
            break
        inverted ^= g.inv
        k, = g.args
    return k, inverted


def _prove(net, expr, target, checked):
    """Induct on a signed scalar root; alias polarity is checked at each edge."""
    if isinstance(expr, int):
        require(expr == target, "packed leaf has the wrong identity or polarity")
        return (), (target,), set()
    choice, low, high = expr
    require(choice.root == abs(target), "packed lane has the wrong root")
    if choice not in checked:
        verify_choice(net, choice)
        checked.add(choice)
    driver, swap = _control(net, choice.select)
    lo, hi = (choice.high, choice.low) if swap else (choice.low, choice.high)
    if target < 0:
        lo, hi = -lo, -hi
    sa, leaves_a, gates_a = _prove(net, low, lo, checked)
    sb, leaves_b, gates_b = _prove(net, high, hi, checked)
    return (driver, sa, sb), leaves_a + leaves_b, gates_a | gates_b | set(choice.gates)


def _selectors(shape):
    if shape:
        yield shape[0]
        yield from _selectors(shape[1])
        yield from _selectors(shape[2])


def prove(net, island, checked=None, uses=None):
    """Verify the four outputs, all DAC bits and preserved external consumers."""
    if checked is None:
        checked = set()
    if uses is None:
        uses = net.uses()
    require(len(island.words) == len(set(island.roots)) == len(island.roots) == 4,
            "incomplete physical nibble")
    shapes, channels, interior = [], [], set()
    for expr, root in zip(island.words, island.roots, strict=True):
        shape, inputs, gates = _prove(net, expr, root, checked)
        shapes.append(shape)
        channels.append(inputs)
        interior.update(gates)
    require(len(set(shapes)) == 1 and bool(shapes[0]), "different selector identity or nesting")
    require(tuple(_selectors(shapes[0])) == island.controls and len(island.controls) == island.operations,
            "missing selector or mask in packed proof")
    require(tuple(zip(*channels, strict=True)) == island.operands, "misordered DAC operands")
    removed, kept = set(island.removed), set(island.retained)
    require(interior == set(island.gates) == removed | kept and removed.isdisjoint(kept)
            and set(island.roots) <= removed, "misreported shared consumer")
    inputs = {abs(p) for q in channels for p in q} | set(island.controls)
    require(removed.isdisjoint(inputs), "consumed a required input or control")
    for n in removed - set(island.roots):
        require(n not in net.ports and removed.issuperset(uses[n]), "unmasked side consumer")
    return shapes[0]


def branches(a, b, select):
    """Two isolated side-subtractors followed by a max-strength collector."""
    require(0 <= a <= 15 and 0 <= b <= 15 and select in (0, 1), "invalid strength")
    left = max(0, a - 15 * select)
    right = max(0, b - 15 * (1 - select))
    return left, right, max(left, right)


def check_masks():
    """The hidden-branch mutant deliberately leaves the output correct."""
    checks = Counter()
    witness = None
    for a, b, s in product(range(16), range(16), (0, 1)):
        left, right, value = branches(a, b, s)
        require((left, right, value) == ((0, b, b) if s else (a, 0, a)),
                "incorrect masked output level")
        checks["assignments"] += 1
        checks["terminal_bits"] += 4
        checks["internal_mask_bits"] += 8
        # One unit of feed-through when the off arm receives full strength.
        leak = max(0, a - 14 * s)
        if leak != left and max(leak, right) == value:
            checks["hidden_mutations"] += 1
            if witness is None:
                witness = dict(a=a, b=b, select=s, value=value,
                               expected_left=left, observed_left=leak)
    require(witness is not None and checks["assignments"] == 512, "mask negative control escaped")
    return dict(checks, witness=witness)


def network(words):
    """Count common ordered words and identical packed decisions only once."""
    leaves = set()
    nodes = {}
    controls = Counter()
    masks = set()

    def visit(shape, input_words):
        if not shape:
            data = next(input_words)
            leaves.add(data)
            return ("input", data)
        term, first, last = shape
        key = (term, visit(first, input_words), visit(last, input_words))
        masks.add((term, 0, key[1]))
        masks.add((term, 1, key[2]))
        if key not in nodes:
            nodes[key] = len(nodes)
            controls[term] += 1
        return "mux", nodes[key]

    for shape, operands in words:
        stream = iter(operands)
        visit(shape, stream)
        require(next(stream, None) is None, "unused packed input")
    return dict(dac=len(leaves), adc=len(words), mux=len(nodes), minimum_masks=len(masks),
                signed_bits=len({k for q in leaves for k in q if k < 0}),
                controls=sorted(controls.items()))
