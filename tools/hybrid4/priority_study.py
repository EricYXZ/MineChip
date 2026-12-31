"""Price isolated posted drops from topology before reserving the write deck.

At most a bounded number of additional sources get protected elbow space.
The existing wall solver must still accept all supports. A failed post keeps
the ordinary observer chain, whose full delay enters physical timing.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from unittest.mock import patch

from rededa.pnr import toggle_copy


def choose(c, baseline, count):
    if type(count) is not int or count < 0:
        raise ValueError("invalid reserved return allowance")
    if not count or not getattr(c, "partition", None):
        return baseline
    # Reachability bitsets give each physical bank input unit weight once,
    # regardless of reconvergence or duplicated plan identifiers.
    ingress = c.ingress
    reaches = Counter()
    duration = Counter()
    fanout = Counter()
    for i, n in enumerate(ingress.outputs.values()):
        reaches[n] |= 1 << i
    for n, gate in reversed(ingress.gates.items()):
        for q in gate.args:
            reaches[q] |= reaches[n]
            duration[q] = max(duration[q], duration[n] + 2 + int(gate.inv))
            fanout[q] += 1
    tiers = {g["name"]: g["height"] for g in c.cluster_report["groups"]}
    fixed = set((getattr(c, "program", None) or {}).get("address", ()))
    order = {key: i for i, key in enumerate(c.state)}
    proposals = []
    for key, n in ingress.inputs.items():
        if key in baseline or key not in order or key in fixed or not reaches[n]:
            continue
        z = tiers[c.clusters[key]]
        price = (4*z + 4*duration[n] + 2*min(fanout[n], 12)
                 + min(reaches[n].bit_count(), 16))
        proposals.append((-price, order[key], key))
    proposals.sort(key=lambda item: item[:2])
    return set(baseline) | {name for _, _, name in proposals[:count]}


@contextmanager
def reserve(count):
    original = toggle_copy.read_launches
    memo = {}

    def protected(c):
        if id(c) not in memo:
            memo[id(c)] = (c, choose(c, original(c), count))
        return set(memo[id(c)][1])

    with patch.object(toggle_copy, "read_launches", protected):
        yield
