module hex_store(
    input logic [3:0] data,
    input logic load, copy,
    output logic [3:0] first, second
);
    always_latch if (load) first <= data;
    always_latch if (copy) second <= first;
endmodule
