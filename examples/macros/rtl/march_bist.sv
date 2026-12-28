// MineChip SRAM self-test. A pass marches through all 8 rows twice.
// W0..W7 store a parity-tagged address. R0..R7 compare with that tag.
// The next pass inverts every bit, exercising both values in every cell.
// fault flips just the read comparator's bit zero, never the stored word.
// Lamps [7:0] = {sticky_error, passed, inverted, compare, parity, row}.
// passed persists after a complete good pass until reset or a mismatch.
module march_bist (
    input logic clk, reset, fault,
    output logic [7:0] led
);
    logic [3:0] mem [0:7];
    logic [3:0] step;
    logic inverted;
    wire [2:0] row = step[2:0];
    wire compare = step[3];
    wire [3:0] tag = {^row, row} ^ 4'ha ^ {4{inverted}};
    wire [3:0] observed = mem[row] ^ {3'b000, fault};
    wire mismatch = compare & (observed != tag);
    wire error_next = led[7] | mismatch;
    wire pass_next = ~error_next & (led[6] | (&step));

    always_ff @(posedge clk) begin
        if (reset) begin
            step <= 0;
            inverted <= 0;
            led <= 0;
        end else begin
            if (!compare) mem[row] <= tag;
            step <= step + 1'b1;
            if (&step) inverted <= ~inverted;
            led <= {error_next, pass_next, inverted, compare, tag[3], row};
        end
    end
endmodule
