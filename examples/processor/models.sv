// Standalone, behavioral simulation models. Exclude this file from physical
// synthesis. The Weave compiler supplies the matching hard memory cells.
module rededa_rom #(
    parameter integer DEPTH=16, WIDTH=8,
    parameter [DEPTH*WIDTH-1:0] INIT=0
) (
    input wire [$clog2(DEPTH)-1:0] addr,
    output wire [WIDTH-1:0] data
);
    assign data = addr < DEPTH ? INIT[addr*WIDTH +: WIDTH] : 0;
endmodule

module rededa_sram #(
    parameter integer DEPTH=16, WIDTH=8
) (
    input wire clk, we,
    input wire [$clog2(DEPTH)-1:0] addr,
    input wire [WIDTH-1:0] din,
    output wire [WIDTH-1:0] dout
);
    reg [WIDTH-1:0] mem [0:DEPTH-1];
    assign dout = addr < DEPTH ? mem[addr] : 0;
    always @(posedge clk)
        if (we && addr < DEPTH) mem[addr] <= din;
endmodule

module rededa_sram_1r1w #(
    parameter integer DEPTH=16, WIDTH=8
) (
    input wire clk, we,
    input wire [$clog2(DEPTH)-1:0] waddr,
    input wire [WIDTH-1:0] din,
    input wire [$clog2(DEPTH)-1:0] raddr,
    output wire [WIDTH-1:0] dout
);
    reg [WIDTH-1:0] mem [0:DEPTH-1];
    assign dout = raddr < DEPTH ? mem[raddr] : 0;
    always @(posedge clk)
        if (we && waddr < DEPTH) mem[waddr] <= din;
endmodule
