// A single-cycle enable every DIVISOR enabled clocks. No generated clock domain.
module tick_divider #(parameter DIVISOR = 5, parameter WIDTH = 3) (
    input wire clk, reset, enable,
    output reg tick
);
    initial if (WIDTH < 1 || DIVISOR < 1 || DIVISOR > (1 << WIDTH))
        $error("Choose WIDTH >= 1 and 1 <= DIVISOR <= 2**WIDTH");
    reg [WIDTH-1:0] count;

    always @(posedge clk) begin
        if (reset) begin
            count <= 0;
            tick <= 0;
        end else begin
            tick <= enable && (count == DIVISOR-1);
            if (enable)
                count <= (count == DIVISOR-1) ? 0 : count + 1'b1;
        end
    end
endmodule
