// Small Harvard accumulator processor. Reset is synchronous and does not
// erase RAM. The packaged program bootstraps both inputs before the first LD.
// Bits 9..4 are JMP, ST, OUT, ADD, LD and immediate. Bits 3..0 are operand.
// The rightmost instruction is at address 0. W >= 4, 2 <= LEN <= 16.
module fib_cpu #(
    parameter integer W = 8,
    parameter integer LEN = 12,
    parameter [10*LEN-1:0] CODE = {
        10'h203, 10'h080, 10'h101, 10'h022,   // JMP 3, OUT, ST 1, LD 2
        10'h100, 10'h021, 10'h102, 10'h041,   // ST 0, LD 1, ST 2, ADD 1
        10'h020, 10'h101, 10'h100, 10'h031    // LD 0, ST 1, ST 0, LDI 1
    }
) (
    input wire clk, reset,
    output reg [W-1:0] led
);
    reg [3:0] pc;
    reg [W-1:0] acc;
    wire [9:0] op;
    wire [W-1:0] rd;
    wire [W-1:0] literal = op[3:0];
    rededa_rom #(.DEPTH(LEN), .WIDTH(10), .INIT(CODE)) imem(
        .addr(pc[$clog2(LEN)-1:0]), .data(op)
    );
    rededa_sram #(.DEPTH(3), .WIDTH(W)) dmem(
        .addr(op[1:0]), .clk(clk), .we(op[8] & ~reset), .din(acc), .dout(rd)
    );
    always @(posedge clk) begin
        if (reset) begin
            pc <= 4'd0;
            acc <= 0;
            led <= 0;
        end else begin
            pc <= op[9] ? op[3:0] : pc + 4'd1;
            if (op[7]) led <= acc;
            if (op[6]) acc <= acc + rd;
            else if (op[5]) acc <= op[4] ? literal : rd;
        end
    end
endmodule
