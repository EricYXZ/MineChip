// Two physically independent 8x4 banks form one 16-address memory.
// The bank select decodes WE and multiplexes the asynchronous read path.
module banked_sram(
    input wire bus_clk, write,
    input wire [3:0] addr, din,
    output wire [3:0] dout
);
    wire [3:0] lo, hi;
    rededa_sram #(.DEPTH(8), .WIDTH(4)) bank0(
        .clk(bus_clk), .we(write & ~addr[3]), .addr(addr[2:0]), .din(din), .dout(lo)
    );
    rededa_sram #(.DEPTH(8), .WIDTH(4)) bank1(
        .clk(bus_clk), .we(write & addr[3]), .addr(addr[2:0]), .din(din), .dout(hi)
    );
    assign dout = addr[3] ? hi : lo;
endmodule
