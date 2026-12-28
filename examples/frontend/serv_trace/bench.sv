// Passive pin recorder and external peripherals for bit-serial SERV.
// No hierarchical writes or forces are performed once the clock starts.
`timescale 1ns/1ps
`default_nettype none
module pinbench;
  `include "pins.svh"
  integer cycle, j, serial, limit, stop_after, stores, rom_words;
  reg pending_read;
  reg [31:0] rf [0:31];
  reg [31:0] rom [0:63];
  reg [31:0] a, b;
  reg [103:0] vec;
  reg [196:0] before_edge;
  reg [148:0] q_before;
  integer old_serial;

  initial begin
    clk = 0;
    i_rst = 0;
    i_timer_irq = 0;
    i_rf_ready = 0;
    i_rdata0 = 0;
    i_rdata1 = 0;
    i_ibus_rdt = 0;
    i_ibus_ack = 0;
    i_dbus_rdt = 0;
    i_dbus_ack = 0;
    i_ext_rd = 0;
    i_ext_ready = 0;
    for (j=0; j<32; j=j+1) rf[j] = 0;
    if (!$value$plusargs("limit=%d",limit)) limit=1024;
    if (!$value$plusargs("stores=%d",stop_after)) stop_after=3;
    if (!$value$plusargs("words=%d",rom_words)) $fatal(1,"missing program size");
    $readmemh("program.hex",rom,0,rom_words-1);
    serial = -1;
    pending_read = 0;
    stores = 0;
    a = 0;
    b = 0;

    // This is a one-time testbench power-on condition. MINI synchronous
    // reset alone does not initialize every bit in the upstream core.
    #1;
    `include "initial_q.svh"
    #1;
    if (all_q !== 149'b0) $fatal(1,"initial Q was not zero");
    for(cycle=0; cycle<limit; cycle=cycle+1) begin
      i_rst = (cycle<2);
      i_ibus_ack = 0;
      i_dbus_ack = 0;
      i_rf_ready = 0;
      i_rdata0 = (serial>=0) ? a[serial] : 1'b0;
      i_rdata1 = (serial>=0) ? b[serial] : 1'b0;
      #1;
      // The instruction bus is accepted only when the core requests it.
      // Keep the last fetched word between transfers to reduce switch events.
      if (o_ibus_cyc && !i_rst) begin
        if (o_ibus_adr[1:0] != 0 || o_ibus_adr[31:2] >= rom_words)
          $fatal(1,"bad fetch PC %h at cycle %d",o_ibus_adr,cycle);
        i_ibus_rdt = rom[o_ibus_adr[31:2]];
        i_ibus_ack = 1;
      end
      if (o_dbus_cyc && !i_rst) begin
        if (!o_dbus_we || o_dbus_adr != 32'h100 || o_dbus_sel != 4'hf)
          $fatal(1,"unsupported data transfer at cycle %d",cycle);
        i_dbus_ack = 1;
      end
      #1;
      // Read grants follow the fetch. Second-stage write requests may
      // arrive with the last bit of the current shift and are accepted now.
      if (pending_read && o_rf_wreq) $fatal(1,"simultaneous grants");
      i_rf_ready = pending_read | o_rf_wreq;
      #1;
      if ((^all_inputs) === 1'bx || (^all_outputs) === 1'bx || (^all_q) === 1'bx)
        $fatal(1,"X/Z before edge %d in=%b out=%b q=%b",cycle,all_inputs,all_outputs,all_q);
      vec = all_inputs;
      before_edge = all_outputs;
      q_before = all_q;
      old_serial = serial;
      if (o_wen1) $fatal(1,"unexpected CSR write");
      if (o_wen0) begin
        if (serial<0 || o_wreg0==0) $fatal(1,"bad write on cycle %d",cycle);
        rf[o_wreg0][serial] = o_wdata0;
      end
      if (pending_read) begin
        if (serial>=0) $fatal(1,"read overlap at cycle %d",cycle);
        a=rf[o_rreg0];
        b=rf[o_rreg1];
      end
      if (o_rf_rreq !== i_ibus_ack) $fatal(1,"unexpected RF read request");
      pending_read = o_rf_rreq;
      if (i_rf_ready) serial=0;
      else if (serial==31) serial=-1;
      else if (serial>=0) serial=serial+1;
      if (i_dbus_ack) stores=stores+1;
      clk=1;
      #1;
      if ((^all_outputs) === 1'bx || (^all_q) === 1'bx)
        $fatal(1,"X/Z after edge %d",cycle);
      if (vec!==all_inputs) $fatal(1,"data changed across the edge");
      $display("PIN %0d %0d %b %b %b %b %b",cycle,old_serial,vec,before_edge,all_outputs,q_before,all_q);
      #1;
      clk=0;
      #1;
      if (stores==stop_after) begin
        $display("DONE %0d %0d %08h %08h %08h",cycle+1,stores,rf[1],rf[2],rf[3]);
        $finish;
      end
    end
    $fatal(1,"program did not reach the requested stores in %d cycles",limit);
  end
endmodule
`default_nettype wire
