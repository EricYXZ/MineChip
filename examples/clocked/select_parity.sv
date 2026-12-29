// The selector feeds two different consumers, including a second XOR cone.
module select_parity(
    input wire a, b, c, d, sel, mask,
    output wire parity, reject
);
    wire left = a ^ b;
    wire right = c ^ d;
    wire picked = sel ? left : right;
    assign parity = picked ^ mask;
    assign reject = picked & ~mask;
endmodule
