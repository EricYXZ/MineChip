// Pass TOP, DEPTH, WIDTH and COUNT on the iverilog command line.
// Establish the initial condition with external writes, never hierarchical force.
module tb;
    localparam integer WIDTH = `WIDTH;
    localparam integer DEPTH = `DEPTH;
    localparam integer AW = $clog2(DEPTH);
    localparam integer COUNT = `COUNT;
    reg clk, we;
    reg [AW-1:0] addr;
    reg [WIDTH-1:0] din;
    wire [WIDTH-1:0] dout;
    wire [DEPTH*WIDTH-1:0] q;
    reg [1+AW+WIDTH:0] drive [0:COUNT-1];
    integer i;

    `TOP dut(.clk(clk), .we(we), .addr(addr), .din(din), .dout(dout));
    genvar row;
    generate for (row=0; row<DEPTH; row=row+1) begin : probe
        assign q[row*WIDTH +: WIDTH] = dut.mem[row];
    end endgenerate

    initial begin
        $readmemb("drive.mem", drive);
        clk = 0;
        we = 1;
        din = 0;
        for (i=0; i<DEPTH; i=i+1) begin
            addr = i;
            #1 clk = 1;
            #1;
            if (dout !== {WIDTH{1'b0}}) $fatal(1, "precondition failed at row %0d", i);
            clk = 0;
            #1;
        end
        if (q !== {(DEPTH*WIDTH){1'b0}}) $fatal(1, "initial contents mismatch");
        for (i=0; i<COUNT; i=i+1) begin
            {clk, din, addr, we} = drive[i];
            #1;
            $display("%b %b", dout, q);
        end
    end
endmodule
