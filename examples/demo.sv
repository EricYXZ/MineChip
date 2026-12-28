module demo(input [3:0] a,b,input s,output [3:0] y,output z);
wire f=~s;
assign y=f ? (a ^ 4'd3) : {b[1:0],a[3],1'b1};
assign z= &y;
endmodule
