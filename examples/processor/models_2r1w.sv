// Standalone simulation model for the shared Micro8s array.
module rededa_sram_2r1w #(
    parameter integer DEPTH=16, WIDTH=8
) (
    input wire clk, we,
    input wire [$clog2(DEPTH)-1:0] waddr,
    input wire [WIDTH-1:0] din,
    input wire [$clog2(DEPTH)-1:0] raddr0, raddr1,
    output wire [WIDTH-1:0] dout0, dout1
);
    reg [WIDTH-1:0] mem [0:DEPTH-1];
    assign dout0 = raddr0 < DEPTH ? mem[raddr0] : 0;
    assign dout1 = raddr1 < DEPTH ? mem[raddr1] : 0;
    always @(posedge clk)
        if (we && waddr < DEPTH) mem[waddr] <= din;
endmodule
