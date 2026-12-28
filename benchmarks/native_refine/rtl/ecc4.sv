module ecc4(input [3:0] x,output [3:0] check);
wire p0=x[0]^x[1]^x[3],p1=x[0]^x[2]^x[3],p2=x[1]^x[2]^x[3];
assign check={p0^p1^p2^(^x),p2,p1,p0};
endmodule
