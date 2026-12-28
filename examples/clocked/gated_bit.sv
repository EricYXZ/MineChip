// Compile with --clock-gating. An unchanged or disabled write produces no bulb pulse.
module gated_bit(input wire clk, en, d, output reg q);
    always @(posedge clk)
        if (en) q <= d;
endmodule
