// Asynchronous hexadecimal glyph lookup. a..g are bits 0..6.
// Parity makes the total number of active outputs even.
module hex_font16(
    input  wire [3:0] digit,
    output wire [6:0] segments,
    output wire       parity
);
    reg [7:0] font [0:15];
    initial $readmemh("hex_font16.mem", font);
    assign {parity, segments} = font[digit];
endmodule
