// A streaming four-bit delay line built from plain SystemVerilog.
// The read pointer trails the write pointer by two positions in an eight-word ring.
// Reset restarts the sequence and blanks the lamps without clearing the words.
module queue_controller (
    input logic clk, reset,
    output logic [3:0] led
);
    logic [3:0] slots [0:7];
    logic [3:0] beat;
    wire [2:0] put = beat[2:0];
    wire [2:0] take = put - 3'd2;

    always_ff @(posedge clk) begin
        if (reset) begin
            beat <= 4'd0;
            led  <= 4'd0;
        end else begin
            slots[put] <= beat ^ 4'h6;
            led        <= slots[take];
            beat       <= beat + 1'b1;
        end
    end
endmodule
