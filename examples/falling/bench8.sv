// A passive SERV trace.  Setup initializes only observed state to the
// verified power-on convention.  All later writes use physical input pins.
`timescale 1ns/1ps
`default_nettype none
module well8_bench;
    reg clk;
    reg [7:0] switches;
    wire [127:0] led;
    `TOP #(.W(`WIDTH)) dut(
        .clk(clk), .reset(switches[0]), .prog(switches[1]),
        .slot(switches[3:2]), .nibble(switches[7:4]), .led(led)
    );
    `include "probes.svh"
    reg [$bits(all_q)-1:0] old;
    reg [127:0] old_led;
    integer step, total, fd, rc;
    initial begin
        clk = 0;
        switches = 0;
        if (!$value$plusargs("steps=%d",total)) $fatal(1, "missing steps");
        fd = $fopen("switches.hex","r");
        if (!fd) $fatal(1, "missing switch sequence");
        #1;
        `include "initial_q.svh"
        #1;
        if (all_q !== 0) $fatal(1, "bad initial Q");
        for (step=0;step<total;step=step+1) begin
            rc = $fscanf(fd,"%h",switches);
            if (rc != 1) $fatal(1, "short switch file");
            #2;
            old = all_q;
            old_led = led;
            if ((^{old,led,dut.i_ack,dut.d_ack,dut.wr_en}) === 1'bx)
                $fatal(1, "unknown signal at edge %0d",step);
            if (dut.i_ack)
                $display("FETCH %0d %08x %08x %08x",step,dut.pc,dut.instruction,dut.x1);
            if (dut.wr_en && !dut.rst)
                $display("RF %0d %02x %x",step,dut.rd,dut.wr_bit);
            if (dut.d_ack) begin
                if (dut.commit !== 1'b1) $fatal(1, "invalid MMIO write at %0d",step);
                $display("STORE %0d %08x %08x %x",step,dut.db_addr,dut.db_data,dut.byte_en);
            end
            clk=1;
            #2;
            if ((^{led,all_q}) === 1'bx) $fatal(1, "unknown Q after edge %0d",step);
            $display("EDGE %0d %b %b %b %b %b",step,switches,old_led,led,old,all_q);
            clk=0;
            #1;
        end
        $fclose(fd);
        $display("DONE %0d",total);
        $finish;
    end
endmodule
`default_nettype wire
