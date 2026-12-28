// Count 0..9. Synchronous reset and invalid BCD states return to zero.
module bcd_counter(input wire clk, reset, output logic [3:0] q);
    always_ff @(posedge clk) begin
        if (reset || q >= 4'd9) q <= 4'd0;
        else q <= q + 4'd1;
    end
endmodule
