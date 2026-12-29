module hex_fade(
    input logic [3:0] level, decay,
    input logic load, copy,
    output logic [3:0] live, saved, residual
);
    logic [3:0] previous;
    assign live = level < decay ? 4'd0 : level - decay;
    always_latch if (load) previous <= live;
    always_latch if (copy) saved <= previous;
    assign residual = previous >= 4'd8 ? previous : 4'd0;
endmodule
