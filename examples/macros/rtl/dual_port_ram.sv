// Independent synchronous-write and asynchronous-read memory.
// A rising edge updates DOUT immediately after the cell and read path settle
// if the read address selects the word just stored. Invalid addresses read 0.
module dual_port_ram #(
    parameter integer DEPTH = 5,
    parameter integer BITS = 3
)(
    input wire clk, we,
    input wire [$clog2(DEPTH)-1:0] wr, rd,
    input wire [BITS-1:0] din,
    output wire [BITS-1:0] dout
);
    reg [BITS-1:0] storage [0:DEPTH-1];
    always @(posedge clk)
        if (we && wr < DEPTH)
            storage[wr] <= din;
    assign dout = rd < DEPTH ? storage[rd] : 0;
endmodule
