// A 5x4 data ROM, a 3x2 key ROM and a writable 4x4 bank share one source file.
module inline_memory(
    input wire bus_clk, load,
    input wire [2:0] index, input wire [1:0] row,
    output wire [3:0] result
);
    wire [3:0] pattern, saved;
    wire [1:0] key;
    rededa_rom #(.DEPTH(5), .WIDTH(4), .INIT(20'hc3941)) table_a(
        .addr(index), .data(pattern)
    );
    rededa_rom #(.DEPTH(3), .WIDTH(2), .INIT({2'd1,2'd3,2'd2})) table_b(
        .addr(row), .data(key)
    );
    rededa_sram #(.DEPTH(4), .WIDTH(4)) ram(
        .clk(bus_clk), .we(load), .addr(row),
        .din(pattern ^ {key,key}), .dout(saved)
    );
    assign result = saved ^ {key,key};
endmodule
