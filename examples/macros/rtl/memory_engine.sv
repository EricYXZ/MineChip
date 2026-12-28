// A 16-cycle memory exerciser. All-zero Q is a valid start state.
// Each write displays its source. Each read displays the stored complement.
module memory_engine(
    input wire clk, reset,
    output reg [3:0] led
);
    reg [3:0] step;
    wire [2:0] addr = step[2:0];
    wire [3:0] pattern, saved;
    wire load = ~reset & ~step[3];

    rededa_rom #(.DEPTH(8), .WIDTH(4), .INIT(32'h936c8421)) program_rom(
        .addr(addr), .data(pattern)
    );
    rededa_sram #(.DEPTH(8), .WIDTH(4)) store(
        .clk(clk), .we(load), .addr(addr), .din(pattern), .dout(saved)
    );

    always @(posedge clk) begin
        if (reset) begin
            step <= 4'b0;
            led <= 4'b0;
        end else begin
            step <= step + 4'd1;
            led <= step[3] ? ~saved : pattern;
        end
    end
endmodule
