"""Audit joint WE/CLK release on the unmodified two-read Weave 3 memory.

The positive-edge pulse and every storage contact come from the physical
array extractor. This additional GT run checks the five-phase stimulus.
It has no effect on the RedProof graph, its certificate or Java scores.
"""

from __future__ import annotations

from hashlib import sha256
import json

from rededa.verify import preview
from rededa.verify.ticks import Network
from tools.weave3_micro.meter import require

from . import binary_mem

GROUP = 5
CAPTURE = 3


def _oracle(board, rows):
    """Decode only the actual pins. Independently reject a corrupted workload."""
    w = board.width
    words = [0] * board.depth
    held = "0" * (2 * w)
    expected = []
    for start in range(0, len(rows), GROUP):
        drive = rows[start].drive
        require(len(drive) == w + 15 and set(drive) <= {"0", "1"}, "bad register file pins")
        pins, enable = drive[:-3], drive[-3]
        data = int(pins[:w][::-1], 2)
        wa, a, b = (int(pins[k : k + 4][::-1], 2) for k in range(w, len(pins), 4))
        controls = (enable + "00", enable + "10", "000", "001", "000")
        for phase, ctrl in enumerate(controls):
            i = start + phase
            row = rows[i]
            require(row.drive == pins + ctrl, f"invalid joint release or changed pins at {i}")
            if phase == 1 and enable == "1":
                words[wa] = data
            if phase == CAPTURE:
                held = "".join(f"{words[j]:0{w}b}"[::-1] for j in (a, b))
            require(tuple(words) == row.words and held == row.held, f"wrong phase oracle at {i}")
            packed = sum(value << (w * j) for j, value in enumerate(words))
            expected.append(packed | (int(held[::-1], 2) << (board.depth * w)))
    return expected


class _Audit:
    pulse_nodes = frozenset()

    def __init__(self, rows, expected, storage, lamps, slot):
        self.rows, self.expected, self.slot = rows, expected, slot
        self.q_count = len(storage)
        self.index = {p: i for i, p in enumerate((*storage, *lamps))}
        require(len(self.index) == len(storage) + len(lamps), "aliased storage or lamp")
        self.size = (len(self.index) + 7) // 8
        self.cursor = self.value = 0
        self.last = [0] * len(rows)
        self.output = [0] * len(rows)
        self.state = sha256()
        self.edges = []

    def finish(self, stop):
        # Include unchanged phases and transactions that do not touch a lamp.
        for i in range(self.cursor, stop):
            require(self.value == self.expected[i], f"missing Q or lamp edge at phase {i}")
            self.state.update(self.rows[i].drive.encode("ascii"))
            self.state.update(self.value.to_bytes(self.size, "little"))
        self.cursor = stop

    def changed_at(self, net, p, value):
        i, dt = divmod(net.now - 1, self.slot)
        self.last[i] = max(self.last[i], dt)
        pin = self.index.get(p)
        if pin is None:
            return
        self.finish(i)
        lamp = pin >= self.q_count
        bit = int(bool(value))
        require(
            i % GROUP == (CAPTURE if lamp else 1)
            and (self.expected[i] >> pin) & 1 == bit
            and (self.value >> pin) & 1 != bit,
            f"extra or misaligned {'lamp' if lamp else 'Q'} edge at phase {i}, pin {pin}",
        )
        self.value ^= 1 << pin
        self.edges.append((i, dt, pin, bit))
        if lamp:
            self.output[i] = max(self.output[i], dt if bit else dt - 4)


def verify(board, rows, warmup=32, sentinel=1):
    """Check all Q and lamp edges, scoring only the interior transactions.

    The state digest covers every phase, in order, as ASCII input pins followed
    by little-endian packed Q (row-major) and lamp (port-major) bits. The edge
    digest orders simultaneous changes by pin, independent of scheduler tie order.
    """
    rows = tuple(rows)
    lo, hi = GROUP * warmup, len(rows) - GROUP * sentinel
    require(board.depth == 16 and board.reads == 2, "expected a 16-word dual-read array")
    require(0 <= lo < hi <= len(rows) and not len(rows) % GROUP, "bad five-phase interval")
    expected = _oracle(board, rows)
    e, phy, levels = binary_mem._levels(board)
    storage = tuple(e.qpins)
    require(len(storage) == board.depth * board.width, "missing physical storage")
    initial = levels("0" * len(board.inputs), "0" * len(board.outputs), (0,) * board.depth)
    require(not any(initial[p] for p in (*storage, *board.outputs)), "nonzero initial state")
    delay = phy.stats["delay_rt"]
    slot = 2 * delay + 64
    audit = _Audit(rows, expected, storage, board.outputs, slot)

    def drives():
        previous = "0" * len(board.inputs)
        for i, row in enumerate(rows):
            for p, old, new in zip(board.inputs, previous, row.drive, strict=True):
                if old != new:
                    yield 1 + i * slot, p, 15 * int(new)
            previous = row.drive

    network = Network(preview.devices_for(e, initial), monitor=audit, event_limit=10_000_000)
    result = network.run(drives(), slot * len(rows))
    require(
        not result["pending"] and not result["warning_counts"] and max(audit.last) + 14 < slot,
        "unsettled dual-read array",
    )
    audit.finish(len(rows))
    durations = [max(16, dt + 14) + 1 for dt in audit.last]
    active = durations[lo:hi]
    count = len(active) // GROUP
    path = [
        sum(durations[i - CAPTURE : i]) + audit.output[i] for i in range(lo, hi) if audit.output[i]
    ]
    word_edges = sum(pin < audit.q_count for _, _, pin, _ in audit.edges)
    return dict(
        format="minechip/hybrid4-binary-joint-1",
        source="offline GT model",
        status="PASS",
        cycles=count,
        phases=len(rows),
        warmup=warmup,
        sentinel=sentinel,
        storage_bits=len(storage),
        lamps=len(board.outputs),
        word_edges=word_edges,
        lamp_edges=len(audit.edges) - word_edges,
        missing_edges=0,
        extra_word_edges=0,
        extra_output_edges=0,
        state_sha256=audit.state.hexdigest(),
        edges_sha256=sha256(
            json.dumps(sorted(audit.edges), separators=(",", ":")).encode()
        ).hexdigest(),
        delay_rt=delay,
        capture_rt=max(audit.output[lo:hi]) / 2,
        max_from_setup_rt=max(path, default=0) / 2,
        mean_ticks=sum(active) / count,
        mean_phase_ticks=[sum(active[i::GROUP]) / count for i in range(GROUP)],
        peak_ticks=max(sum(active[i : i + GROUP]) for i in range(0, len(active), GROUP)),
    )
