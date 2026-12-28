// Each rising edge optionally increments one bin, modulo 16.
// The selected count is visible continuously on the four output lamps.
module pixel_count (
    input wire clk, hit, erase,
    input wire [2:0] index,
    output wire [3:0] count
);
    rededa_sram #(.DEPTH(8), .WIDTH(4)) histogram(
        .addr(index), .dout(count), .clk(clk),
        .din(erase ? 4'd0 : count + 4'd1), .we(hit | erase)
    );
endmodule

