// Write the current row while sampling its mirror on a separate read bus.
// Every eight writes the high data bit toggles. Reset preserves all words.
module scratchpad (
    input wire clk, reset,
    output reg [3:0] led
);
    reg [3:0] phase;
    wire [2:0] write_row = phase[2:0];
    wire [2:0] read_row = ~write_row;
    wire [3:0] read_word;

    rededa_sram_1r1w #(.DEPTH(8), .WIDTH(4)) store (
        .clk(clk), .we(!reset),
        .waddr(write_row), .din(phase ^ 4'hb),
        .raddr(read_row), .dout(read_word)
    );

    always @(posedge clk) begin
        if (reset) begin
            phase <= 4'b0;
            led   <= 4'b0;
        end else begin
            phase <= phase + 1'b1;
            led   <= read_word;
        end
    end
endmodule
