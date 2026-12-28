// Alternative physical implementation of serv_falling, with identical
// instructions, register interfaces, MMIO map and visible pixel order.
// The original SERV core executes ADDI, SLLI, SW and JAL.  Two editable
// immediates describe pieces, never whole frames.  No external frame source.
`default_nettype none
module serv_falling_compact #(parameter W=4) (
    input wire clk, reset, prog,
    input wire [1:0] slot,
    input wire [3:0] nibble,
    output reg [23:0] led
);
    reg started;
    always @(posedge clk) started <= 1'b1;
    wire rst = reset | ~started;

    // Programmable instruction fields, with a zero-Q boot image. A write
    // patches one row of ADDI at PC 0 or 40. A CPU reset preserves patches.
    reg [3:0] a0, a1, b0, b1;
    always @(posedge clk) begin
        if (reset && prog) begin
            case (slot)
                2'd0: a0 <= nibble ^ 4'h1;
                2'd1: a1 <= nibble ^ 4'h3;
                2'd2: b0 <= nibble ^ 4'h4;
                2'd3: b1 <= nibble ^ 4'hc;
            endcase
        end
    end
    wire [7:0] shape_a = {a1,a0} ^ 8'h31;
    wire [7:0] shape_b = {b1,b0} ^ 8'hc4;

    wire [31:0] pc, db_addr, db_data;
    wire [3:0] byte_en;
    wire fetch, request, write;
    wire i_ack = fetch;
    wire d_ack = request & ~rst;
    wire rf_read, rf_write;
    wire [4:0] ra, rb, rd;
    wire [W-1:0] reada, readb, wr_bit;
    wire wr_en;
    reg pending;
    always @(posedge clk) pending <= rf_read & ~rst;
    wire rf_ready = (pending | rf_write) & ~rst;

    // The program uses architectural x0 and one full 32-bit x1. Read or
    // update W low bits per active cycle, restoring order after each pass.
    reg [31:0] x1;
    // W=4 requires only four bits for the remaining count 0..8.
    localparam CW = $clog2(32/W + 1);
    reg [CW-1:0] remaining;
    reg use_a, use_b;
    wire active = |remaining;
    wire update = wr_en && rd == 5'd1;
    assign reada = (active && use_a) ? x1[W-1:0] : {W{1'b0}};
    assign readb = (active && use_b) ? x1[W-1:0] : {W{1'b0}};
    always @(posedge clk) begin
        if (rst) begin
            x1 <= 32'b0;
            use_a <= 1'b0;
            use_b <= 1'b0;
            remaining <= {CW{1'b0}};
        end else begin
            if (pending) begin
                use_a <= ra == 5'd1;
                use_b <= rb == 5'd1;
            end
            if (rf_ready) remaining <= 32/W;
            else if (active) remaining <= remaining - 1'b1;
            if (active) x1 <= {update ? wr_bit : x1[W-1:0], x1[31:W]};
        end
    end

    // SLLI x1,x1,4 is one row of motion. Every displayed frame is
    // committed over the native data bus, after the serial ALU has run.
    reg [31:0] instruction;
    always @* begin
        // Split even and odd instruction slots so all stores share the
        // same upper-PC comparison. Preserve the spare ROM words as SLLI.
        if (pc[2]) begin
            case (pc[6:3])
                4'd4: instruction = 32'h10102423;
                4'd10: instruction = 32'hfadff06f;
                default:
                    instruction = pc[6] && (pc[5] || pc[4]) ? 32'h00409093 :
                                  (pc[6] | pc[5]) ? 32'h10102223 : 32'h10102023;
            endcase
        end else begin
            case (pc[6:3])
                4'd0: instruction = {4'b0,shape_a,20'h00093};
                4'd5: instruction = {4'b0,shape_b,20'h00093};
                4'd10: instruction = 32'h10002623;
                default: instruction = 32'h00409093;
            endcase
        end
    end

    reg [7:0] bed;
    wire commit = d_ack && write && (&byte_en) && db_addr[31:4] == 28'h10;
    wire clear = &db_addr[3:2];
    wire land = db_addr[3] && !db_addr[2];
    wire draw = commit && !clear;
    wire overlay = draw && db_addr[2];
    wire sink = commit && clear && (&led[23:20]);
    wire hold = !rst && !(draw || sink);
    always @(posedge clk) begin
        if (rst) bed <= 8'b0;
        else if (commit && land) bed <= db_data[23:16];
        // hold/draw/sink are mutually exclusive. d_ack inhibits draw
        // and sink during reset, so all terms are then zero.
        led <= ({24{hold}} & led) | ({24{draw}} & db_data[23:0]) |
               ({24{sink}} & {led[19:0],4'b0}) | {({8{overlay}} & bed),16'b0};
    end

    serv_top #(.W(W), .WITH_CSR(0), .PRE_REGISTER(1), .RESET_STRATEGY("MINI")) cpu (
        .clk(clk), .i_rst(rst), .i_timer_irq(1'b0),
        .o_rf_rreq(rf_read), .o_rf_wreq(rf_write), .i_rf_ready(rf_ready),
        .o_wreg0(rd), .o_wreg1(), .o_wen0(wr_en), .o_wen1(),
        .o_wdata0(wr_bit), .o_wdata1(),
        .o_rreg0(ra), .o_rreg1(rb), .i_rdata0(reada), .i_rdata1(readb),
        .o_ibus_adr(pc), .o_ibus_cyc(fetch),
        .i_ibus_rdt(instruction), .i_ibus_ack(i_ack),
        .o_dbus_adr(db_addr), .o_dbus_dat(db_data), .o_dbus_sel(byte_en),
        .o_dbus_we(write), .o_dbus_cyc(request),
        .i_dbus_rdt(32'b0), .i_dbus_ack(d_ack),
        .o_ext_funct3(), .i_ext_ready(1'b0), .i_ext_rd(32'b0),
        .o_ext_rs1(), .o_ext_rs2(), .o_mdu_valid()
    );
endmodule
`default_nettype wire
