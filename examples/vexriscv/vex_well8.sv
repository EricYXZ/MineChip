// Twin well display: one static registered 8 by 16 lamp plane. Bit 0 is
// the upper-left pixel; bit 127 is the lower-right. All pixel changes
// require a real VexRiscv word write or synchronous reset.
`default_nettype none
module vex_well8 (
    input wire reset, prog,
    input wire [1:0] slot,
    input wire [3:0] nibble,
    input wire clk,
    output reg [127:0] led
);
    reg started;
    always @(posedge clk) started <= 1'b1;
    wire rst = reset | ~started;

    // Programmable instruction fields, with a zero-Q boot image. A write
    // patches one row of ADDI at PC 0 or 64. A CPU reset preserves patches.
    reg [3:0] a0, a1, b0, b1;
    always @(posedge clk) begin
        if (reset && prog) begin
            case (slot)
                2'd0: a0 <= nibble ^ 4'h3;
                2'd1: a1 <= nibble ^ 4'hf;
                2'd2: b0 <= nibble ^ 4'hc;
                2'd3: b1 <= nibble ^ 4'hf;
            endcase
        end
    end
    // With reset low, prog selects live steering instead of programming.
    // Each slot switch mirrors one upper row at the next ADDI fetch only.
    wire [3:0] top_a = a0 ^ 4'h3;
    wire [3:0] top_b = b0 ^ 4'hc;
    wire steer = prog && !reset;
    wire [3:0] upper_a = steer && slot[0] ? {top_a[0],top_a[1],top_a[2],top_a[3]} : top_a;
    wire [3:0] upper_b = steer && slot[1] ? {top_b[0],top_b[1],top_b[2],top_b[3]} : top_b;
    wire [7:0] shape_a = {a1 ^ 4'hf,upper_a};
    wire [7:0] shape_b = {b1 ^ 4'hf,upper_b};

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

    // 35 instructions. ROM slots 2..15 and 19..32 are repeated stores.
    // No image is stored in the ROM; each half-well shifts only when the
    // processor commits a corresponding command to the external data bus.
    reg [31:0] instruction;
    always @* begin
        case (pc[7:2])
            6'd0:  instruction = {4'b0,shape_a,20'h00093}; // addi x1,x0,A
            6'd1:  instruction = 32'h10102023; // sw x1,256(x0)
            6'd16: instruction = {4'b0,shape_b,20'h00093}; // addi x1,x0,B
            6'd17: instruction = 32'h00409093; // slli x1,x1,4
            6'd18: instruction = 32'h10102423; // sw x1,264(x0)
            6'd33: instruction = 32'h10002823; // sw x0,272(x0)
            6'd34: instruction = 32'hf79ff06f; // jal x0,-136
            default: instruction = (pc[7] || pc[6]) ? 32'h10002623 : 32'h10002223;
        endcase
    end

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
