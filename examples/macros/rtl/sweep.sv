// Fully behavioral read-modify-write engine, without any cell declaration.
// Each pass increments one bin per clock. Show the old count on the lamps.
// A synchronous reset clears the cursor and LEDs. It leaves all histogram intact.
module sweep #(parameter integer DEPTH = 5, WIDTH = 4)(
    input wire clk, reset,
    output reg [WIDTH-1:0] led
);
    localparam integer AW = $clog2(DEPTH);
    reg [WIDTH-1:0] histogram [0:DEPTH-1];
    reg [AW-1:0] cursor;
    wire valid = cursor < DEPTH;
    wire [WIDTH-1:0] previous = valid ? histogram[cursor] : 0;
    always @(posedge clk) begin
        if (reset) begin
            cursor <= 0;
            led <= 0;
        end else begin
            led <= previous;
            if (valid) histogram[cursor] <= previous + 1'b1;
            if (cursor >= DEPTH-1) cursor <= 0;
            else cursor <= cursor + 1'b1;
        end
    end
endmodule

