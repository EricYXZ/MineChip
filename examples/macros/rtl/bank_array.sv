// Replicated hard arrays on one read / write port.
// The high bits choose a bank. Low address bits choose a row in it.
// Out-of-range rows and absent banks read zero and ignore writes.
// BANKS, ROWS >= 2. The bit width can also be one.
module bank_array #(
    parameter integer BANKS = 3,
    parameter integer ROWS = 13,
    parameter integer BITS = 7
)(
    input wire clk, we,
    input wire [$clog2(BANKS)+$clog2(ROWS)-1:0] addr,
    input wire [BITS-1:0] din,
    output wire [BITS-1:0] dout
);
    localparam integer AW = $clog2(ROWS);
    localparam integer BW = $clog2(BANKS);
    wire [BW-1:0] select = addr[AW +: BW];
    wire [BITS-1:0] read_bus [0:BANKS];
    assign read_bus[0] = 0;
    for (genvar i=0; i<BANKS; i=i+1) begin: bank
        localparam [BW-1:0] INDEX = i;
        wire [BITS-1:0] word;
        wire active = (select == INDEX);
        rededa_sram #(.DEPTH(ROWS), .WIDTH(BITS)) ram(
            .clk(clk), .we(we & active), .addr(addr[AW-1:0]), .din(din), .dout(word)
        );
        assign read_bus[i+1] = read_bus[i] | ({BITS{active}} & word);
    end
    assign dout = read_bus[BANKS];
endmodule
