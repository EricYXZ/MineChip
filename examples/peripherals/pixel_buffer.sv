// 4 x 4 pixels. Asynchronous read, independent rising-edge write.
// Set we=0 while scanning. A coincident address reads the new pixel after capture.
module pixel_buffer #(parameter BITS = 2) (
    input wire clk, we,
    input wire [1:0] draw_x, draw_y, scan_x, scan_y,
    input wire [BITS-1:0] color,
    output wire [BITS-1:0] pixel
);
    minechip_sram_1r1w #(.DEPTH(16), .WIDTH(BITS)) screen (
        .clk(clk), .we(we),
        .waddr({draw_y, draw_x}), .din(color),
        .raddr({scan_y, scan_x}), .dout(pixel)
    );
endmodule
