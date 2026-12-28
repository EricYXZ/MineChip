// Six-bit word addresses. Invalid or out-of-page fetches become ADDI x0,x0,0.
// All 32 contact bits participate in decoding. No firmware word is assumed.
`default_nettype none
module snake_profile(
    input wire [31:0] raw,
    input wire [5:0] pc_word,
    output wire [31:0] instruction
);
    wire regs = raw[11:9] == 3'b000 && raw[19:17] == 3'b000;
    wire alu = regs && raw[14:12] == 3'b000;
    wire addi_ok = alu && raw[6:0] == 7'h13;
    wire add_ok = alu && raw[6:0] == 7'h33 && raw[31:22] == 10'b0;
    wire lw_ok = raw[6:0] == 7'h03 && raw[11:9] == 3'b0 && (|raw[8:7]) &&
                 raw[21:12] == 10'h002 && raw[31:23] == 9'h020;
    wire sw_ok = raw[6:0] == 7'h23 && raw[19:12] == 8'h02 &&
                 raw[31:22] == 10'h040 && raw[11:10] == 2'b01 && raw[8:7] == 2'b00;
    // A negative displacement must carry out of the six-bit sum; a
    // positive one must not. Reject misaligned and non-sign-extended JAL.
    wire [6:0] sum = {1'b0,pc_word} + {1'b0,raw[27:22]};
    wire jal_ok = raw[11:0] == 12'h06f && !raw[21] &&
                  raw[31:28] == {4{raw[31]}} && raw[20:12] == {9{raw[31]}} &&
                  sum[6] == raw[31];
    wire [4:0] rd = {3'b0,raw[8:7]};
    wire [4:0] a = {3'b0,raw[16:15]};
    wire [4:0] b = {3'b0,raw[21:20]};
    assign instruction =
        addi_ok ? {raw[31:20],a,3'b000,rd,7'h13} :
        add_ok  ? {7'b0,b,a,3'b000,rd,7'h33} :
        lw_ok   ? {9'h020,raw[22],10'h002,rd,7'h03} :
        sw_ok   ? {7'h08,b,8'h02,2'b01,raw[9],2'b0,7'h23} :
        jal_ok  ? {{4{raw[31]}},raw[27:22],1'b0,{9{raw[31]}},5'b0,7'h6f} :
                  32'h00000013;
endmodule
`default_nettype wire
