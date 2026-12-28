// Full-precision product, including the high three bits.
module mul3(input [2:0] a, b, output [5:0] product);
    assign product = a * b;
endmodule
