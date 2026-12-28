// Logic-level 8-N-1 transmitter. One clock per bit, data least-significant bit first.
// A high valid is accepted on a rising edge with ready=1. Busy writes are ignored.
module uart_tx (
    input wire clk, valid,
    input wire [7:0] data,
    output wire tx, ready
);
    reg [8:0] frame = 9'h1ff;
    reg [3:0] remaining = 0;
    assign ready = (remaining == 0);
    assign tx = frame[0];

    always @(posedge clk) begin
        if (!ready) begin
            frame <= {1'b1, frame[8:1]};
            remaining <= remaining - 1'b1;
        end else if (valid) begin
            frame <= {data, 1'b0};
            remaining <= 4'd10;
        end
    end
endmodule
