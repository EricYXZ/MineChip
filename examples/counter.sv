module counter(input clk, input reset, input en, output logic [1:0] q);
    always_ff @(posedge clk)
        q <= reset ? 2'b00 : (en ? q + 2'd1 : q);
endmodule
