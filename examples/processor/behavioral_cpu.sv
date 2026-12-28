// A single-clock Harvard core described entirely in behavioral SystemVerilog.
// Instruction address zero occupies the least significant 17 bits of CODE.
module behavioral_cpu #(
    parameter [271:0] CODE = {
        17'h008ab, 17'h010e0, 17'h087d0, 17'h046a0,
        17'h085b0, 17'h10508, 17'h104ff, 17'h00843,
        17'h08244, 17'h08000, 17'h01060, 17'h04340,
        17'h02040, 17'h102f8, 17'h10101, 17'h10001
    }
) (
    input logic clk, reset,
    output logic [7:0] led
);
    logic [3:0] pc;
    logic [7:0] rf [0:7];
    logic [7:0] dmem [0:7];

    wire [16:0] insn = CODE[pc * 17 +: 17];
    wire [2:0] rd = insn[10:8];
    wire [2:0] ra = insn[7:5];
    wire [2:0] rb = insn[4:2];
    wire [7:0] a = rf[ra];
    wire [7:0] b = rf[rb];
    wire [7:0] loaded = dmem[a[2:0]];
    wire [7:0] sum = a + b;
    wire [7:0] writeback = insn[14] ? loaded : (insn[15] ? sum : insn[7:0]);
    wire reg_write = ~reset & (|insn[16:14]);
    wire mem_write = ~reset & insn[13];
    wire taken = insn[11] & (|a);

    // Preserve both memories across reset. All operands are pre-edge values.
    always_ff @(posedge clk) begin
        if (reg_write) rf[rd] <= writeback;
        if (mem_write) dmem[a[2:0]] <= b;
        if (reset) begin
            pc  <= 4'd0;
            led <= 8'd0;
        end else begin
            pc <= taken ? insn[3:0] : pc + 4'd1;
            if (insn[12]) led <= a;
        end
    end
endmodule
