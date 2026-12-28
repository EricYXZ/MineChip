// Two closed-loop SERV boards sharing the same unmodified RV32I core.
// Only the clock and synchronous reset come from outside the board.
`default_nettype none
module serv_beacon(input wire clk, reset, output wire [7:0] led, output wire beat);
    serv_board #(.COUNTER(0)) board(.clk(clk), .reset(reset), .led(led), .beat(beat));
endmodule

module serv_counter(input wire clk, reset, output wire [7:0] led, output wire beat);
    serv_board #(.COUNTER(1)) board(.clk(clk), .reset(reset), .led(led), .beat(beat));
endmodule

module serv_board #(parameter COUNTER=0) (
    input wire clk, reset,
    output reg [7:0] led,
    output reg beat
);
    // The RedstoneEDA release image supplies a verified all-zero Q bank.
    // SERV MINI requires a reset edge before fetching its first instruction.
    reg started;
    always @(posedge clk) started <= 1'b1;
    wire rst = reset | ~started;

    wire [31:0] pc, db_addr, db_data;
    wire [3:0] byte_en;
    wire fetch, request, write;
    wire i_ack = fetch;
    wire d_ack = request & ~rst;
    wire rf_read, rf_write;
    wire [4:0] ra, rb, rd;
    wire reada, readb, wr_en, wr_bit;
    reg pending;
    always @(posedge clk)
        pending <= rf_read & ~rst;
    wire rf_ready = (pending | rf_write) & ~rst;

    // Four real instructions, mirrored every 16 bytes on the instruction bus.
    reg [31:0] instruction;
    generate if (COUNTER) begin : program_counter
        always @* begin
            case (pc[3:2])
                2'd0: instruction = 32'h0a500093;  // addi x1,x0,165
                2'd1: instruction = 32'h10102023;  // sw   x1,256(x0)
                2'd2: instruction = 32'h01108093;  // addi x1,x1,17
                2'd3: instruction = 32'hff9ff06f;  // jal  x0,-8
            endcase
        end
    end else begin : program_beacon
        always @* begin
            case (pc[3:2])
                2'd0: instruction = 32'h68002a23;  // sw   x0,1684(x0)
                2'd1: instruction = 32'h56002423;  // sw   x0,1384(x0)
                2'd2: instruction = 32'h4e002823;  // sw   x0,1264(x0)
                2'd3: instruction = 32'hff5ff06f;  // jal  x0,-12
            endcase
        end
    end endgenerate

    generate if (COUNTER) begin : rf
        // One full 32-bit general register, both serial read ports. A shift
        // reads its low bit before writing or recirculating that same bit.
        // A 32-bit pass restores the register's natural orientation.
        reg [31:0] x1;
        reg [5:0] remaining;
        reg use_a, use_b;
        wire active = |remaining;
        wire update = wr_en && rd == 5'd1;
        assign reada = active & use_a & x1[0];
        assign readb = active & use_b & x1[0];
        always @(posedge clk) begin
            if (rst) begin
                x1 <= 32'b0;
                use_a <= 1'b0;
                use_b <= 1'b0;
                remaining <= 6'b0;
            end else begin
                if (pending) begin
                    use_a <= ra == 5'd1;
                    use_b <= rb == 5'd1;
                end
                if (rf_ready) remaining <= 6'd32;
                else if (active) remaining <= remaining - 6'd1;
                if (active) x1 <= {update ? wr_bit : x1[0], x1[31:1]};
            end
        end
    end else begin : rf_zero
        // The beacon program uses only architectural x0.
        assign reada = 1'b0;
        assign readb = 1'b0;
    end endgenerate

    // Beacon decodes the word address in the 0x400..0x7ff display aperture.
    // Counter writes the low byte of an actual x1 store at MMIO address 0x100.
    wire select_led = COUNTER ? db_addr == 32'h100 : db_addr[31:10] == 22'd1;
    wire commit = d_ack && write && (&byte_en) && select_led;
    always @(posedge clk) begin
        if (rst) begin
            led <= 8'b0;
            beat <= 1'b0;
        end else begin
            if (i_ack) beat <= ~beat;
            if (commit) led <= COUNTER ? db_data[7:0] : db_addr[9:2];
        end
    end

    serv_top #(.W(1), .WITH_CSR(0), .PRE_REGISTER(1), .RESET_STRATEGY("MINI")) cpu (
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
