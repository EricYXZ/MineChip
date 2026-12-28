// Parameterized hierarchy. The low address is shared, the upper bits select a bank.
module memory_slice #(parameter integer WIDTH=3) (
    input wire clk, we, input wire [2:0] row,
    input wire [WIDTH-1:0] data, output wire [WIDTH-1:0] read_data
);
    rededa_sram #(.DEPTH(5), .WIDTH(WIDTH)) ram(
        .clk(clk), .we(we), .addr(row), .din(data), .dout(read_data)
    );
endmodule

module generated_banks #(parameter integer WIDTH=3, BANK_BITS=2) (
    input wire clock_in, write,
    input wire [BANK_BITS+2:0] addr,
    input wire [WIDTH-1:0] data,
    output wire [WIDTH-1:0] result
);
    localparam integer BANKS = 1 << BANK_BITS;
    wire [BANK_BITS-1:0] bank = addr[BANK_BITS+2:3];
    wire [BANKS*WIDTH-1:0] words;
    for (genvar i=0; i<BANKS; i=i+1) begin : lanes
        localparam integer BASE = i * WIDTH;
        localparam [BANK_BITS-1:0] SEL = i;
        wire [WIDTH-1:0] lane_word;
        memory_slice #(.WIDTH(WIDTH)) cell_i(
            .clk(clock_in), .we(write && bank == SEL), .row(addr[2:0]),
            .data(data), .read_data(lane_word)
        );
        assign words[BASE +: WIDTH] = lane_word;
    end
    assign result = words[bank*WIDTH +: WIDTH];
endmodule
