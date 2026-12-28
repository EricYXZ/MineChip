// Hamming(7,4) syndrome and parity of the entire received word.
// Codeword positions 1 through 7 use input bits 0 through 6.
module syndrome7(input [6:0] bits, output [2:0] syndrome, output odd);
    assign syndrome[0] = ^(bits & 7'b1010101);
    assign syndrome[1] = ^(bits & 7'b1100110);
    assign syndrome[2] = ^(bits & 7'b1111000);
    assign odd = ^bits;
endmodule
