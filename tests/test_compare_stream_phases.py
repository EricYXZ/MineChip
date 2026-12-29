"""Inductive response delays sample the observation immediately before a rising edge."""

import pytest

from minechip.compare import _align_streams, _edge_samples, compare
from rededa import weave


@pytest.mark.parametrize(
    "name,body,stimulus,stages",
    [
        (
            "feedthrough",
            """module feedthrough(input clk,en,a,b,output y);
 reg q;
 always @(posedge clk) if(en) q<=q^a;
 assign y=q^b;
 endmodule""",
            ["110", "011", "100", "001"],
            "retime+1",
        ),
        (
            "cycle_ram",
            """module cycle_ram(input clk,we,data,rd,wr,output dout);
 reg storage[0:1];
 always @(posedge clk) if(we) storage[wr]<=data;
 assign dout=storage[rd];
 endmodule""",
            ["1100", "0011", "1101", "1011"],
            1,
        ),
    ],
)
def test_real_feedback_and_read_during_write_use_pre_edge_words(
    tmp_path, name, body, stimulus, stages
):
    source = tmp_path / (name + ".sv")
    source.write_text(body)
    trace = tmp_path / "drive.csv"
    trace.write_text("inputs\n" + "\n".join(stimulus) + "\n")
    base, delayed = tmp_path / "base", tmp_path / "delayed"
    for output, depth in ((base, None), (delayed, stages)):
        weave.build(
            source,
            out=output,
            pipeline_stages=depth,
            display=False,
            trace=trace,
            physical={"effort": "fast", "clock_source": "external"},
        )
    for left, right, start, stop in ((base, delayed, 0, 1), (delayed, base, 1, 0)):
        stream = compare(left, right, matched_stream=True)["stream"]
        assert stream["sample_phase"] == "before_rising_edge"
        assert stream["compared_outputs"] == stream["input_words"] == 4
        assert (
            stream["before_first_valid_edge"] == start and stream["after_first_valid_edge"] == stop
        )


def test_legacy_response_proof_precedes_edge_and_rejects_corrupt_or_insufficient_samples():
    # There is no phase field in reports written before the explicit edge convention.
    delay = dict(
        scope="inductive_register_correspondence",
        source_cycles=1,
        physical_cycles=3,
        extra_cycles=2,
    )
    original = _edge_samples(
        [("00", "1"), ("01", "0"), ("11", "0"), ("10", "0"), ("11", "1"), ("00", "1"), ("01", "0")]
    )
    delayed = _edge_samples(
        [("00", "0"), ("01", "0"), ("10", "0"), ("11", "1"), ("00", "1"), ("01", "0")]
    )
    assert _align_streams([original, delayed], [None, delay])["compared_outputs"] == 2
    bad = list(delayed)
    bad[-1] = ("0", "1", "1")
    with pytest.raises(ValueError, match="stream differs"):
        _align_streams([original, bad], [None, delay])
    with pytest.raises(ValueError, match="too few"):
        _align_streams([original[:1], delayed[:1]], [None, delay])
    with pytest.raises(ValueError, match="phase"):
        _align_streams([original, delayed], [None, {**delay, "sample_phase": "after_rising_edge"}])
    with pytest.raises(ValueError, match="first valid edge"):
        _align_streams([original, delayed], [None, {**delay, "first_valid_edge": 1}])
    same = {**delay, "extra_cycles": 0, "physical_cycles": 1}
    result = _align_streams([original, original], [same, None])
    assert result["sample_phase"] == "same_cycle" and result["compared_outputs"] == 3
    with pytest.raises(ValueError, match="setup"):
        _edge_samples([("11", "0")])
    with pytest.raises(ValueError, match="setup"):
        _edge_samples([("00", "0"), ("11", "1")])
