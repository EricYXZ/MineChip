// Standard four-bit addition wraps. A power of sixteen is discarded.
module hex_wrap(
    input logic [3:0] a, b,
    output logic [3:0] result
);
    assign result = a + b;
endmodule
