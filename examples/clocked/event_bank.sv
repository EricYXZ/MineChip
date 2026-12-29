// Each external rising edge is independent. The right bank can sample
// an earlier left word, or take its pre-edge value on a common step.
module event_bank (
    input clk_a, clk_b, en, rst_n,
    input [1:0] d,
    output reg [1:0] left, right
);
    always @(posedge clk_a or negedge rst_n)
        if (!rst_n) left <= 2'b00;
        else if (en) left <= d;
    always_ff @(posedge clk_b)
        if (en) right <= left;
endmodule
