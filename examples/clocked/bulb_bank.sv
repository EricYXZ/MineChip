// Enable holds both banks. Each bit of mask toggles one independent bulb.
module bulb_bank(input clk, en, input [3:0] mask, output reg [3:0] q);
    always @(posedge clk)
        if (en) q <= q ^ mask;
endmodule
