// Micro8, a single-cycle Harvard machine. All register and memory writes
// use the same rising edge. Firmware address 0 occupies CODE[16:0].
module micro8 #(
    parameter [271:0] CODE = {
        17'h008ab, 17'h010e0, 17'h087d0, 17'h046a0, // F..C, reverse sweep
        17'h085b0, 17'h10508, 17'h104ff, 17'h00843, // B..8
        17'h08244, 17'h08000, 17'h01060, 17'h04340, // 7..4
        17'h02040, 17'h102f8, 17'h10101, 17'h10001  // 3..0, forward sweep
    }
) (
    input wire clk, reset,
    output reg [7:0] led
);
    reg [3:0] pc;
    wire [16:0] insn;
    rededa_rom #(.DEPTH(16), .WIDTH(17), .INIT(CODE)) imem(
        .addr(pc), .data(insn)
    );

    // One-hot control bits 16..11 select LDI, ADD, LD, ST, OUT, BNZ.
    // Destination is [10:8]. Read A and B are [7:5] and [4:2].
    // LDI uses [7:0] instead of read indices. BNZ targets [3:0].
    wire [2:0] rd = insn[10:8];
    wire [2:0] ra = insn[7:5];
    wire [2:0] rb = insn[4:2];
    wire [7:0] a, b, loaded;
    wire [7:0] sum = a + b;
    wire [7:0] writeback = insn[14] ? loaded : (insn[15] ? sum : insn[7:0]);
    wire reg_write = ~reset & (|insn[16:14]);
    wire mem_write = ~reset & insn[13];
    wire taken = insn[11] & (|a);

    // Two coherent copies provide independent read ports. R0 is writable.
    rededa_sram_1r1w #(.DEPTH(8), .WIDTH(8)) rf_a(
        .clk(clk), .we(reg_write), .waddr(rd), .din(writeback),
        .raddr(ra), .dout(a)
    );
    rededa_sram_1r1w #(.DEPTH(8), .WIDTH(8)) rf_b(
        .clk(clk), .we(reg_write), .waddr(rd), .din(writeback),
        .raddr(rb), .dout(b)
    );
    rededa_sram #(.DEPTH(8), .WIDTH(8)) dmem(
        .clk(clk), .we(mem_write), .addr(a[2:0]), .din(b), .dout(loaded)
    );

    // Reset restarts the program but deliberately preserves the memory arrays.
    always @(posedge clk) begin
        if (reset) begin
            pc <= 4'd0;
            led <= 8'd0;
        end else begin
            pc <= taken ? insn[3:0] : pc + 4'd1;
            if (insn[12]) led <= a;
        end
    end
endmodule
