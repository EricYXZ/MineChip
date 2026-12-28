// An intentionally uneven two-edge pipeline. --pipeline-stages retime keeps the two-edge interface.
module stream_retime(
    input wire clk,
    input wire [3:0] a, b,
    output reg [3:0] result
);
    reg [3:0] aq, bq;
    wire [3:0] sum = aq + bq;
    wire [3:0] rotated = {sum[2:0], sum[3]};
    always @(posedge clk) begin
        aq <= a;
        bq <= b;
        result <= (rotated ^ aq) + (bq ^ 4'h5);
    end
endmodule
