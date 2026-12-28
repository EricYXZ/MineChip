// Compile with --mapper bulb. One rising edge toggles one retained bit.
module bulb_toggle(input wire clk, output reg q);
    always @(posedge clk)
        q <= ~q;
endmodule
