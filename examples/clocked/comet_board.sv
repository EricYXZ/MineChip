// A self-running COMET. The clock generator's RUN switch is sufficient.
// Wire a reset pulse to restart with the seed instruction at PC 0.
module comet_board(input wire clk, reset, output wire [10:0] q);
    comet core(.clk(clk), .reset(reset), .run(1'b1), .q(q));
endmodule
