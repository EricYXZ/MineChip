// One registered sample per edge. The pipeline option redistributes this datapath.
module stream_mix(
    input wire clk,
    input wire [3:0] a, b,
    output reg [3:0] result
);
    wire [3:0] sum = a + b;
    wire [3:0] rotated = {sum[2:0], sum[3]};
    always @(posedge clk)
        result <= (rotated ^ a) + (b ^ 4'h5);
endmodule
