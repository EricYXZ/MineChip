"""Read-only, settled-level simulation of an extracted MineChip block circuit.

Each request is independent. A state string follows physical.json's named Q
order and belongs to exactly one graph. All D inputs are sampled together
before observing the new lamp levels. No game, RTL interpreter or save is used.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from rededa import formal, redproof


def _bits(word: str, width: int, label: str) -> str:
    if not isinstance(word, str) or len(word) != width or set(word) - {"0", "1"}:
        raise ValueError(f"{label}必须是 {width} 位的 0/1 序列。")
    return word


def _check_file(path: Path, expected: str | None) -> None:
    if not path.is_file():
        raise ValueError(f"缺少 {path.name}，请重新编译工程。")
    with path.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != expected:
            raise ValueError(f"{path.name} 与工程记录不符，请重新编译后再仿真。")


@dataclass
class Circuit:
    graph: formal.Extracted
    design: str
    contacts: dict
    bound: bool
    directory: Path
    positions: dict

    @classmethod
    def load(cls, directory: Path | str) -> Circuit:
        folder = Path(directory)
        source = folder / "physical.json"
        if not source.is_file():
            raise ValueError("缺少 physical.json。请打开由 RTL 编译、已提取物理网表的红石工程。")
        raw = source.read_bytes()
        design = hashlib.sha256(raw).hexdigest()
        signoff = folder / "signoff.json"
        closure = folder / "closure.json"
        board = False
        if closure.is_file():
            receipt = redproof._read(closure)
            if not isinstance(receipt, dict):
                raise ValueError("无效的工程记录 closure.json。")
            if receipt.get("format") in ("minechip/event-board-1", "minechip/hex-board-1"):
                raise ValueError("请用 minechip simulate 的输入序列驱动独立时钟或信号强度板。")
            if receipt.get("format") == "minechip/logic-link-1":
                files = receipt.get("files", {})
                _check_file(source, files.get("physical.json"))
                _check_file(folder / "layout.json", files.get("layout.json"))
                board = True
            if "signoff_sha256" in receipt:
                _check_file(signoff, receipt["signoff_sha256"])
        bound = signoff.is_file()
        if bound:
            record = redproof._read(signoff)
            bindings = record.get("bindings") if isinstance(record, dict) else None
            if not isinstance(bindings, dict) or bindings.get("physical.json") != design:
                raise ValueError("physical.json 与工程记录不符，请重新编译后再仿真。")
            _check_file(folder / "layout.json", bindings.get("layout.json"))
            if "pin-map.json" in bindings:
                _check_file(folder / "pin-map.json", bindings["pin-map.json"])
        data = redproof._read(raw)
        del raw
        if not isinstance(data, dict):
            raise ValueError("physical.json 必须包含提取的物理网表。")
        positions = data.pop("positions", {})
        contacts = {}
        if isinstance(positions, dict):
            for role in ("inputs", "outputs"):
                pins = data.get(role)
                if isinstance(pins, dict):
                    for name, key in pins.items():
                        pos = positions.get(str(abs(key))) if type(key) is int else None
                        if (
                            isinstance(pos, list)
                            and len(pos) == 3
                            and all(type(n) is int for n in pos)
                        ):
                            contacts[name] = pos
        try:
            # The same reader as equivalence checking validates the topological
            # order, primitive arity, complete Q/D cuts and single clock.
            graph = formal._read_graph(data)
        except (KeyError, ValueError, TypeError) as exc:
            raise ValueError(f"需要有效的组合逻辑或单板钟物理网表。{exc}") from exc
        return cls(graph, design, contacts, bound or board, folder, positions)

    def _settle(self, inputs: dict, state: dict) -> tuple[dict, dict, dict]:
        g = self.graph
        values = {node: bool(inputs[name]) for name, node in g.inputs.items()}
        values.update((node, bool(state[name])) for name, node in g.state.items())

        def read(literal):
            return values[literal] if literal > 0 else not values[-literal]

        for node in g.order:
            if node not in values:
                op, pins = g.nodes[node]
                values[node] = formal._physical_gate(redproof._Boolean, op, [read(p) for p in pins])
        outputs = {name: int(read(node)) for name, node in g.outputs.items()}
        following = {name: int(read(node)) for name, node in g.next_state.items()}
        return outputs, following, values

    def evaluate(
        self,
        inputs: dict | None = None,
        *,
        state: str | None = None,
        steps: int = 0,
        design: str | None = None,
        levels_3d: bool = False,
    ) -> dict:
        """Apply data levers, optionally pulse the clock, then observe settled lamps."""
        g = self.graph
        if design is not None and design != self.design:
            raise ValueError("工程网表已变化，请重新打开试验台。")
        if type(steps) is not int or not 0 <= steps <= 256:
            raise ValueError("板钟拍数必须是 0 到 256 之间的整数。")
        if steps and not g.clock:
            raise ValueError("组合电路没有板钟，只能求值。")
        if inputs is None:
            inputs = {}
        if not isinstance(inputs, dict):
            raise ValueError("拉杆输入应是引脚名对应 0 或 1 的 JSON 对象。")
        levels = dict.fromkeys(g.inputs, 0)
        for name, value in inputs.items():
            if name not in levels:
                raise ValueError(f"未找到输入拉杆 {name}，板钟请使用单步操作。")
            if type(value) is not int or value not in (0, 1):
                raise ValueError(f"拉杆 {name} 的电平只能是 0 或 1。")
            levels[name] = value
        if state is None:
            current = {name: g.initial_state.get(name, 0) for name in g.state}
        else:
            bits = _bits(state, len(g.state), "寄存器状态")
            current = dict(zip(g.state, map(int, bits), strict=True))
        outputs, following, values = self._settle(levels, current)
        for _ in range(steps):
            # With levers held constant, a fixed point persists on later edges.
            if current == following:
                break
            current = following
            outputs, following, values = self._settle(levels, current)
        result = {
            "design": self.design,
            "bound": self.bound,
            "nodes": len(g.nodes),
            "clock": g.clock,
            "inputs": levels,
            "outputs": outputs,
            "contacts": self.contacts,
            "state": "".join(str(current[name]) for name in g.state),
            "steps": steps,
        }
        if levels_3d:
            from rededa.verify.levels import overlay

            layout = redproof._read(self.directory / "layout.json")
            result["levels"] = overlay(layout, self.positions, values, g)
        return result

    def ticks(
        self,
        inputs=None,
        *,
        state=None,
        design=None,
        steps=0,
        stimulus=None,
        until=None,
        probes=(),
        trace_limit=4096,
        watch_state=None,
    ):
        from rededa.verify.preview import preview

        checked = self.evaluate(inputs, state=state, design=design)
        current = dict(zip(self.graph.state, map(int, checked["state"]), strict=True))
        layout = redproof._read(self.directory / "layout.json")
        result = preview(
            layout,
            inputs=inputs,
            state=current,
            steps=steps,
            stimulus=stimulus,
            until=until,
            probes=probes,
            trace_limit=trace_limit,
            watch_state=watch_state,
        )
        if "final_state" in result:
            result["state"] = "".join(str(result["final_state"][key]) for key in self.graph.state)
        result.update(design=self.design, bound=self.bound)
        return result


def _device(args, receipt):
    from rededa.verify import device_lab as lab

    backend = lab.backend(receipt["format"])
    if (
        args.steps
        or args.bits is not None
        or args.state is not None
        or args.until is not None
        or args.probe
        or args.watch_state
        or args.trace_limit != 4096
    ):
        raise ValueError("请用 --inputs 指定按顺序操作的拉杆或信号强度，每步自动等待稳定。")
    for key in ("physical.json", "layout.json", "design.json"):
        _check_file(args.folder / key, receipt["files"].get(key))
    signature = receipt["files"]["physical.json"]
    if args.design is not None and args.design != signature:
        raise ValueError("工程网表已变化，请重新打开试验台。")
    if args.stimulus and args.stimulus.stat().st_size > 8 * 1024**2:
        raise ValueError("激励文件不能超过 8 MiB。")
    values = redproof._read(args.stimulus or (args.inputs or "{}").encode("utf8"))
    result = backend.simulate(args.folder, values, gt=args.gt, levels=args.levels)
    result["design"] = signature
    return result


def _write(args, result):
    encoded = json.dumps(result, separators=(",", ":"))
    if args.out:
        with args.out.open("x", encoding="utf-8") as stream:
            stream.write(encoded + "\n")
    else:
        print(encoded)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="minechip simulate", description=__doc__)
    parser.add_argument("folder", type=Path, help="MineChip 编译工程目录")
    drive = parser.add_mutually_exclusive_group()
    drive.add_argument("--inputs", help='按引脚名指定拉杆电平，例如 {"a":1,"b":0}')
    drive.add_argument("--bits", help="按 physical.json 中的输入顺序指定所有拉杆")
    parser.add_argument("--state", help="上次返回的寄存器状态，省略时使用工程上电初值")
    parser.add_argument("--design", help="上次返回的网表摘要，防止跨工程沿用状态")
    parser.add_argument("--steps", type=int, default=0, help="板钟上升沿数，0 表示仅求值")
    parser.add_argument("--levels", action="store_true", help="按版图顺序返回稳定电平位图")
    parser.add_argument("--gt", action="store_true", help="离线逐刻预测，不能代替 Java 实机签核")
    drive.add_argument("--stimulus", type=Path, help="逐刻拉杆事件 JSON 数组")
    parser.add_argument("--until", type=int, help="预测的最后一个游戏刻")
    parser.add_argument(
        "--probe",
        nargs=3,
        action="append",
        type=int,
        metavar=("X", "Y", "Z"),
        help="增加物理器件探针",
    )
    parser.add_argument(
        "--watch-state",
        action="append",
        metavar="NAME",
        help="同时显示指定存储位的 D、侧锁与 Q，可重复指定",
    )
    parser.add_argument("--trace-limit", type=int, default=4096, help="逐刻预览的最大采样记录数")
    parser.add_argument("--out", type=Path, help="将 JSON 写到新文件，默认输出至终端")
    args = parser.parse_args(argv)
    try:
        receipt = args.folder / "closure.json"
        if receipt.is_file():
            record = redproof._read(receipt)
            if isinstance(record, dict) and record.get("format") in (
                "minechip/event-board-1",
                "minechip/hex-board-1",
            ):
                return _write(args, _device(args, record))
        circuit = Circuit.load(args.folder)
        if args.bits is not None:
            pins = circuit.graph.inputs
            bits = _bits(args.bits, len(pins), "拉杆输入")
            inputs = dict(zip(pins, map(int, bits), strict=True))
        else:
            inputs = redproof._read(args.inputs.encode("utf8")) if args.inputs is not None else {}
            if not isinstance(inputs, dict):
                raise ValueError("拉杆输入必须为 JSON 对象。")
        if args.gt:
            if args.levels:
                raise ValueError("--levels 仅用于稳定态。")
            if args.stimulus and args.stimulus.stat().st_size > 8 * 1024**2:
                raise ValueError("逐刻激励文件不能超过 8 MiB。")
            events = redproof._read(args.stimulus) if args.stimulus else None
            if args.stimulus and not isinstance(events, list):
                raise ValueError("逐刻激励须为 JSON 数组。")
            result = circuit.ticks(
                inputs,
                state=args.state,
                steps=args.steps,
                design=args.design,
                stimulus=events,
                until=args.until,
                probes=args.probe or (),
                trace_limit=args.trace_limit,
                watch_state=args.watch_state,
            )
        else:
            if (
                args.stimulus
                or args.until is not None
                or args.probe
                or args.watch_state
                or args.trace_limit != 4096
            ):
                raise ValueError("逐刻激励、时长和探针需要 --gt。")
            result = circuit.evaluate(
                inputs,
                state=args.state,
                steps=args.steps,
                design=args.design,
                levels_3d=args.levels,
            )
        return _write(args, result)
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        print(f"红石试验台无法求值。{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
