// An arithmetic specification independent of display64.hex.
// Each of 64 values drives two 7-segment displays, packed BCD and Gray code.
module display64 (
    input  wire [5:0] number,
    output wire [7:0] units,
    output wire [7:0] tens,
    output wire [7:0] bcd,
    output wire [7:0] gray
);
    function automatic [7:0] glyph(input [3:0] d);
        case (d)
            0: glyph = 8'h3f;
            1: glyph = 8'h06;
            2: glyph = 8'h5b;
            3: glyph = 8'h4f;
            4: glyph = 8'h66;
            5: glyph = 8'h6d;
            6: glyph = 8'h7d;
            7: glyph = 8'h07;
            8: glyph = 8'h7f;
            9: glyph = 8'h6f;
            default: glyph = 8'h00;
        endcase
    endfunction

    wire [3:0] hi = number / 6'd10;
    wire [3:0] lo = number % 6'd10;
    assign units = glyph(lo);
    assign tens  = (hi == 0) ? 8'h00 : glyph(hi);
    assign bcd   = {hi,lo};
    assign gray  = {2'b00, number ^ (number >> 1)};
endmodule
