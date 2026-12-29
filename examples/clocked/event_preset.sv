// A known state before either bank receives its first clock.
module event_preset(
    input clk_write, clk_read, rst_n, en, d,
    output reg [1:0] tx = 2'b01,
    output reg [1:0] rx = 2'b10
);
    always @(posedge clk_write or negedge rst_n)
        if (!rst_n) tx <= 2'b01;
        else if (en) tx <= {tx[0], d};
    always @(posedge clk_read) rx <= tx;
endmodule
