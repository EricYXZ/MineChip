// The registered bus, core and firmware match serv_compact and serv_wall.
// The critical return policy only converts timing-constraining columns.
module serv_hybrid(input wire clk, reset, output wire [7:0] led, output wire beat);
    serv_board #(.COUNTER(1)) board(.clk(clk),.reset(reset),.led(led),.beat(beat));
endmodule
