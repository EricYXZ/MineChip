// Decimal counter with two time taps. Both memories are physical MineChip
// library masters. All reads see pre-edge words, including the 8-step tap.
// led[0..6] correspond to segments a,b,c,d,e,f,g. led[7] is the point.
// tap=0 live, tap=1 three counts ago, tap=2 eight counts ago, tap=3 blank.
// hold freezes all state. Reset primes the display, leaving history intact.
module digit_history (
    input logic clk, reset, hold,
    input logic [1:0] tap,
    output logic [7:0] led
);
    logic [3:0] digit;
    logic [2:0] head;
    logic point;
    wire [6:0] segments;
    wire [7:0] live = {point,segments};
    wire [7:0] short_delay, long_delay;
    wire [2:0] recent = head - 3'd3;
    wire write_enable = ~reset & ~hold;

    rom_digit_segments font (.addr(digit), .data(segments));
    sram_2r1w_8x8 history (
        .clk(clk), .we(write_enable), .waddr(head), .din(live),
        .raddr0(recent), .raddr1(head),
        .dout0(short_delay), .dout1(long_delay)
    );

    always_ff @(posedge clk) begin
        if (reset) begin
            led <= 0;
            digit <= 0;
            head <= 0;
            point <= 0;
        end else if (!hold) begin
            case (tap)
                2'd0: led <= live;
                2'd1: led <= short_delay;
                2'd2: led <= long_delay;
                default: led <= 0;
            endcase
            head <= head + 3'd1;
            if (digit == 4'd9) begin
                digit <= 0;
                point <= ~point;
            end else digit <= digit + 4'd1;
        end
    end
endmodule
