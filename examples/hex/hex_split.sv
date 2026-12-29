module hex_split(
    input logic [3:0] a, b,
    output logic [3:0] bright, shadow, alert
);
    logic [4:0] total;
    assign total = {1'b0,a} + {1'b0,b};
    assign bright = total[4] ? 4'hf : total[3:0];
    assign shadow = ~bright;
    assign alert = bright >= 4'd11 ? 4'hf : 4'h0;
endmodule
