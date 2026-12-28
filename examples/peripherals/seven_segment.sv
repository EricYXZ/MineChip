// Common-cathode, active high. Bits 6..0 are g,f,e,d,c,b,a.
module seven_segment(input wire [3:0] digit, output reg [6:0] segments);
    always @* begin
        case (digit)
            4'd0: segments = 7'h3f;
            4'd1: segments = 7'h06;
            4'd2: segments = 7'h5b;
            4'd3: segments = 7'h4f;
            4'd4: segments = 7'h66;
            4'd5: segments = 7'h6d;
            4'd6: segments = 7'h7d;
            4'd7: segments = 7'h07;
            4'd8: segments = 7'h7f;
            4'd9: segments = 7'h6f;
            default: segments = 7'h00;
        endcase
    end
endmodule
