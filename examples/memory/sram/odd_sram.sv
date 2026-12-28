module odd_sram(
    input wire clk, we,
    input wire [3:0] addr,
    input wire [6:0] din,
    output wire [6:0] dout
);
    rededa_sram #(.DEPTH(13), .WIDTH(7)) mem0(
        .clk(clk), .we(we), .addr(addr), .din(din), .dout(dout)
    );
endmodule
