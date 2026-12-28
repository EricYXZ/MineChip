// 1RW SRAM, 4 words x 4 bits. No reset or HDL initialization.
// DOUT follows the selected word. On a write edge it changes to DIN.
module sram_4x4(
    input wire clk, we,
    input wire [1:0] addr,
    input wire [3:0] din,
    output wire [3:0] dout
);
    reg [3:0] mem [0:3];
    always @(posedge clk)
        if (we) mem[addr] <= din;
    assign dout = mem[addr];
endmodule
