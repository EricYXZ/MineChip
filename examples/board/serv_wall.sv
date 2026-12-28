// Same unmodified SERV core, I/O and firmware as serv_compact.
// Compile with --return-path wall to use braced, folded vertical returns.
module serv_wall(input wire clk, reset, output wire [7:0] led, output wire beat);
    serv_board #(.COUNTER(1)) board(.clk(clk),.reset(reset),.led(led),.beat(beat));
endmodule
