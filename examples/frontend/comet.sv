// COMET: a small programmed eight-bit lamp controller.
// q[10:8] is the PC, q[7:0] the accumulator. All eleven bits are probeable.
// The ROM words contain a 3-bit opcode and a 3-bit literal or absolute target.
module comet_rom(input wire [2:0] pc, output logic [5:0] word);
  localparam [2:0] LDI=0, ROL=1, ROR=2, INV=3, BPL=4, BEV=5, BMI=6, JMP=7;
  always_comb begin
    case (pc)
      3'd0: word = {LDI,3'd1};  // seed a single light
      3'd1: word = {ROL,3'd0};
      3'd2: word = {BPL,3'd1};  // loop until the leftmost bit lights
      3'd3: word = {ROR,3'd0};
      3'd4: word = {BEV,3'd3};  // loop until the rightmost bit lights
      3'd5: word = {INV,3'd0};  // reverse the contrast
      3'd6: word = {ROL,3'd0};
      3'd7: word = {BMI,3'd6};  // sweep a dark spot, then wrap the PC
    endcase
  end
endmodule

module comet(
  input wire clk, reset, run,
  output logic [10:0] q
);
  localparam [2:0] LDI=0, ROL=1, ROR=2, INV=3, BPL=4, BEV=5, BMI=6, JMP=7;
  wire [2:0] pc = q[10:8];
  wire [7:0] a = q[7:0];
  wire [5:0] instruction;
  comet_rom firmware(.pc(pc), .word(instruction));
  wire [2:0] op = instruction[5:3];
  wire [2:0] imm = instruction[2:0];
  logic [7:0] result;
  logic jump;
  always_comb begin
    result = a;
    jump = 1'b0;
    case (op)
      LDI: result = {5'b0,imm};
      ROL: result = {a[6:0],a[7]};
      ROR: result = {a[0],a[7:1]};
      INV: result = ~a;
      BPL: jump = !a[7];
      BEV: jump = !a[0];
      BMI: jump = a[7];
      JMP: jump = 1'b1;
    endcase
  end
  wire [2:0] target = jump ? imm : (pc + 3'd1);
  always_ff @(posedge clk) begin
    if (reset) q <= 11'b0;
    else if (run) q <= {target,result};
  end
endmodule
