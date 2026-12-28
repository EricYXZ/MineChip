// MineChip Snake. Row-major lamps, bit 0 is at the upper left. The CPU
// reads its old head and the joystick through separate Wishbone loads,
// performs the signed displacement ADD and writes a new head coordinate.
// No sprite RAM is scanned. The lamp plane itself is the occupancy map.
`default_nettype none
module vex_snake (
    input wire reset, pause, up, right, down, left, wrap, seed,
    input wire clk,
    input wire [31:0] rom_data,
    output reg [255:0] led
);
    reg started;
    always @(posedge clk) started <= 1'b1;
    wire rst = reset | ~started;
    wire [29:0] pc_word, data_word;
    wire [31:0] instruction, db_data;
    wire [3:0] byte_en;
    wire i_cycle, i_strobe, d_cycle, d_strobe, write;
    wire fetch = i_cycle && i_strobe;
    wire request = d_cycle && d_strobe;
    wire [31:0] db_addr = {data_word,2'b00};
    snake_profile guard (.raw(rom_data), .pc_word(pc_word[5:0]), .instruction(instruction));

    reg [7:0] head, tail, food;
    reg [4:0] span;              // length minus two. A full trail has 32 cells.
    reg [59:0] trail;            // two bits per link, newest in bits 1:0
    reg [1:0] chosen;
    reg blocked, growing, alive, dead, won;

    // 0 east, 1 south, 2 west, 3 north. Only a perpendicular turn
    // changes the last committed heading. Opposite inputs cannot reverse.
    wire [1:0] heading = trail[1:0];
    wire vertical = heading[0];
    wire [1:0] turn = vertical ? (left ? 2'd2 : right ? 2'd0 : heading)
                               : (up ? 2'd3 : down ? 2'd1 : heading);
    wire border = turn[0] ? (turn[1] ? !(|head[7:4]) : &head[7:4])
                          : (turn[1] ? !(|head[3:0]) : &head[3:0]);
    wire [7:0] delta = turn[0] ? (turn[1] ? 8'hf0 : 8'd16)
                     : turn[1] ? (border ? 8'd15 : 8'hff)
                               : (border ? 8'hf1 : 8'd1);
    wire [31:0] data_in = {24'b0, data_word[0] ? delta : head};
    wire d_ack = request && !rst && !pause && !growing && !dead && !won;
    wire transfer = d_ack && (&byte_en);
    wire sample = transfer && !write && db_addr == 32'h104;
    wire boot = transfer && write && db_addr == 32'h10c;
    wire advance = transfer && write && db_addr == 32'h108 && alive;
    wire [7:0] next_head = db_data[7:0];

    // The trail shifts only on a CPU commit. Drop the oldest link when
    // moving the tail. On growth retain that link for the next step.
    wire [5:0] link_bit = {span,1'b0};
    wire [63:0] links = {4'd0,trail};
    wire [1:0] oldest = {links[link_bit | 6'd1],links[link_bit]};
    wire [3:0] tx = tail[3:0] + (oldest[1] ? 4'd15 : 4'd1);
    wire [3:0] ty = tail[7:4] + (oldest[1] ? 4'd15 : 4'd1);
    wire [7:0] next_tail = oldest[0] ? {ty,tail[3:0]} : {tail[7:4],tx};

    // One read port serves both collision detection and food placement.
    // A successful store that eats a fruit arms an internal read/modify
    // transaction. Stall the bus until the lamp for a free cell is set.
    wire [7:0] point = growing ? food : next_head;
    wire occupied;
    wire eat = next_head == food;
    wire collision = blocked || (occupied && !eat && (next_head != tail));
    wire step_ok = advance && !collision;
    wire die = advance && collision;
    wire plant = growing && !occupied;
    wire grow = step_ok && eat;
    wire finish = grow && (span == 5'd29);
    wire draw = step_ok || plant;
    wire erase = step_ok && !eat;
    // Share the one-hot row/column decode between collision read and lamp write.
    wire [15:0] set_row, clear_row;
    wire [15:0] set_col, clear_col;
    generate
        for (genvar r=0; r<16; r=r+1) begin : pred_row
            assign set_row[r] = point[7:4] == r;
            assign clear_row[r] = tail[7:4] == r;
        end
        for (genvar c=0; c<16; c=c+1) begin : pred_col
            assign set_col[c] = point[3:0] == c;
            assign clear_col[c] = tail[3:0] == c;
        end
    endgenerate
    wire [255:0] set_mask, clear_mask, selected;
    assign occupied = |(led & selected);
    generate
        for (genvar n = 0; n < 256; n = n + 1) begin : matrix
            assign selected[n] = set_row[n/16] && set_col[n%16];
            assign set_mask[n] = draw && selected[n];
            assign clear_mask[n] = erase && clear_row[n/16] && clear_col[n%16];
        end
    endgenerate
    // 37 or 53 selects the next target. A collision advances by 17,
    // relatively prime to 256. At the goal at least 224 cells are free.
    wire [7:0] next_fruit = food + (seed ? 8'd53 : 8'd37);
    wire [255:0] initial_led = seed ? 256'h0000000000000000000000000000000000700000004000000000000000000000
                                    : 256'h0000000000000000000000000000000001700000000000000000000000000000;
    always @(posedge clk) begin
        if (rst || boot) begin
            head <= 8'd118;
            tail <= 8'd116;
            food <= seed ? 8'd86 : 8'd120;
            trail <= 60'd0;
            span <= 5'd1;
            chosen <= 2'd0;
            blocked <= 1'b0;
            alive <= boot;
            dead <= 1'b0;
            won <= 1'b0;
            growing <= 1'b0;
        end else begin
            if (sample) begin
                chosen <= turn;
                blocked <= !wrap && border;
            end
            if (die || finish) begin
                dead <= die;
                won <= finish;
                alive <= 1'b0;
            end
            if (step_ok) begin
                head <= next_head;
                trail <= {trail[57:0],chosen};
                if (eat) begin
                    span <= span + 5'd1;
                    growing <= !finish;
                    food <= next_fruit;
                end else tail <= next_tail;
            end
            if (growing) begin
                if (occupied) food <= food + 8'd17;
                else growing <= 1'b0;
            end
        end
        if (rst) led <= 256'b0;
        else if (boot) led <= initial_led;
        else led <= (led & ~clear_mask) | set_mask;
    end

    VexRiscv cpu (
        .externalResetVector(32'b0), .timerInterrupt(1'b0), .softwareInterrupt(1'b0),
        .externalInterruptArray(32'b0), .clk(clk), .reset(rst),
        .iBusWishbone_CYC(i_cycle), .iBusWishbone_STB(i_strobe), .iBusWishbone_ACK(fetch),
        .iBusWishbone_WE(), .iBusWishbone_ADR(pc_word), .iBusWishbone_DAT_MISO(instruction),
        .iBusWishbone_DAT_MOSI(), .iBusWishbone_SEL(), .iBusWishbone_ERR(1'b0),
        .iBusWishbone_CTI(), .iBusWishbone_BTE(),
        .dBusWishbone_CYC(d_cycle), .dBusWishbone_STB(d_strobe), .dBusWishbone_ACK(d_ack),
        .dBusWishbone_WE(write), .dBusWishbone_ADR(data_word), .dBusWishbone_DAT_MISO(data_in),
        .dBusWishbone_DAT_MOSI(db_data), .dBusWishbone_SEL(byte_en), .dBusWishbone_ERR(1'b0),
        .dBusWishbone_CTI(), .dBusWishbone_BTE()
    );
endmodule
`default_nettype wire
