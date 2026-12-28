// The least significant nibble encodes row zero.
// Address XOR and output inversion are ordinary logic outside the ROM.
module inline_lookup(
    input wire [2:0] select,
    input wire invert,
    output wire [3:0] value
);
    wire [3:0] data;
    rededa_rom #(.DEPTH(5), .WIDTH(4), .INIT(20'hc3941)) lut(
        .addr(select ^ 3'b001), .data(data)
    );
    assign value = data ^ {4{invert}};
endmodule
