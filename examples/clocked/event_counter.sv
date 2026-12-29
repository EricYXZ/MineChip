module event_counter(input clk, en, clear, output reg [1:0] q);
    always @(posedge clk or posedge clear)
        if (clear) q <= 0;
        else if (en) q <= q + 1'b1;
endmodule
