// The first active rising edge injects bit 0 from an all-zero power-up.
// Passing the last LED wraps directly to the first, with no blank beat.
module shift_lights(input wire clk, reset, output logic [7:0] q);
    always_ff @(posedge clk) begin
        if (reset) q <= 8'b0;
        else q <= {q[6:0], ~|q[6:0]};
    end
endmodule
