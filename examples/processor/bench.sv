// The only internal writes by this testbench establish the power-on state.
// After time 1 only the real, externally available clk and reset pins change.
module bench;
    reg clk, reset;
    wire [7:0] led;
    micro8 dut(.clk(clk), .reset(reset), .led(led));

    wire [203:0] q;
    genvar row;
    generate
        for (row=0; row<8; row=row+1) begin : probe
            assign q[8*row +: 8] = dut.rf_a.mem[row];
            assign q[64 + 8*row +: 8] = dut.rf_b.mem[row];
            assign q[128 + 8*row +: 8] = dut.dmem.mem[row];
        end
    endgenerate
    assign q[195:192] = dut.pc;
    assign q[203:196] = led;

    integer count, restart, duration, i;
    reg [203:0] before_q, after_q;
    reg [16:0] opcode;
    reg [7:0] a, b, loaded, result;
    reg [2:0] rd;
    reg rf_we, mem_we, take;
    initial begin
        if (!$value$plusargs("N=%d",count)) count=186;
        if (!$value$plusargs("RESET=%d",restart)) restart=-1;
        if (!$value$plusargs("HOLD=%d",duration)) duration=1;
        clk=0;
        reset=0;
        #1;
        dut.pc=0;
        dut.led=0;
        for (i=0; i<8; i=i+1) begin
            dut.rf_a.mem[i]=0;
            dut.rf_b.mem[i]=0;
            dut.dmem.mem[i]=0;
        end
        #1;
        if (q !== 0) $fatal(1,"bad power-on state");
        after_q=q;
        for (i=0; i<count; i=i+1) begin
            reset=(restart>=0 && i>=restart && i<restart+duration);
            #1;
            if (q !== after_q) $fatal(1,"state changed during setup");
            before_q=q;
            opcode=dut.insn;
            a=dut.a;
            b=dut.b;
            loaded=dut.loaded;
            result=dut.writeback;
            rd=dut.rd;
            rf_we=dut.reg_write;
            mem_we=dut.mem_write;
            take=dut.taken;
            clk=1;
            #1;
            after_q=q;
            if ((^q) === 1'bx) $fatal(1,"unknown state");
            if (q[63:0] !== q[127:64]) $fatal(1,"register copies diverged");
            $display("%0d %b %05h %02h %02h %02h %b %h %02h %b %b %02h %051h %051h",
                     i,reset,opcode,a,b,loaded,rf_we,rd,result,mem_we,take,led,before_q,after_q);
            #1;
            if (q !== after_q) $fatal(1,"state changed while clock high");
            clk=0;
            #1;
            if (q !== after_q) $fatal(1,"state changed on falling edge");
        end
    end
endmodule
