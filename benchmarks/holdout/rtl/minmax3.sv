// Sort two signed, three-bit values in ascending order.
module minmax3(input signed [2:0] a, b, output signed [2:0] lo, hi);
    wire take_a = a < b;
    assign lo = take_a ? a : b;
    assign hi = take_a ? b : a;
endmodule
