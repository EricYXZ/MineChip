"""Cross-check an elaborated RTL graph before placement or specialization.

The reference interpreter reads the sources independently. The signed graph
supplies only the implementation and the names of its state cut. No reset,
initial value, or reachability restriction is imposed on the proof.

Evidence binds the decoded equations and signed graph. Source packaging,
block extraction and timing checks belong to the later physical flow.
"""

from __future__ import annotations

from .. import formal, gold, redproof, reference_rtl_native
from ..frontend.rtl import Graph


def as_physical(graph: Graph) -> dict:
    """Copy a signed RTL graph into the primitive DAG format used by RedProof.

    Both current state and data are IN leaves in an RTL graph. Port maps
    identify their role and name. Keep the original IDs and signed literals
    at outputs, at D endpoints and in every gate's fan-in.
    """
    if graph.nodes.get(1) != ("TRUE", ()):
        raise ValueError("expected signed RTL literal 1 to be the true constant")
    state = dict(graph.state_bits)
    sources = set(state.values())
    nodes = {}
    for key, (op, args) in graph.nodes.items():
        if op == "IN":
            nodes[key] = ("STATE" if key in sources else "IN", [])
        else:
            nodes[key] = (op, list(args))
    model = {
        "inputs": dict(graph.inputs),
        "outputs": dict(graph.outputs),
        "clock": graph.clock,
        "state": state,
        "next": dict(graph.next_bits),
        "nodes": nodes,
    }
    if getattr(graph, "initial_state", None):
        model["initial_state"] = dict(graph.initial_state)
    # Reject unbound/aliased leaves and incomplete state cuts even when
    # this adapter is used separately from prove().
    formal._read_graph(model)
    return model


def prove(files, top, graph: Graph, out, *, defines=(), timeout_ms=120000, replay=False) -> dict:
    """Check every output and D against freshly interpreted native RTL.

    Only status PROVED establishes equivalence. A difference yields a
    COUNTEREXAMPLE and an inconclusive solver yields UNKNOWN. Input errors
    and invalid replay evidence raise an exception. Replay never searches
    for a replacement proof. The budget applies to the RedProof invocation.
    """
    if type(timeout_ms) is not int or timeout_ms <= 0:
        raise ValueError("expected a positive integer RedProof time budget")
    physical = as_physical(graph)
    module = reference_rtl_native.compile_module(files, top, defines=defines)
    reference = gold.decode(module, physical["state"], tool=gold.SELF_REFERENCE)
    del module
    if replay:
        return redproof.replay(reference, physical, out, top=top, timeout_ms=timeout_ms)
    return redproof.prove(reference, physical, out, top=top, timeout_ms=timeout_ms, lemmas=True)
