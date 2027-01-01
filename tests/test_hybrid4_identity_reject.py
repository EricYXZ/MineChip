"""The negative must be the actual native cell interface, not a parser failure."""

import pytest

from tools.hybrid4 import diagnostic_replay as checks, identity_reject as old
from tools.hybrid4 import chip_identity
from tools.weave3_identity import permutation


def test_historical_formal_mismatch_and_current_scope_elaboration(tmp_path):
    rtl = tmp_path / "input.sv"
    rtl.write_text("""module bank #(parameter integer WIDTH=3)(
        input wire clk, we, input wire [1:0] a,
        input wire [WIDTH-1:0] d, output wire [WIDTH-1:0] q);
        rededa_sram #(.WIDTH(WIDTH),.DEPTH(4)) ram(
            .clk(clk), .we(we), .addr(a), .din(d), .dout(q));
    endmodule
    """, encoding="utf8")
    original = old._memories([rtl], "bank")
    assert original == [("sram", 4, 3)]
    bad, names, invalid = permutation(rtl, 13)
    source = tmp_path / "before.sv"
    source.write_bytes(next(iter(bad.values())))
    report = old._failure([source], invalid, names)
    assert report["formal"] == "WIDTH" and report["rewritten"] == names["WIDTH"]
    fixed, _, top = chip_identity._permutation([rtl], 13)
    source.write_bytes(next(iter(fixed.values())))
    assert old._memories([source], top) == original
    with pytest.raises(ValueError, match="unexpectedly passed"):
        old._failure([source], top, names)
    with pytest.raises(ValueError, match="different macro"):
        old._failure([source], "not_present", names)


def test_legacy_negative_does_not_promote_the_second_compile():
    row = dict(format="minechip/permutation-failure-1", status="FAILED",
               recovered="ELABORATED", cold_claim=False, memories=[("sram", 4, 3)],
               negative=dict(formal="WIDTH", rewritten="other"))
    assert checks.grade("identity-rejected", row) == "FAILED"
    for flag in (dict(cold_claim=True), dict(status="PASS"), dict(memories=[])):
        with pytest.raises(ValueError):
            checks.grade("identity-rejected", {**row, **flag})
