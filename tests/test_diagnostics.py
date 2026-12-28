from minechip import cli
from minechip.diagnostics import explain


def test_cli_identifies_real_location_even_when_path_has_spaces(tmp_path, capsys):
    file = tmp_path / "source with spaces.sv"
    file.write_text("module demo(input a, output y);\nassign y = (a;\nendmodule\n")
    assert cli.main([str(file), "--top", "demo", "--out", str(tmp_path / "bad")]) == 1
    line = capsys.readouterr().err
    assert f"{file}:2:" in line and "建议" in line and "括号" in line


def test_cli_latch_points_to_always_block(tmp_path, capsys):
    file = tmp_path / "hold.sv"
    file.write_text(
        "module hold(input a, input b, output reg y);\nalways @* if (a) y = b;\nendmodule"
    )
    assert cli.main([str(file), "--out", str(tmp_path / "hold")]) == 1
    line = capsys.readouterr().err
    assert "hold.sv:2:" in line and "if/else" in line and "incomplete" in line


def test_report_smallest_observed_overrun_and_action():
    diag = explain(
        ValueError(
            "no legal physical plan: delay budget exceeded: 44 > 20 RT; delay budget exceeded: 33 > 20 RT"
        ),
        [],
    )
    assert diag.location == "--max-delay" and "超出 13" in diag.reason
    assert "--objective speed --effort high" in diag.suggestion
    assert "throughput" in str(explain(ValueError("period_gt budget exceeded: 87 > 81 GT"), []))
    assert "--grid" in str(explain(ValueError("no legal physical plan: congestion"), []))
