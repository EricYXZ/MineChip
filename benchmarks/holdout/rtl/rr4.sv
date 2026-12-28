// Combinational grant for a circular priority encoder.
// Search first, first+1, ... modulo 4, with no grant on zero requests.
module rr4(input [3:0] req, input [1:0] first, output [3:0] grant);
    wire [3:0] masked = req & (4'b1111 << first);
    wire [3:0] eligible = (|masked) ? masked : req;
    assign grant = eligible & (~eligible + 4'd1);
endmodule
