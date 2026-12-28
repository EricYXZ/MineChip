// Twin well display: one static registered 8 by 16 lamp plane. Bit 0 is
// the upper-left pixel; bit 127 is the lower-right. All pixel changes
// require a real SERV word write or synchronous reset.
`default_nettype none
module serv_well8 #(parameter W=4) (
    input wire clk, reset, prog,
    input wire [1:0] slot,
    input wire [3:0] nibble,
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
