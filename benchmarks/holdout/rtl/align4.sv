// Place four data bits in a seven-bit field at a variable offset.
module align4(input [3:0] nibble, input [1:0] offset, output [6:0] packed_bits);
    assign packed_bits = {3'b000, nibble} << offset;
endmodule
