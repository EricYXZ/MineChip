"""Rebuild the four delivered circuits offline and verify retained game evidence."""

import csv
import json
import tempfile
import zipfile
from pathlib import Path
import nbtlib
from rededa.legacy import compile_design
from rededa.export import render

ROOT = Path(__file__).resolve().parents[1]


def verify():
    for top in ["full_adder", "alu", "counter", "add4"]:
        out = ROOT / "build" / top
        report = json.loads((out / "report.json").read_text(encoding="utf8"))
        assert report["game"]["status"] == "PASS"
        source = ROOT / "examples" / (top + ".sv")
        assert source.read_bytes() == (out / "input.sv").read_bytes()
        with tempfile.TemporaryDirectory() as temp:
            tmp = Path(temp)
            l, v, r, _ = compile_design(source, top, tmp)
            for name in [
                "layout.json",
                "vectors.json",
                "netlist.json",
                "test.txt",
                "place.mcfunction",
            ]:
                assert (tmp / name).read_bytes() == (out / name).read_bytes(), (
                    top,
                    name,
                )
            for k in (
                "blocks",
                "stages",
                "delay_rt",
                "critical_path",
                "period_gt",
                "core",
                "materials",
            ):
                assert r[k] == report[k], (top, k)
        test = v + [v[0]]
        for run in ("placed", "reloaded"):
            rows = list(csv.DictReader((out / (run + ".csv")).read_text().splitlines()))
            for row, (a, b) in zip(rows, test, strict=True):
                assert (
                    row["inputs"],
                    row["expected"],
                    row["observed"],
                    row["status"],
                ) == (a, b, b, "PASS")
                assert (
                    len(row["cell_power_hex"]) == len(l.cells)
                    and "?" not in row["cell_power_hex"]
                )
        save = Path(report["game"]["save"])
        with zipfile.ZipFile(out / (top + ".zip")) as z:
            assert z.testzip() is None
            for name in z.namelist():
                if not name.endswith("/"):
                    assert z.read(name) == (save.parent / name).read_bytes(), (
                        top,
                        name,
                    )
            assert not any(
                "/players/" in name or name.endswith("session.lock")
                for name in z.namelist()
            )
        assert not list((save / "datapacks").rglob("*"))
        assert not nbtlib.load(save / "data/minecraft/game_rules.dat")["data"][
            "minecraft:command_blocks_work"
        ]
        assert list(
            nbtlib.load(save / "level.dat")["Data"]["DataPacks"]["Enabled"]
        ) == ["vanilla"]
        render(out)
        print(
            f"{top}: {len(v)} + return to zero, both runs OK, {len(l.blocks)} blocks, ZIP OK"
        )


if __name__ == "__main__":
    verify()
