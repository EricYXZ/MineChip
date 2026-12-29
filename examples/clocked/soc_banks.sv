// Two independent clock domains share stable data and gated writes.
module soc_banks #(parameter WIDTH=4) (
    input left_clk, right_clk, write,
    input [WIDTH-1:0] data,
    output [WIDTH-1:0] left, right
);
    soc_lane #(.WIDTH(WIDTH)) a(.clk(left_clk),.en(write),.data(data),.stored(left));
    soc_lane #(WIDTH) b(right_clk, write, data, right);
endmodule
