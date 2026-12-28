module inc_gray4(input [3:0] binary,input advance,output [3:0] gray,output carry);
wire [4:0] count={1'b0,binary}+advance;
assign gray=count[3:0]^(count[3:0]>>1);
assign carry=count[4];
endmodule
