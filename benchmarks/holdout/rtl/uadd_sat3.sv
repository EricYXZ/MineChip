// Three-bit unsigned addition clipped at seven.
module uadd_sat3(input [2:0] a, b, output [2:0] value);
    wire [3:0] total = {1'b0, a} + {1'b0, b};
    assign value = total[3] ? 3'd7 : total[2:0];
endmodule
