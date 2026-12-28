// Passive recorder. After applying the all-Q-zero simulator precondition,
// the only testbench-driven DUT signals are clk and reset.
`timescale 1ns/1ps
`default_nettype none
module boardbench;
    reg clk, reset;
    wire [7:0] led;
    wire beat;
    `TOP dut(.clk(clk), .reset(reset), .led(led), .beat(beat));
    `include "probes.svh"
    integer cycle, limit, restart, stores, stop_after;
    reg [8:0] before_lamps;
    reg [$bits(all_q)-1:0] before_q;
    initial begin
        clk = 0;
        reset = 0;
        if (!$value$plusargs("limit=%d",limit)) limit = 2048;
        if (!$value$plusargs("stores=%d",stop_after)) stop_after = 4;
        if (!$value$plusargs("restart=%d",restart)) restart = -1;
        stores = 0;
        #1;
        `include "initial_q.svh"
        #1;
        if (all_q !== 0) $fatal(1,"initial state was not all zero");
        for (cycle=0;cycle<limit;cycle=cycle+1) begin
            reset = cycle == restart;
            #2;
            before_q = all_q;
            before_lamps = {beat,led};
            if ((^{before_lamps,before_q,dut.board.i_ack,dut.board.d_ack,dut.board.rf_ready}) === 1'bx)
                $fatal(1,"unknown value before edge %0d",cycle);
            if (dut.board.i_ack) begin
                if (dut.board.fetch !== 1 || dut.board.rst !== 0)
                    $fatal(1,"bad fetch handshake at edge %0d",cycle);
                $display("FETCH %0d %08h %08h",cycle,dut.board.pc,dut.board.instruction);
            end
            if (dut.board.wr_en && !dut.board.rst)
                $display("RF %0d %02h %b",cycle,dut.board.rd,dut.board.wr_bit);
            if (dut.board.d_ack) begin
                if (dut.board.request !== 1 || dut.board.commit !== 1)
                    $fatal(1,"unexpected data transaction at edge %0d",cycle);
                $display("STORE %0d %08h %08h %h",cycle,dut.board.db_addr,dut.board.db_data,dut.board.byte_en);
                stores = stores + 1;
            end
            clk=1;
            #2;
            if ((^{beat,led,all_q}) === 1'bx) $fatal(1,"unknown value after edge %0d",cycle);
            $display("EDGE %0d %b %b %b %b %b",cycle,reset,before_lamps,{beat,led},before_q,all_q);
            clk=0;
            #1;
            if (stores==stop_after) begin
                $display("DONE %0d %0d",cycle+1,stores);
                $finish;
            end
        end
        $fatal(1,"firmware timed out at %0d edges",limit);
    end
endmodule
`default_nettype wire
