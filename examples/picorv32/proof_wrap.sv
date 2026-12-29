// Independent proof boundary. Share all bus inputs, even on idle cycles.
// The proof cuts state only after elaborating each core separately.
module pico_wrap (
    input wire clk, resetn, mem_ready,
    input wire [31:0] mem_rdata,
    output wire trap, mem_valid, mem_instr,
    output wire [31:0] mem_addr, mem_wdata,
    output wire [3:0] mem_wstrb
);
`ifdef ORIGINAL
    picorv32 #(
        .ENABLE_REGS_DUALPORT(0), .ENABLE_COUNTERS(0), .ENABLE_COUNTERS64(0)
    ) cpu (
        .irq(0), .pcpi_rd(0), .pcpi_ready(1'b0), .pcpi_wait(1'b0), .pcpi_wr(1'b0),
`else
    picorv32_redstone cpu (
`endif
        .clk(clk), .resetn(resetn), .mem_ready(mem_ready), .mem_rdata(mem_rdata),
        .trap(trap), .mem_valid(mem_valid), .mem_instr(mem_instr), .mem_addr(mem_addr),
        .mem_wdata(mem_wdata), .mem_wstrb(mem_wstrb)
    );
endmodule
