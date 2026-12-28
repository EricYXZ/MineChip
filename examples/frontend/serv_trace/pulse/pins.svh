reg clk;
reg i_rst;
reg i_timer_irq;
wire o_rf_rreq;
wire o_rf_wreq;
reg i_rf_ready;
wire [4:0] o_wreg0;
wire [4:0] o_wreg1;
wire o_wen0;
wire o_wen1;
wire o_wdata0;
wire o_wdata1;
wire [4:0] o_rreg0;
wire [4:0] o_rreg1;
reg i_rdata0;
reg i_rdata1;
wire [31:0] o_ibus_adr;
wire o_ibus_cyc;
reg [31:0] i_ibus_rdt;
reg i_ibus_ack;
wire [31:0] o_dbus_adr;
wire [31:0] o_dbus_dat;
wire [3:0] o_dbus_sel;
wire o_dbus_we;
wire o_dbus_cyc;
reg [31:0] i_dbus_rdt;
reg i_dbus_ack;
wire [2:0] o_ext_funct3;
reg i_ext_ready;
reg [31:0] i_ext_rd;
wire [31:0] o_ext_rs1;
wire [31:0] o_ext_rs2;
wire o_mdu_valid;
serv_top #(.W(1),.WITH_CSR(0),.PRE_REGISTER(1),.RESET_STRATEGY("MINI")) dut(
.clk(clk),
.i_rst(i_rst),
.i_timer_irq(i_timer_irq),
.o_rf_rreq(o_rf_rreq),
.o_rf_wreq(o_rf_wreq),
.i_rf_ready(i_rf_ready),
.o_wreg0(o_wreg0),
.o_wreg1(o_wreg1),
.o_wen0(o_wen0),
.o_wen1(o_wen1),
.o_wdata0(o_wdata0),
.o_wdata1(o_wdata1),
.o_rreg0(o_rreg0),
.o_rreg1(o_rreg1),
.i_rdata0(i_rdata0),
.i_rdata1(i_rdata1),
.o_ibus_adr(o_ibus_adr),
.o_ibus_cyc(o_ibus_cyc),
.i_ibus_rdt(i_ibus_rdt),
.i_ibus_ack(i_ibus_ack),
.o_dbus_adr(o_dbus_adr),
.o_dbus_dat(o_dbus_dat),
.o_dbus_sel(o_dbus_sel),
.o_dbus_we(o_dbus_we),
.o_dbus_cyc(o_dbus_cyc),
.i_dbus_rdt(i_dbus_rdt),
.i_dbus_ack(i_dbus_ack),
.o_ext_funct3(o_ext_funct3),
.i_ext_ready(i_ext_ready),
.i_ext_rd(i_ext_rd),
.o_ext_rs1(o_ext_rs1),
.o_ext_rs2(o_ext_rs2),
.o_mdu_valid(o_mdu_valid));
wire [103:0] all_inputs = {i_ext_rd[31],i_ext_rd[30],i_ext_rd[29],i_ext_rd[28],i_ext_rd[27],i_ext_rd[26],i_ext_rd[25],i_ext_rd[24],i_ext_rd[23],i_ext_rd[22],i_ext_rd[21],i_ext_rd[20],i_ext_rd[19],i_ext_rd[18],i_ext_rd[17],i_ext_rd[16],i_ext_rd[15],i_ext_rd[14],i_ext_rd[13],i_ext_rd[12],i_ext_rd[11],i_ext_rd[10],i_ext_rd[9],i_ext_rd[8],i_ext_rd[7],i_ext_rd[6],i_ext_rd[5],i_ext_rd[4],i_ext_rd[3],i_ext_rd[2],i_ext_rd[1],i_ext_rd[0],i_ext_ready,i_dbus_ack,i_dbus_rdt[31],i_dbus_rdt[30],i_dbus_rdt[29],i_dbus_rdt[28],i_dbus_rdt[27],i_dbus_rdt[26],i_dbus_rdt[25],i_dbus_rdt[24],i_dbus_rdt[23],i_dbus_rdt[22],i_dbus_rdt[21],i_dbus_rdt[20],i_dbus_rdt[19],i_dbus_rdt[18],i_dbus_rdt[17],i_dbus_rdt[16],i_dbus_rdt[15],i_dbus_rdt[14],i_dbus_rdt[13],i_dbus_rdt[12],i_dbus_rdt[11],i_dbus_rdt[10],i_dbus_rdt[9],i_dbus_rdt[8],i_dbus_rdt[7],i_dbus_rdt[6],i_dbus_rdt[5],i_dbus_rdt[4],i_dbus_rdt[3],i_dbus_rdt[2],i_dbus_rdt[1],i_dbus_rdt[0],i_ibus_ack,i_ibus_rdt[31],i_ibus_rdt[30],i_ibus_rdt[29],i_ibus_rdt[28],i_ibus_rdt[27],i_ibus_rdt[26],i_ibus_rdt[25],i_ibus_rdt[24],i_ibus_rdt[23],i_ibus_rdt[22],i_ibus_rdt[21],i_ibus_rdt[20],i_ibus_rdt[19],i_ibus_rdt[18],i_ibus_rdt[17],i_ibus_rdt[16],i_ibus_rdt[15],i_ibus_rdt[14],i_ibus_rdt[13],i_ibus_rdt[12],i_ibus_rdt[11],i_ibus_rdt[10],i_ibus_rdt[9],i_ibus_rdt[8],i_ibus_rdt[7],i_ibus_rdt[6],i_ibus_rdt[5],i_ibus_rdt[4],i_ibus_rdt[3],i_ibus_rdt[2],i_ibus_rdt[1],i_ibus_rdt[0],i_rdata1,i_rdata0,i_rf_ready,i_timer_irq,i_rst};
wire [196:0] all_outputs = {o_mdu_valid,o_ext_rs2[31],o_ext_rs2[30],o_ext_rs2[29],o_ext_rs2[28],o_ext_rs2[27],o_ext_rs2[26],o_ext_rs2[25],o_ext_rs2[24],o_ext_rs2[23],o_ext_rs2[22],o_ext_rs2[21],o_ext_rs2[20],o_ext_rs2[19],o_ext_rs2[18],o_ext_rs2[17],o_ext_rs2[16],o_ext_rs2[15],o_ext_rs2[14],o_ext_rs2[13],o_ext_rs2[12],o_ext_rs2[11],o_ext_rs2[10],o_ext_rs2[9],o_ext_rs2[8],o_ext_rs2[7],o_ext_rs2[6],o_ext_rs2[5],o_ext_rs2[4],o_ext_rs2[3],o_ext_rs2[2],o_ext_rs2[1],o_ext_rs2[0],o_ext_rs1[31],o_ext_rs1[30],o_ext_rs1[29],o_ext_rs1[28],o_ext_rs1[27],o_ext_rs1[26],o_ext_rs1[25],o_ext_rs1[24],o_ext_rs1[23],o_ext_rs1[22],o_ext_rs1[21],o_ext_rs1[20],o_ext_rs1[19],o_ext_rs1[18],o_ext_rs1[17],o_ext_rs1[16],o_ext_rs1[15],o_ext_rs1[14],o_ext_rs1[13],o_ext_rs1[12],o_ext_rs1[11],o_ext_rs1[10],o_ext_rs1[9],o_ext_rs1[8],o_ext_rs1[7],o_ext_rs1[6],o_ext_rs1[5],o_ext_rs1[4],o_ext_rs1[3],o_ext_rs1[2],o_ext_rs1[1],o_ext_rs1[0],o_ext_funct3[2],o_ext_funct3[1],o_ext_funct3[0],o_dbus_cyc,o_dbus_we,o_dbus_sel[3],o_dbus_sel[2],o_dbus_sel[1],o_dbus_sel[0],o_dbus_dat[31],o_dbus_dat[30],o_dbus_dat[29],o_dbus_dat[28],o_dbus_dat[27],o_dbus_dat[26],o_dbus_dat[25],o_dbus_dat[24],o_dbus_dat[23],o_dbus_dat[22],o_dbus_dat[21],o_dbus_dat[20],o_dbus_dat[19],o_dbus_dat[18],o_dbus_dat[17],o_dbus_dat[16],o_dbus_dat[15],o_dbus_dat[14],o_dbus_dat[13],o_dbus_dat[12],o_dbus_dat[11],o_dbus_dat[10],o_dbus_dat[9],o_dbus_dat[8],o_dbus_dat[7],o_dbus_dat[6],o_dbus_dat[5],o_dbus_dat[4],o_dbus_dat[3],o_dbus_dat[2],o_dbus_dat[1],o_dbus_dat[0],o_dbus_adr[31],o_dbus_adr[30],o_dbus_adr[29],o_dbus_adr[28],o_dbus_adr[27],o_dbus_adr[26],o_dbus_adr[25],o_dbus_adr[24],o_dbus_adr[23],o_dbus_adr[22],o_dbus_adr[21],o_dbus_adr[20],o_dbus_adr[19],o_dbus_adr[18],o_dbus_adr[17],o_dbus_adr[16],o_dbus_adr[15],o_dbus_adr[14],o_dbus_adr[13],o_dbus_adr[12],o_dbus_adr[11],o_dbus_adr[10],o_dbus_adr[9],o_dbus_adr[8],o_dbus_adr[7],o_dbus_adr[6],o_dbus_adr[5],o_dbus_adr[4],o_dbus_adr[3],o_dbus_adr[2],o_dbus_adr[1],o_dbus_adr[0],o_ibus_cyc,o_ibus_adr[31],o_ibus_adr[30],o_ibus_adr[29],o_ibus_adr[28],o_ibus_adr[27],o_ibus_adr[26],o_ibus_adr[25],o_ibus_adr[24],o_ibus_adr[23],o_ibus_adr[22],o_ibus_adr[21],o_ibus_adr[20],o_ibus_adr[19],o_ibus_adr[18],o_ibus_adr[17],o_ibus_adr[16],o_ibus_adr[15],o_ibus_adr[14],o_ibus_adr[13],o_ibus_adr[12],o_ibus_adr[11],o_ibus_adr[10],o_ibus_adr[9],o_ibus_adr[8],o_ibus_adr[7],o_ibus_adr[6],o_ibus_adr[5],o_ibus_adr[4],o_ibus_adr[3],o_ibus_adr[2],o_ibus_adr[1],o_ibus_adr[0],o_rreg1[4],o_rreg1[3],o_rreg1[2],o_rreg1[1],o_rreg1[0],o_rreg0[4],o_rreg0[3],o_rreg0[2],o_rreg0[1],o_rreg0[0],o_wdata1,o_wdata0,o_wen1,o_wen0,o_wreg1[4],o_wreg1[3],o_wreg1[2],o_wreg1[1],o_wreg1[0],o_wreg0[4],o_wreg0[3],o_wreg0[2],o_wreg0[1],o_wreg0[0],o_rf_wreq,o_rf_rreq};
wire [148:0] all_q = {dut.mem_if.signbit,dut.alu.cmp_r,dut.alu.add_cy_r,dut.ctrl.o_ibus_adr[31],dut.ctrl.o_ibus_adr[30],dut.ctrl.o_ibus_adr[29],dut.ctrl.o_ibus_adr[28],dut.ctrl.o_ibus_adr[27],dut.ctrl.o_ibus_adr[26],dut.ctrl.o_ibus_adr[25],dut.ctrl.o_ibus_adr[24],dut.ctrl.o_ibus_adr[23],dut.ctrl.o_ibus_adr[22],dut.ctrl.o_ibus_adr[21],dut.ctrl.o_ibus_adr[20],dut.ctrl.o_ibus_adr[19],dut.ctrl.o_ibus_adr[18],dut.ctrl.o_ibus_adr[17],dut.ctrl.o_ibus_adr[16],dut.ctrl.o_ibus_adr[15],dut.ctrl.o_ibus_adr[14],dut.ctrl.o_ibus_adr[13],dut.ctrl.o_ibus_adr[12],dut.ctrl.o_ibus_adr[11],dut.ctrl.o_ibus_adr[10],dut.ctrl.o_ibus_adr[9],dut.ctrl.o_ibus_adr[8],dut.ctrl.o_ibus_adr[7],dut.ctrl.o_ibus_adr[6],dut.ctrl.o_ibus_adr[5],dut.ctrl.o_ibus_adr[4],dut.ctrl.o_ibus_adr[3],dut.ctrl.o_ibus_adr[2],dut.ctrl.o_ibus_adr[1],dut.ctrl.o_ibus_adr[0],dut.ctrl.pc_plus_offset_cy_r,dut.ctrl.pc_plus_4_cy_r,dut.bufreg2.dlo[23],dut.bufreg2.dlo[22],dut.bufreg2.dlo[21],dut.bufreg2.dlo[20],dut.bufreg2.dlo[19],dut.bufreg2.dlo[18],dut.bufreg2.dlo[17],dut.bufreg2.dlo[16],dut.bufreg2.dlo[15],dut.bufreg2.dlo[14],dut.bufreg2.dlo[13],dut.bufreg2.dlo[12],dut.bufreg2.dlo[11],dut.bufreg2.dlo[10],dut.bufreg2.dlo[9],dut.bufreg2.dlo[8],dut.bufreg2.dlo[7],dut.bufreg2.dlo[6],dut.bufreg2.dlo[5],dut.bufreg2.dlo[4],dut.bufreg2.dlo[3],dut.bufreg2.dlo[2],dut.bufreg2.dlo[1],dut.bufreg2.dlo[0],dut.bufreg2.dhi[7],dut.bufreg2.dhi[6],dut.bufreg2.dhi[5],dut.bufreg2.dhi[4],dut.bufreg2.dhi[3],dut.bufreg2.dhi[2],dut.bufreg2.dhi[1],dut.bufreg2.dhi[0],dut.bufreg.data[1],dut.bufreg.data[0],dut.bufreg.data[31],dut.bufreg.data[30],dut.bufreg.data[29],dut.bufreg.data[28],dut.bufreg.data[27],dut.bufreg.data[26],dut.bufreg.data[25],dut.bufreg.data[24],dut.bufreg.data[23],dut.bufreg.data[22],dut.bufreg.data[21],dut.bufreg.data[20],dut.bufreg.data[19],dut.bufreg.data[18],dut.bufreg.data[17],dut.bufreg.data[16],dut.bufreg.data[15],dut.bufreg.data[14],dut.bufreg.data[13],dut.bufreg.data[12],dut.bufreg.data[11],dut.bufreg.data[10],dut.bufreg.data[9],dut.bufreg.data[8],dut.bufreg.data[7],dut.bufreg.data[6],dut.bufreg.data[5],dut.bufreg.data[4],dut.bufreg.data[3],dut.bufreg.data[2],dut.bufreg.c_r,dut.immdec.gen_immdec_w_eq_1.imm11_7[4],dut.immdec.gen_immdec_w_eq_1.imm11_7[3],dut.immdec.gen_immdec_w_eq_1.imm11_7[2],dut.immdec.gen_immdec_w_eq_1.imm11_7[1],dut.immdec.gen_immdec_w_eq_1.imm11_7[0],dut.immdec.gen_immdec_w_eq_1.imm24_20[4],dut.immdec.gen_immdec_w_eq_1.imm24_20[3],dut.immdec.gen_immdec_w_eq_1.imm24_20[2],dut.immdec.gen_immdec_w_eq_1.imm24_20[1],dut.immdec.gen_immdec_w_eq_1.imm24_20[0],dut.immdec.gen_immdec_w_eq_1.imm30_25[5],dut.immdec.gen_immdec_w_eq_1.imm30_25[4],dut.immdec.gen_immdec_w_eq_1.imm30_25[3],dut.immdec.gen_immdec_w_eq_1.imm30_25[2],dut.immdec.gen_immdec_w_eq_1.imm30_25[1],dut.immdec.gen_immdec_w_eq_1.imm30_25[0],dut.immdec.gen_immdec_w_eq_1.imm7,dut.immdec.gen_immdec_w_eq_1.imm19_12_20[8],dut.immdec.gen_immdec_w_eq_1.imm19_12_20[7],dut.immdec.gen_immdec_w_eq_1.imm19_12_20[6],dut.immdec.gen_immdec_w_eq_1.imm19_12_20[5],dut.immdec.gen_immdec_w_eq_1.imm19_12_20[4],dut.immdec.gen_immdec_w_eq_1.imm19_12_20[3],dut.immdec.gen_immdec_w_eq_1.imm19_12_20[2],dut.immdec.gen_immdec_w_eq_1.imm19_12_20[1],dut.immdec.gen_immdec_w_eq_1.imm19_12_20[0],dut.immdec.gen_immdec_w_eq_1.imm31,dut.decode.op20,dut.decode.opcode[4],dut.decode.opcode[3],dut.decode.opcode[2],dut.decode.opcode[1],dut.decode.opcode[0],dut.decode.imm30,dut.decode.funct3[2],dut.decode.funct3[1],dut.decode.funct3[0],dut.state.gen_cnt_w_eq_1.cnt_lsb[3],dut.state.gen_cnt_w_eq_1.cnt_lsb[2],dut.state.gen_cnt_w_eq_1.cnt_lsb[1],dut.state.gen_cnt_w_eq_1.cnt_lsb[0],dut.state.o_cnt[4],dut.state.o_cnt[3],dut.state.o_cnt[2],dut.state.o_ctrl_jump,dut.state.init_done,dut.state.ibus_cyc};
