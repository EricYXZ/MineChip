// Twin well display: one static registered 8 by 16 lamp plane. Bit 0 is
// the upper-left pixel; bit 127 is the lower-right. All pixel changes
// require a real VexRiscv word write or synchronous reset.
`default_nettype none
module vex_rom8 (
    input wire reset, prog,
    input wire [1:0] slot,
    input wire [3:0] nibble,
    input wire clk,
    output reg [127:0] led
);
    reg started;
    always @(posedge clk) started <= 1'b1;
    wire rst = reset | ~started;

    // Four independent patch nibbles. No valid bit is set at power-on.
    // A synchronous reset alone does not erase the player's program.
    reg [3:0] a0, a1, b0, b1;
    reg [3:0] patch_valid;
    always @(posedge clk) begin
        if (reset && prog) begin
            case (slot)
                2'd0: begin a0 <= nibble; patch_valid[0] <= 1'b1; end
                2'd1: begin a1 <= nibble; patch_valid[1] <= 1'b1; end
                2'd2: begin b0 <= nibble; patch_valid[2] <= 1'b1; end
                2'd3: begin b1 <= nibble; patch_valid[3] <= 1'b1; end
            endcase
        end
    end

    wire [31:0] pc, db_addr, db_data;
    wire [3:0] byte_en;

    wire [29:0] pc_word, data_word;
    assign pc = {pc_word,2'b00};
    assign db_addr = {data_word,2'b00};
    // Wishbone uses word addresses. Both independent ports acknowledge
    // an active CYC and STB together; only the data port can update lamps.
    wire i_cycle, i_strobe, d_cycle, d_strobe, write;
    wire fetch = i_cycle && i_strobe;
    wire request = d_cycle && d_strobe;
    wire d_ack = request && !rst;

    wire [31:0] rom_data;
    program_rom imem(.addr(pc_word[5:0]), .data(rom_data));
    // Address the two ADDI immediates by word index. Opcode, register
    // fields, other immediate bits and all non-patch words come from ROM.
    wire is_a = pc_word[5:0] == 6'd0;
    wire is_b = pc_word[5:0] == 6'd16;
    wire patch_lo = (is_a && patch_valid[0]) || (is_b && patch_valid[2]);
    wire patch_hi = (is_a && patch_valid[1]) || (is_b && patch_valid[3]);
    wire [3:0] lo = patch_lo ? (is_a ? a0 : b0) : rom_data[23:20];
    wire [3:0] hi = patch_hi ? (is_a ? a1 : b1) : rom_data[27:24];
    wire mirror = prog && !reset && ((is_a && slot[0]) || (is_b && slot[1]));
    wire [3:0] top_row = mirror ? {lo[0],lo[1],lo[2],lo[3]} : lo;
    wire [31:0] instruction = {rom_data[31:28],hi,top_row,rom_data[19:0]};

    // Real, aligned word stores in the display aperture. The bottom row
    // advances both halves only if all eight cells have been filled.
    wire commit = d_ack && write && (&byte_en) && db_addr[31:5] == 27'h8;
    wire load_a = commit && db_addr[4:2] == 3'd0;
    wire load_b = commit && db_addr[4:2] == 3'd2;
    wire sink = commit && db_addr[4:2] == 3'd4 && (&led[127:120]);
    wire fall_a = sink || (commit && db_addr[4:2] == 3'd1);
    wire fall_b = sink || (commit && db_addr[4:2] == 3'd3);
    wire keep_a = !rst && !load_a && !fall_a;
    wire keep_b = !rst && !load_a && !load_b && !fall_b;
    wire [7:0] keep_mask = {{4{keep_b}},{4{keep_a}}};
    wire [7:0] fall_mask = {{4{fall_b}},{4{fall_a}}};
    wire [15:0] fresh = {({4{load_b}} & db_data[11:8]),({4{load_a}} & db_data[7:4]),
                         ({4{load_b}} & db_data[7:4]), ({4{load_a}} & db_data[3:0])};
    always @(posedge clk) begin
        led <= (led & {16{keep_mask}}) |
               ({led[119:0],8'b0} & {16{fall_mask}}) | {112'b0,fresh};
    end

    VexRiscv cpu (
        .externalResetVector(32'b0), .timerInterrupt(1'b0), .softwareInterrupt(1'b0),
        .externalInterruptArray(32'b0), .clk(clk), .reset(rst),
        .iBusWishbone_CYC(i_cycle), .iBusWishbone_STB(i_strobe), .iBusWishbone_ACK(fetch),
        .iBusWishbone_WE(), .iBusWishbone_ADR(pc_word), .iBusWishbone_DAT_MISO(instruction),
        .iBusWishbone_DAT_MOSI(), .iBusWishbone_SEL(), .iBusWishbone_ERR(1'b0),
        .iBusWishbone_CTI(), .iBusWishbone_BTE(),
        .dBusWishbone_CYC(d_cycle), .dBusWishbone_STB(d_strobe), .dBusWishbone_ACK(d_ack),
        .dBusWishbone_WE(write), .dBusWishbone_ADR(data_word), .dBusWishbone_DAT_MISO(32'b0),
        .dBusWishbone_DAT_MOSI(db_data), .dBusWishbone_SEL(byte_en), .dBusWishbone_ERR(1'b0),
        .dBusWishbone_CTI(), .dBusWishbone_BTE()
    );
endmodule
`default_nettype wire
