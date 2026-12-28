// Original two-word, two-bit serial stack. One positive edge per bit.
// Priority for simultaneous requests: reset, push, add, nand. Legal
// transfers use a single opcode for two consecutive enabled cycles.
// q[0] first: TOP[0:1], NEXT[0:1], carry, phase, top_valid, next_valid.
module serial_stack(
    input clk, reset, push, add, nand_op, literal,
    output logic [7:0] q
);
    wire take = push & ~q[7];
    wire arith = ~push & q[7] & (add | nand_op);
    wire shift = take | arith;
    wire half = q[0] ^ q[2];
    wire bit_sum = half ^ q[4];
    wire bit_carry = (q[0] & q[2]) | (half & q[4]);
    wire bit_result = add ? bit_sum : ~(q[0] & q[2]);
    wire [7:0] step = {
        q[5] ? (take & q[6]) : q[7],
        q[6] | q[5],
        ~q[5],
        arith & add & ~q[5] & bit_carry,
        take ? q[0] : q[2],
        q[3],
        take ? literal : bit_result,
        q[1]
    };
    always_ff @(posedge clk)
        q <= reset ? 8'b0 : (shift ? step : q);
endmodule
