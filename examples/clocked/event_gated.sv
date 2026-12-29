module event_gated(input clk, en, input [3:0] d, output reg [3:0] q);
    always @(posedge clk) if (en) q <= d;
endmodule
