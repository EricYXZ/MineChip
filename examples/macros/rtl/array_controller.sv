// Single-clock behavioral SRAM, controller and output lamps.
// One pass writes a pattern, the next displays its stored complement.
// Reset restarts the controller and deliberately leaves the memory intact.
module array_controller #(
    parameter integer DEPTH = 13
) (
    input  logic clk,
    input  logic reset,
    output logic [3:0] led
);
    localparam integer AW = $clog2(DEPTH);

    logic [3:0] history [0:DEPTH-1];
    logic [AW-1:0] cursor;
    logic reading;
    wire valid = cursor < DEPTH;
    wire [3:0] pattern = cursor ^ 4'hb;
    wire [3:0] selected = valid ? history[cursor] : 4'b0;

    always_ff @(posedge clk) begin
        if (reset) begin
            cursor  <= '0;
            reading <= 1'b0;
            led     <= '0;
        end else begin
            if (valid && !reading)
                history[cursor] <= pattern;
            led <= reading ? ~selected : pattern;
            if (cursor >= DEPTH-1) begin
                cursor  <= '0;
                reading <= !reading;
            end else begin
                cursor <= cursor + 1'b1;
            end
        end
    end
endmodule
