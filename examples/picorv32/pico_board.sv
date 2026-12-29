// Autonomous PicoRV32 board. All storage powers up at zero.
// Ports in physical switch order. A held request completes on the first
// rising edge with stall low. A synchronous reset cancels pending writes.
module pico_board (
    input wire clk, reset, prog, boot_ram, stall,
    input wire [3:0] nibble,
    output wire [23:0] panel
);
    reg started = 0;
    reg ram_mode;
    wire resetn = started && !reset;
    wire trap, valid, instr;
    wire [31:0] addr, wdata;
    wire [3:0] wstrb;
    wire [31:0] rdata;
    wire ready = !stall;
    wire transfer = resetn && valid && ready;
    wire store = transfer && !instr && |wstrb;

    picorv32_redstone cpu (
        .clk(clk), .resetn(resetn), .trap(trap),
        .mem_valid(valid), .mem_instr(instr), .mem_ready(ready),
        .mem_addr(addr), .mem_wdata(wdata), .mem_wstrb(wstrb), .mem_rdata(rdata)
    );

    // Byte addresses 0x000..0x0ff: boot ROM. In RAM mode the first
    // 32 bytes map to scratch RAM instead. Out-of-range fetches trap.
    wire [31:0] rom;
    program_rom firmware(.addr(addr[7:2]), .data(rom));
    reg [31:0] ram [0:7];
    wire [31:0] word = ram[addr[4:2]];
    wire scratch = addr[31:5] == 27'd8 || (ram_mode && addr[31:5] == 0);
    wire led_port = addr == 32'h200;
    reg [15:0] led;
    assign rdata = scratch ? word :
                   !ram_mode && addr[31:8] == 0 ? rom :
                   led_port ? {16'b0, led} :
                   addr == 32'h204 ? {28'b0, nibble} : 32'b0;

    // While held in reset, shift one nibble per edge, least significant
    // first. Commit only whole words. Reset without prog rewinds the loader.
    reg [5:0] cursor;
    reg [27:0] serial;
    wire [31:0] mask = {{8{wstrb[3]}}, {8{wstrb[2]}}, {8{wstrb[1]}}, {8{wstrb[0]}}};
    wire [31:0] merged = (mask & wdata) | (~mask & word);
    wire commit = reset && prog && cursor[2:0] == 7;
    wire [2:0] index = commit ? cursor[5:3] : addr[4:2];
    always @(posedge clk) begin
        started <= 1;
        if (!resetn)
            ram_mode <= boot_ram;
        if (reset && prog) begin
            cursor <= cursor + 1;
            serial <= {nibble, serial[27:4]};
        end else begin
            cursor <= 0;
            serial <= 0;
        end
        if (commit || (store && scratch))
            ram[index] <= commit ? {nibble, serial} : merged;
    end

    reg beat, active;
    reg [3:0] fetch_word;
    always @(posedge clk) begin
        active <= resetn;
        if (!resetn) begin
            beat <= 0;
            fetch_word <= 0;
            led <= 0;
        end else begin
            if (transfer && instr) begin
                beat <= !beat;
                fetch_word <= addr[5:2];
            end
            if (store && led_port) begin
                if (wstrb[0]) led[7:0] <= wdata[7:0];
                if (wstrb[1]) led[15:8] <= wdata[15:8];
            end
        end
    end

    // North-facing 4 x 6 MineChip panel, index 0 at upper left.
    assign panel[3:0] = {beat, active, ram_mode, trap};
    assign panel[7:4] = {fetch_word[0], fetch_word[1], fetch_word[2], fetch_word[3]};
    genvar bit_index;
    generate
        for (bit_index = 0; bit_index < 16; bit_index = bit_index + 1) begin : output_bus
            assign panel[8 + bit_index] = led[15 - bit_index];
        end
    endgenerate
endmodule
