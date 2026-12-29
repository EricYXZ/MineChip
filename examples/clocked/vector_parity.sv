// Repeated XOR cuts use independent native subtractor pairs.
module vector_parity(input wire [3:0] a, b, output wire [3:0] y);
    assign y = a ^ b;
endmodule
