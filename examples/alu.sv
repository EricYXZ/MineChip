module alu(input [1:0] a,b, input [1:0] op, output [1:0] y);
    assign y = op[1] ? (op[0] ? (a ^ b) : (a & b))
                     : (op[0] ? (a - b) : (a + b));
endmodule
