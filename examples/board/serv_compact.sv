// Identical closed program and state naming as serv_counter.
// The separate top preserves both published physical implementations.
module serv_compact(input wire clk, reset, output wire [7:0] led, output wire beat);
    serv_board #(.COUNTER(1)) board(.clk(clk),.reset(reset),.led(led),.beat(beat));
endmodule
