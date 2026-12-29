// Four 6-bit instructions. The top two bits choose LDI, ADD, OUT or JMP.
// This image loads 1 once, then adds 2, updates the peripheral and jumps to 1.
module nibble_cpu #(
    parameter [23:0] PROGRAM = {6'b110001,6'b100000,6'b010010,6'b000001}
) (
    input logic clk, reset,
    output logic [3:0] port
);
    logic [1:0] pc;
    logic [3:0] acc;
    wire [5:0] insn = PROGRAM[pc * 6 +: 6];
    always_ff @(posedge clk) begin
        if (reset) begin
            pc <= 0;
            acc <= 0;
            port <= 0;
        end else begin
            pc <= insn[5:4] == 3 ? insn[1:0] : pc + 1'b1;
            case (insn[5:4])
                0: acc <= insn[3:0];
                1: acc <= acc + insn[3:0];
                2: port <= acc;
                default: acc <= acc;
            endcase
        end
    end
endmodule
