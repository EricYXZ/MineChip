module soc_lane #(parameter WIDTH=4) (
    input clk, en, input [WIDTH-1:0] data, output reg [WIDTH-1:0] stored
);
    always_ff @(posedge clk)
        if(en) stored <= stored ^ data;
endmodule
