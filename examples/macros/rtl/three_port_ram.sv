// One physical array, two independently addressed asynchronous reads.
// Invalid reads return zero. Only a valid, enabled rising edge writes a row.
module three_port_ram #(
    parameter integer DEPTH = 5,
    parameter integer WIDTH = 3
)(
    input wire clk, we,
    input wire [$clog2(DEPTH)-1:0] waddr, raddr0, raddr1,
    input wire [WIDTH-1:0] din,
    output wire [WIDTH-1:0] dout0, dout1
);
    rededa_sram_2r1w #(.DEPTH(DEPTH), .WIDTH(WIDTH)) memory(
        .clk(clk), .we(we), .waddr(waddr), .din(din),
        .raddr0(raddr0), .raddr1(raddr1), .dout0(dout0), .dout1(dout1)
    );
endmodule
