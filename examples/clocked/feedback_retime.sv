// The two feedback terms are captured together only when write is asserted.
module feedback_retime(
    input wire clk, write, a, b, c,
    output reg q
);
    initial q = 1'b1;
    always @(posedge clk)
        if (write) q <= (q & a) ^ (b | c);
endmodule
