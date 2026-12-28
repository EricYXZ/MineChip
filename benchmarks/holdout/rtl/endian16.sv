// Byte order conversion with a run-time bypass.
module endian16(input [15:0] word_in, input swap, output [15:0] word_out);
    assign word_out = swap ? {word_in[7:0], word_in[15:8]} : word_in;
endmodule
