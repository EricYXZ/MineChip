// Only the clock and eight physical switches drive the board. An unmodified
// upstream PicoRV32 samples the same responses. Compare the request even
// during stalls and all architectural register writes before every edge.
`timescale 1ns/1ps
module bench;
    reg clk = 0;
    reg [7:0] pins;
    wire [23:0] panel;
    pico_board dut(.clk(clk), .reset(pins[0]), .prog(pins[1]),
        .boot_ram(pins[2]), .stall(pins[3]), .nibble(pins[7:4]), .panel(panel));

    wire trap, valid, instr;
    wire [31:0] addr, wdata;
    wire [3:0] wstrb;
    picorv32 #(
        .ENABLE_REGS_DUALPORT(0), .ENABLE_COUNTERS(0), .ENABLE_COUNTERS64(0),
        .REGS_INIT_ZERO(1)
    ) original (
        .clk(clk), .resetn(dut.resetn), .trap(trap),
        .mem_valid(valid), .mem_instr(instr), .mem_ready(dut.ready),
        .mem_addr(addr), .mem_wdata(wdata), .mem_wstrb(wstrb), .mem_rdata(dut.rdata),
        .pcpi_wr(1'b0), .pcpi_rd(32'b0), .pcpi_wait(1'b0), .pcpi_ready(1'b0), .irq(32'b0)
    );

    wire rd_write = original.cpuregs_write && |original.latched_rd;
    wire board_write = dut.cpu.cpuregs_write && |dut.cpu.latched_rd;
    integer cycle, driver, n;
    // state.vh is generated from MineChip's retained RTL names. Only the
    // redstone implementation receives this explicit all-zero power-up.
    `include "state.vh"
    initial begin
        driver = $fopen("pins.hex", "r");
        if (driver == 0) $fatal(1, "cannot open pins.hex");
        cycle = 0;
        while ($fscanf(driver, "%h", pins) == 1) begin
            cycle = cycle + 1;
            #5;
            if (dut.resetn) begin
                if ((^{valid, trap, rd_write}) === 1'bx ||
                    {valid, trap, rd_write} !== {dut.valid, dut.trap, board_write})
                    $fatal(1, "control differs at %0d", cycle);
                if (valid && ((^{instr, addr, wstrb}) === 1'bx ||
                    {instr, addr, wstrb} !== {dut.instr, dut.addr, dut.wstrb}))
                    $fatal(1, "request differs at %0d", cycle);
                if (valid && |wstrb && ((^wdata) === 1'bx || wdata !== dut.wdata))
                    $fatal(1, "store differs at %0d", cycle);
                if (rd_write && ((^{original.latched_rd, original.cpuregs_wrdata}) === 1'bx ||
                        original.latched_rd !== dut.cpu.latched_rd ||
                        original.cpuregs_wrdata !== dut.cpu.cpuregs_wrdata))
                    $fatal(1, "writeback differs at %0d", cycle);
            end
            clk = 1;
            #5;
            for (n = 1; n < 32; n = n + 1)
                if (original.cpuregs[n] !== dut.cpu.cpuregs[n])
                    $fatal(1, "x%0d differs at %0d", n, cycle);
            if ((^panel) === 1'bx || (^state) === 1'bx)
                $fatal(1, "unknown lamp / Q after %0d", cycle);
            $display("EDGE %0d %024b %b", cycle, panel, state);
            clk = 0;
        end
        $fclose(driver);
        $display("PASS %0d", cycle);
    end
endmodule
