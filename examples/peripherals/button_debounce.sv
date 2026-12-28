// Require SAMPLES consecutive equal readings. pressed is high for one clock.
module button_debounce #(parameter SAMPLES = 3) (
    input wire clk, reset, button,
    output reg down, pressed
);
    initial if (SAMPLES < 2) $error("SAMPLES must be at least two");
    reg [SAMPLES-2:0] history;
    wire [SAMPLES-1:0] window = {history, button};

    always @(posedge clk) begin
        if (reset) begin
            history <= 0;
            down <= 0;
            pressed <= 0;
        end else begin
            history <= window[SAMPLES-2:0];
            pressed <= !down && (&window);
            if (&window)
                down <= 1;
            else if (!(|window))
                down <= 0;
        end
    end
endmodule
