// 1RW SRAM, 8 words x 8 bits. No reset or HDL initialization.
// DOUT follows the selected word. On a write edge it changes to DIN.
module sram_8x8(
    input wire clk, we,
    input wire [2:0] addr,
    input wire [7:0] din,
    output wire [7:0] dout
);
    reg [7:0] mem [0:7];
    always @(posedge clk)
        if (we) mem[addr] <= din;
    assign dout = mem[addr];
endmodule
