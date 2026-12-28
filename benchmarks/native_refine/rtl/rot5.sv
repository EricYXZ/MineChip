module rot5(input [4:0] x,input [1:0] shift, output [4:0] y);
wire [9:0] repeat_x={x,x};
assign y=(repeat_x >> shift);
endmodule
