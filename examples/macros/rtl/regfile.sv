// Two asynchronous source operands, one synchronous destination.
// Over 16 clocks the reads may coincide with each other or with the write.
// The lamps capture both old operands before the write becomes visible.
module regfile (
    input logic clk, reset,
    output logic [7:0] led
);
    logic [3:0] words [0:7];
    logic [3:0] phase;
    wire [2:0] destination = phase[2:0];
    wire [2:0] first = ~destination;
    wire [2:0] second = {phase[3], phase[0], phase[1]};
    wire [3:0] lhs = words[first];
    wire [3:0] rhs = words[second];

    always_ff @(posedge clk) begin
        if (reset) begin
            phase <= 4'd0;
            led   <= 8'd0;
        end else begin
            words[destination] <= phase ^ 4'hd;
            led                <= {rhs, lhs};
            phase              <= phase + 1'b1;
        end
    end
endmodule
