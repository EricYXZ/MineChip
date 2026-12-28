// A rotating pattern. No reset edge or data input is needed at power-up.
module preset_ring(input logic clk, output logic [7:0] leds);
    reg [7:0] pattern = 8'h5A;
    always @(posedge clk)
        pattern <= {pattern[6:0], pattern[7]};
    assign leds = pattern;
endmodule
