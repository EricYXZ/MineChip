// Optional external comparison only. This bench connects to the byte-exact
// upstream VexRiscv_Min.v, not the two-state implementation.
// Initialize flop storage to the board's power-on convention. Never drive
// combinational signals, RAM ports or any register after the first edge.
`timescale 1ns/1ps
`default_nettype none
module bench_original;
    reg clk;
    reg [7:0] switches;
    wire [127:0] led;
    reg [127:0] prior;
    integer trial, count, step, total, fd;
    vex_well8 dut (
        .clk(clk), .reset(switches[0]), .prog(switches[1]),
        .slot(switches[3:2]), .nibble(switches[7:4]), .led(led)
    );
    initial begin
        clk = 0;
        switches = 0;
        fd = $fopen("stimulus.txt", "r");
        if (!fd || $fscanf(fd, "%d", count) != 1) $fatal(1, "missing stimulus");
        for (trial=0; trial<count; trial=trial+1) begin
            if ($fscanf(fd, "%d", total) != 1) $fatal(1, "missing trial length");
            switches = 0;
            #1;
            `include "initial_q.svh"
            #1;
            $display("BEGIN %0d", trial);
            for (step=0; step<total; step=step+1) begin
                if ($fscanf(fd, "%h", switches) != 1) $fatal(1, "short stimulus");
                #2;
                prior = led;
                if ((^{led,dut.fetch,dut.request,dut.d_ack,dut.commit,
                       dut.cpu.writeBack_arbitration_isFiring,dut.cpu._zz_1}) === 1'bx)
                    $fatal(1, "unknown valid signal at edge %0d", step);
                if (dut.fetch) begin
                    if ((^{dut.pc,dut.instruction}) === 1'bx) $fatal(1, "unknown fetch");
                    $display("FETCH %0d %08x %08x",step,dut.pc,dut.instruction);
                end
                if (dut.cpu.writeBack_arbitration_isFiring) begin
                    if ((^{dut.cpu.writeBack_PC,dut.cpu.writeBack_INSTRUCTION}) === 1'bx)
                        $fatal(1, "unknown writeback instruction");
                    $display("RETIRE %0d %08x %08x",step,dut.cpu.writeBack_PC,
                             dut.cpu.writeBack_INSTRUCTION);
                end
                if (dut.cpu._zz_1) begin
                    if ((^{dut.cpu.lastStageRegFileWrite_payload_address,
                           dut.cpu.lastStageRegFileWrite_payload_data}) === 1'bx)
                        $fatal(1, "unknown register file write");
                    $display("RF %0d %02x %08x",step,dut.cpu.lastStageRegFileWrite_payload_address,
                             dut.cpu.lastStageRegFileWrite_payload_data);
                end
                if (dut.request) begin
                    if (!dut.d_ack || !dut.commit || !dut.write ||
                        (^{dut.db_addr,dut.db_data,dut.byte_en}) === 1'bx)
                        $fatal(1, "unexpected data bus transaction at edge %0d",step);
                    $display("STORE %0d %08x %08x %x",step,dut.db_addr,dut.db_data,dut.byte_en);
                end
                clk=1;
                #2;
                if ((^led) === 1'bx) $fatal(1, "unknown post-edge LEDs");
                $display("EDGE %0d %02x %032x %032x",step,switches,prior,led);
                clk=0;
                #1;
            end
            $display("DONE %0d",total);
        end
        $fclose(fd);
        $finish;
    end
endmodule
`default_nettype wire
