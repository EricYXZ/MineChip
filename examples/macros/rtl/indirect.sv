// Three asynchronous read stages. Load a pointer and select a target row.
// The data write depends on the stored pointer, without clock gating.
module indirect(
    input wire clk, write_index, write_data,
    input wire [1:0] slot,
    input wire [2:0] address,
    input wire [4:0] data,
    output wire [4:0] result
);
    wire [2:0] pointer;
    wire [4:0] payload;
    rededa_sram #(.DEPTH(4), .WIDTH(3)) pointers(
        .clk(clk), .we(write_index), .addr(slot), .din(address), .dout(pointer)
    );
    rededa_sram #(.DEPTH(7), .WIDTH(5)) values(
        .clk(clk), .we(write_data), .addr(pointer), .din(data), .dout(payload)
    );
    assign result = payload ^ {2'b00,pointer};
endmodule
