module event_latch(input gate, input [1:0] d, output reg [1:0] q);
    always_latch if (gate) q <= d;
endmodule
