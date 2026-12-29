module hex_parallel(
    input logic [3:0] a, b,
    output logic [3:0] maximum, difference, threshold, sum
);
    logic [4:0] total;
    assign maximum = a > b ? a : b;
    assign difference = a < b ? 4'h0 : a - b;
    assign threshold = a >= b ? 4'hf : 4'h0;
    assign total = {1'b0,a} + {1'b0,b};
    assign sum = total[4] ? 4'hf : total[3:0];
endmodule
